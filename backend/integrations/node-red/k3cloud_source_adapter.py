#!/usr/bin/env python3
"""Expose K3Cloud production data in the source shape expected by Node-RED.

The adapter keeps K3 credentials in environment variables (or reads the local
operator supplied document when explicitly enabled), creates the documented
HTML5 session, and maps production orders/BOMs/routes/inventory to the APS
integration contract.  It is intentionally a small localhost bridge: the
Node-RED flow remains responsible for retries, batching and writing APS.
"""
from __future__ import annotations

import json
import os
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo

import requests


class K3Error(RuntimeError):
    pass


class K3SyncDeadlineExceeded(K3Error):
    """The bounded full snapshot budget was exhausted."""


_FULL_SYNC_LOCK = threading.Lock()


def _aps_connection(aps_token: str | None) -> tuple[str, str]:
    base = os.getenv('APS_BASE_URL', '').strip().rstrip('/') or 'http://127.0.0.1:8010'
    return base, (aps_token or os.getenv('APS_TOKEN', '')).strip()


def _report_sync_failure(batch_id: str | None, message: str, aps_token: str | None = None) -> None:
    """Best-effort immediate failure callback; the source must stay fail-closed."""
    batch = str(batch_id or '').strip()
    base, token = _aps_connection(aps_token)
    if not batch or not token:
        return
    try:
        requests.post(
            f'{base}/api/v1/integration/erp/k3/full-sync/{quote(batch, safe="")}/failure',
            headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
            json={'message': str(message)[:500]},
            timeout=(1.0, 3.0),
        )
    except requests.RequestException:
        # The original source error is already returned to Node-RED; a
        # callback failure must never hide it or keep the adapter alive.
        return


def _source_request_authorized(authorization: str | None, expected: str | None = None) -> bool:
    """Validate the shared Node-RED → K3 adapter bearer token."""
    token = (expected if expected is not None else os.getenv("SOURCE_TOKEN", "")).strip()
    return bool(token) and authorization == f"Bearer {token}"


def _iso(value: Any, fallback: str | None = None) -> str:
    if not value:
        return fallback or datetime.now(timezone.utc).isoformat()
    raw = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return fallback or datetime.now(timezone.utc).isoformat()
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.isoformat()


def _plan_time(value: Any, field: str, *, required: bool = False) -> str | None:
    """K3 plan times are Shanghai wall time, never an import-time fallback."""
    if value is None or str(value).strip() == '':
        if required:
            raise K3Error(f'生产订单缺少 {field}，不能用导入时间代替计划时间')
        return None
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace('Z', '+00:00'))
    except ValueError as exc:
        raise K3Error(f'生产订单 {field} 格式无效，不能用导入时间代替计划时间') from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo('Asia/Shanghai'))
    return parsed.astimezone(ZoneInfo('Asia/Shanghai')).isoformat()


class K3Client:
    def __init__(self, *, full_snapshot: bool = False) -> None:
        # K3 credentials are injected into the Node-RED/adapter runtime only.
        # Never read them from project documents or accept them from APS/the
        # browser.  An empty base URL is intentional: a missing deployment
        # secret must fail closed instead of silently targeting a real tenant.
        self.base = os.getenv("K3_BASE_URL", "").strip().rstrip("/") + "/"
        self.acct = os.getenv("K3_DBID", "").strip()
        self.user = os.getenv("K3_USERNAME", "").strip()
        self.password = os.getenv("K3_PASSWORD", "")
        self.lcid = int(os.getenv("K3_LCID", "2052"))
        # K3Cloud can accept a TCP connection and then stall during login or
        # a large query. Keep connect and read timeouts separate so a dead
        # source fails quickly while a legitimate response has enough time.
        self.connect_timeout = float(os.getenv("K3_CONNECT_TIMEOUT_SECONDS", "10"))
        self.timeout = float(os.getenv("K3_TIMEOUT_SECONDS", "120"))
        self.retries = max(0, int(os.getenv("K3_REQUEST_RETRIES", "2")))
        self.retry_backoff = max(0.0, float(os.getenv("K3_RETRY_BACKOFF_SECONDS", "1.5")))
        minimum = 720.0 if full_snapshot else 30.0
        self.deadline = time.monotonic() + max(minimum, float(os.getenv("K3_FULL_SYNC_DEADLINE_SECONDS", "450")))
        self.session = requests.Session()
        self.sid = ""
        self.source_updated_at = datetime.now(timezone.utc).isoformat()

    def _remaining(self) -> float:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise K3SyncDeadlineExceeded("K3 全量同步超过总时限，已停止继续读取")
        return remaining

    def _post(self, path: str, payload: dict, headers: dict | None = None) -> Any:
        request_headers = headers or {"Content-Type": "text/json"}
        attempts = self.retries + 1
        last_error: Exception | None = None
        for attempt in range(attempts):
            remaining = self._remaining()
            try:
                response = self.session.post(
                    self.base + path,
                    json=payload,
                    headers=request_headers,
                    timeout=(min(self.connect_timeout, remaining), min(self.timeout, remaining)),
                )
                # Retry transient gateway/server failures. Client errors
                # (bad credentials, form or filter) are deterministic and
                # should be reported immediately.
                response.raise_for_status()
                try:
                    return response.json()
                except ValueError as exc:
                    raise K3Error(f"K3 返回非 JSON: HTTP {response.status_code}") from exc
            except (requests.Timeout, requests.ConnectionError) as exc:
                last_error = exc
            except requests.HTTPError as exc:
                last_error = exc
                status = exc.response.status_code if exc.response is not None else 0
                if status < 500 and status != 429:
                    raise
            if attempt < attempts - 1:
                time.sleep(min(self.retry_backoff * (attempt + 1), self._remaining()))
        detail = str(last_error)[:240] if last_error else "未知网络错误"
        raise K3Error(f"K3Cloud 请求失败（已重试 {self.retries} 次）：{detail}") from last_error

    def login(self) -> None:
        missing = [name for name, value in (
            ("K3_BASE_URL", self.base.strip("/")),
            ("K3_DBID", self.acct),
            ("K3_USERNAME", self.user),
            ("K3_PASSWORD", self.password),
        ) if not value]
        if missing:
            raise K3Error("K3 同步凭据未配置：" + ", ".join(missing))
        inner = {
            "Username": self.user,
            "Password": self.password,
            "AcctID": self.acct,
            "Lcid": self.lcid,
            "AuthenticateType": 1,
            "ValidationCode": "",
            "EncyptType": 1,
            "PasswordIsEncrypted": False,
            "AuthSign": "HTML5",
            "EntryRole": "html5",
        }
        result = self._post(
            "Kingdee.BOS.ServiceFacade.ServicesStub.User.UserService.ValidateLoginInfo.common.kdsvc",
            {"ap0": "", "ap1": json.dumps(inner, ensure_ascii=False), "nonce": "", "v": "1.0", "format": "1", "sign": "", "compressed": False, "useragent": "KD.HTML5.GZIP", "clientinfo": "{}", "forminfo": "{}"},
        )
        if str(result.get("LoginResultType")) != "1":
            raise K3Error("K3Cloud 登录失败")
        token = (result.get("Context") or {}).get("UserToken")
        if not token:
            raise K3Error("K3Cloud 登录响应缺少 UserToken")
        session_result = self._post(
            "Kingdee.BOS.ServiceFacade.ServicesStub.User.UserService.BuildSessionWithHtml5.common.kdsvc",
            {"ap0": token, "ap1": "{}"},
        )
        self.sid = session_result.get("KDSVCSessionId", "")
        if not self.sid:
            raise K3Error("K3Cloud 会话建立失败")

    @property
    def headers(self) -> dict:
        return {"Content-Type": "text/json", "kdservice-sessionid": self.sid}

    def query(self, form_id: str, fields: str, filters: list | str | None = None, limit: int = 100,
              *, start_row: int = 0, order_by: str = "FID DESC") -> list:
        if not self.sid:
            self.login()
        payload = {"FormId": form_id, "FieldKeys": fields, "FilterString": filters or [], "OrderString": order_by, "TopRowCount": 0, "StartRow": start_row, "Limit": limit}
        result = self._post(
            "Kingdee.BOS.WebApi.ServicesStub.DynamicFormService.ExecuteBillQuery.common.kdsvc",
            {"ap0": json.dumps(payload, ensure_ascii=False), "ap1": "", "ap2": "", "ap3": ""},
            self.headers,
        )
        # Error responses are commonly wrapped in a one-element list.
        if isinstance(result, list) and result and isinstance(result[0], list) and result[0] and isinstance(result[0][0], dict) and "Result" in result[0][0]:
            status = result[0][0].get("Result", {}).get("ResponseStatus", {})
            raise K3Error(status.get("Errors", [{}])[0].get("Message", "K3 查询失败"))
        if isinstance(result, list) and result and isinstance(result[0], dict) and "Result" in result[0]:
            status = result[0].get("Result", {}).get("ResponseStatus", {})
            raise K3Error(status.get("Errors", [{}])[0].get("Message", "K3 查询失败"))
        if not isinstance(result, list):
            raise K3Error(f"K3 表单 {form_id} 返回无效的查询结果")
        return result

    def view(self, form_id: str, params: dict) -> dict:
        if not self.sid:
            self.login()
        result = self._post(
            "Kingdee.BOS.WebApi.ServicesStub.DynamicFormService.View.common.kdsvc",
            {"ap0": form_id, "ap1": json.dumps(params, ensure_ascii=False)},
            self.headers,
        )
        status = result.get("Result", {}).get("ResponseStatus", {})
        if status and status.get("IsSuccess") is False:
            message = (status.get("Errors") or [{}])[0].get("Message", "K3 View 失败")
            raise K3Error(message)
        return result.get("Result", {}).get("Result", {})


def _first(value: Any) -> Any:
    return value[0].get("Value") if isinstance(value, list) and value and isinstance(value[0], dict) and "Value" in value[0] else value


def _number(value: Any) -> str:
    """Return the display number from a K3 reference object."""
    if isinstance(value, dict):
        return str(value.get("Number") or value.get("Id") or "")
    return str(value or "")


def _name(value: Any) -> str:
    """Return the Chinese display name from a K3 reference object."""
    if isinstance(value, dict):
        return str(_first(value.get("Name")) or value.get("name") or value.get("Number") or "")
    return str(_first(value) or "")


def _as_positive_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _clock(value: Any) -> str:
    """Convert K3's 1970-01-01 time values to an APS HH:MM value."""
    raw = str(value or "")
    if "T" in raw:
        raw = raw.split("T", 1)[1]
    return raw[:5] if len(raw) >= 5 else raw


def _duration_minutes(detail: dict) -> tuple[float, str, str | None]:
    """Read an explicit K3 processing-time value without inventing one.

    K3 route detail exposes the standard activity quantity as
    ``Activity1Qty`` plus ``Activity1UnitID.Number``.  ``LeadTime`` is a
    transfer/lead-time field and cannot be used as the operation's standard
    run time.  Missing or zero values remain zero so the APS route contract
    rejects the route and keeps scheduling blocked until the source is fixed.
    """
    raw = _as_positive_number(detail.get("Activity1Qty"))
    if raw is None:
        return 0.0, "K3_STANDARD_TIME_MISSING", None
    unit_ref = detail.get("Activity1UnitID") or (detail.get("Activity1Id") or {}).get("FUnitID") or {}
    unit = _number(unit_ref).lower()
    if unit in {"hour", "hours", "h", "小时", "时"}:
        return raw * 60.0, "K3_ENG_Route.Activity1Qty", unit
    if unit in {"second", "seconds", "s", "秒"}:
        return raw / 60.0, "K3_ENG_Route.Activity1Qty", unit
    # K3's standard activity unit in the live route samples is `minute`.
    return raw, "K3_ENG_Route.Activity1Qty", unit or None


def _route_processes(route: dict) -> tuple[list[dict], list[dict]]:
    """Map an ENG_Route View response to APS processes and resources.

    K3's route detail stores the work center on each operation.  The embedded
    work-center object is the authoritative resource reference for a route;
    no synthetic equipment is created when a route has no work center.
    """
    processes: list[dict] = []
    resources: list[dict] = []
    for seq in route.get("RouteOperSeq") or []:
        for detail in seq.get("RouteOperDetail") or []:
            operation = detail.get("ProcessId") or {}
            process_code = _number(operation)
            if not process_code:
                process_code = str(detail.get("OperNumber") or detail.get("Seq") or len(processes) + 1)
            process_name = _name(operation) or process_code
            sequence = int(detail.get("Seq") or seq.get("Seq") or len(processes) + 1)

            duration, duration_source, duration_unit = _duration_minutes(detail)

            work_center = detail.get("WorkCenterId") or {}
            work_center_code = _number(work_center)
            work_center_name = _name(work_center)
            work_center_dept = work_center.get("DeptID") if isinstance(work_center, dict) else {}
            workshop_code = _number(work_center_dept)
            workshop_name = _name(work_center_dept)
            if work_center_code:
                resources.append({
                    # Use the K3 work-center code as the APS resource key.  The
                    # source system already provides a stable business code;
                    # adding a synthetic K3- prefix would leak transport
                    # details into APS master data.
                    "resourceId": work_center_code,
                    "resourceCode": work_center_code,
                    "resourceName": work_center_name or work_center_code,
                    "workshopCode": workshop_code or workshop_name or None,
                    "resourceType": "work_center",
                    "status": "available",
                    "enabled": True,
                    "capability": {
                        "processCodes": [process_code],
                        "productIds": [],
                        "source": "K3_ENG_Route.RouteOperDetail.WorkCenterId",
                        "sourceId": work_center.get("Id"),
                        "workshopName": workshop_name,
                        "effectDate": work_center.get("EffectDate"),
                        "expireDate": work_center.get("ExpireDate"),
                        "scheduling": work_center.get("WorkCenterScheduling") or [],
                    },
                    "sourceUpdateTime": route.get("ModifyDate") or route.get("CreateDate"),
                })
            processes.append({
                "processId": f"{route.get('Id') or route.get('Number')}-{process_code}-{sequence}",
                "processCode": process_code,
                "processName": process_name,
                "sequenceNo": sequence,
                "required": True,
                    "standardDuration": duration,
                "durationUnit": "minute",
                "resourceCandidates": [work_center_code] if work_center_code else [],
                "constraints": {
                    "durationSource": duration_source,
                    "durationUnitSource": duration_unit,
                    "leadTime": detail.get("LeadTime"),
                    "scheduleTime": detail.get("ScheduleTime"),
                    "customDecimal3": detail.get("F_ywzc_Decimal3"),
                    "sourceOperationId": operation.get("Id"),
                    "sourceRouteEntryId": detail.get("Id"),
                },
            })
    return processes, resources


def _merge_resource(resources: dict[str, dict], item: dict, product_code: str, process_code: str) -> None:
    code = str(item.get("resourceCode") or "").strip()
    if not code:
        return
    current = resources.setdefault(code, item)
    capability = current.setdefault("capability", {})
    process_codes = capability.setdefault("processCodes", [])
    if process_code and process_code not in process_codes:
        process_codes.append(process_code)
    product_ids = capability.setdefault("productIds", [])
    if product_code and product_code not in product_ids:
        product_ids.append(product_code)


def _normalize_processes(processes: list[dict], route_key: object) -> list[dict]:
    """Make route operation sequence numbers unique for APS persistence.

    K3 routes may contain parallel or duplicated displayed sequence numbers.
    APS uses ``(routeId, sequenceNo)`` as a unique key, so retain source order
    and advance only the later colliding rows.  Source operation code/name
    remain unchanged for MES matching.
    """
    used: set[int] = set()
    next_sequence = 1
    for process in processes:
        try:
            sequence = int(process.get("sequenceNo") or next_sequence)
        except (TypeError, ValueError):
            sequence = next_sequence
        sequence = max(sequence, 1)
        while sequence in used:
            sequence += 1
        used.add(sequence)
        next_sequence = max(next_sequence, sequence + 1)
        process["sequenceNo"] = sequence
        process["processId"] = f"{route_key}-{process.get('processCode') or 'P'}-{sequence}"
    return processes


def _optional_query(client: K3Client, form_id: str, fields: str, limit: int) -> list:
    """Query an optional K3 table without making absent modules fatal."""
    if not form_id:
        return []
    try:
        return client.query(form_id, fields, limit=limit)
    except K3SyncDeadlineExceeded:
        raise
    except Exception:
        return []


def _sales_demand_customers(client: K3Client, order_rows: list) -> dict[str, tuple[str, str]]:
    """Resolve customers for production orders whose header has no FCustId.

    This K3 tenant stores the customer on the custom sales-demand document
    referenced by ``FSaleOrderNo`` (``ZC_SCBOS_SCXQD``), while ``PRD_MO``
    leaves ``FCustId`` empty.  Keeping this lookup in the source adapter makes
    the ERP-to-APS contract carry the real customer instead of a local default.
    """
    refs = {
        str(row[12]).strip()
        for row in order_rows
        if isinstance(row, list) and len(row) > 12 and not str(row[10] or "").strip() and str(row[12] or "").strip()
    }
    if not refs:
        return {}
    form_id = os.getenv("K3_FORM_SALES_DEMAND", "ZC_SCBOS_SCXQD")
    fields = os.getenv(
        "K3_SALES_DEMAND_FIELDS",
        "FID,FBillNo,FCustId.FNumber,FCustId.FName",
    )
    resolved: dict[str, tuple[str, str]] = {}
    references = sorted(refs)
    for start in range(0, len(references), 100):
        group = set(references[start:start + 100])
        numbers = ",".join("'" + ref.replace("'", "''") + "'" for ref in sorted(group))
        offset = 0
        last_page_end = None
        while True:
            rows = client.query(form_id, fields, f"FBillNo IN ({numbers})", limit=1000, start_row=offset)
            if not rows:
                break
            for row in rows:
                if not isinstance(row, list) or len(row) < 4 or str(row[1]).strip() not in group:
                    raise K3Error('销售需求单查询返回了无效行，未更新计划池')
                if row[2]:
                    resolved.setdefault(str(row[1]).strip(), (str(row[2]).strip(), str(row[3] or row[2]).strip()))
            if group.issubset(resolved):
                break
            page_end = rows[-1][:2]
            if page_end == last_page_end:
                raise K3Error('销售需求单分页未推进，未更新计划池')
            last_page_end = page_end
            offset += len(rows)
    return resolved


def _bom_route_metadata(bom: dict) -> dict:
    """Keep BOM use/group labels separate from the scheduling route key."""
    use_code = str(bom.get('BOMUSE') or '').strip()
    # 99=通用；其他枚举保留源值，不猜测其中文含义。
    use_name = '通用' if use_code == '99' else (use_code if use_code and not use_code.isdigit() else '')
    group = bom.get('GROUP') or {}
    group_name = str((_first(group.get('Name')) or group.get('name') or '') if isinstance(group, dict) else group).strip()
    use_label = use_name or (f'用途{use_code}' if use_code else '未维护用途')
    return {
        'bomId': str(bom.get('Id') or '') or None,
        'bomNumber': str(bom.get('Number') or '') or None,
        'bomUseCode': use_code or None,
        'bomUseName': use_name or None,
        'bomGroupCode': _number(group) or None,
        'bomGroupName': group_name or None,
        'name': f"{use_label}＋{group_name or '未维护分组'}",
    }


def _bom_item(row: dict) -> dict:
    material = row.get("MATERIALIDCHILD") or {}
    return {
        "materialId": str(material.get("Number") or row.get("MATERIALIDCHILD_Id") or ""),
        "materialCode": str(material.get("Number") or row.get("MATERIALIDCHILD_Id") or ""),
        "materialName": _first(material.get("Name")) or "",
        "requiredQuantity": float(row.get("Qty") or row.get("NUMERATOR") or 0),
        "availableQuantity": 0,
        "substituteGroup": str(row.get("ReplaceGroup") or "") or None,
        "unit": _first((material.get("BaseUnitId") or {}).get("Name")) or "件",
    }


# PRD_MO 明细 FStatus 是业务状态；FDocumentStatus 只是单据审核状态。
K3_MO_BUSINESS_STATUSES = {'1': '计划', '2': '计划确认', '3': '下达', '4': '开工', '5': '完工', '6': '结案', '7': '结算'}
K3_MO_EXCLUDED_STATUSES = frozenset({'5', '6', '7', '完工', '已完工', '完成', '已完成', '结案', '已结案', '结算', '已结算'})
# 以源单据类型编码筛选；编号及名称已用生产订单只读查询核对。
K3_MO_BILL_TYPES = {'SCDD03_SYS': '直接入库-半成品普通生产', 'SCDD031_SYS': '直接入库-包装普通生产'}
K3_MO_WINDOW_DAYS = 180
K3_MO_TYPE_QUANTITY_FILTER = "FBillType.FNumber IN ('SCDD03_SYS','SCDD031_SYS') AND FQty >= 500"
K3_MO_ORDER_FILTER = f"{K3_MO_TYPE_QUANTITY_FILTER} AND FStatus NOT IN ('5','6','7')"
K3_MO_ORDER_FIELDS = (
    "FID,FBillNo,FDate,FDocumentStatus,FMaterialId.FNumber,FMaterialId.FName,FQty,FPlanStartDate,"
    "FPlanFinishDate,FPrdOrgId.FNumber,FCustId.FNumber,FCustId.FName,FSaleOrderNo,"
    "FMaterialId.FSpecification,FStatus,FBillType.FNumber,FBillType.FName,FTreeEntity_FEntryId,"
    "F_PMGG_Combo,F_PMGG_Decimal,FBomId"
)
K3_MO_ORDER_SORT = "FID DESC,FTreeEntity_FEntryId ASC"


def _mo_status(value) -> str:
    return str(value if value is not None else '').strip()


def production_order_rows(client: K3Client, order_from, order_until, *, page_size: int, complete: bool) -> list:
    """Read the active window to exhaustion before emitting a full snapshot."""
    filters = f"{K3_MO_ORDER_FILTER} AND FDate >= '{order_from}' AND FDate < '{order_until}'"
    form = os.getenv("K3_FORM_MO", "PRD_MO")
    order_rows = []
    previous = None
    while True:
        # Cursor paging keeps an entry moving out of the active window during
        # the read from shifting later rows past a numeric offset.
        page_filter = filters
        if previous:
            fid, entry = previous
            page_filter += f" AND (FID < {fid} OR (FID = {fid} AND FTreeEntity_FEntryId > {entry}))"
        page = client.query(form, K3_MO_ORDER_FIELDS, page_filter, limit=page_size, order_by=K3_MO_ORDER_SORT)
        if not page:
            return order_rows
        for row in page:
            if not isinstance(row, list) or len(row) != 21 or not row[0] or not row[17]:
                raise K3Error('生产订单分页缺少明细 ID，未更新计划池')
            try:
                key = (int(row[0]), int(row[17]))
            except (TypeError, ValueError) as exc:
                raise K3Error('生产订单分页明细 ID 无效，未更新计划池') from exc
            if previous and (-key[0], key[1]) <= (-previous[0], previous[1]):
                raise K3Error('生产订单分页顺序异常或返回重复明细，未更新计划池')
            previous = key
        order_rows.extend(page)
        if not complete:
            return order_rows


def tracked_source_lines(aps_token=None):
    base, token = _aps_connection(aps_token)
    if not token:
        raise K3Error('缺少 APS 登录令牌，无法核对既有订单行')
    response = requests.get(f'{base}/api/v1/integration/erp/orders/source-lines',
                            headers={'Authorization': f'Bearer {token}'}, timeout=(3, 30))
    response.raise_for_status()
    return response.json()['items']


def resolve_order_lines(client, active, existing, source_time):
    """Reuse APS identities only when the source line can be uniquely identified."""
    by_key = {(str(r['sourceHeaderId']), str(r['sourceEntryId'])): r for r in existing if r['sourceEntryId']}
    legacy = {}
    for row in existing:
        if not row['sourceEntryId']:
            legacy.setdefault((row['sourceHeaderId'], row['productId']), []).append(row)
    active_by_key = {(r['sourceHeaderId'], r['sourceEntryId']): r for r in active}
    # The complete active snapshot already contains the current status and
    # K3 entry ID. Reopen headers only for missing tracked entries or existing
    # entries on an active document that need status or identity reconciliation.
    active_headers = {h for h, _ in active_by_key}
    check_headers = {
        row['sourceHeaderId'] for row in existing
        if (row['tracked'] or row['sourceHeaderId'] in active_headers)
        and (row['sourceHeaderId'], row['sourceEntryId']) not in active_by_key
    }
    if any(not h.isascii() or not h.isdecimal() for h in active_headers | check_headers):
        raise K3Error('源单头标识无效，无法核对订单行')
    groups = {}
    seen = set()
    for key, row in active_by_key.items():
        if key[0] not in check_headers:
            groups.setdefault((key[0], row['productId']), []).append(
                (key, _mo_status(row['businessStatus']), row.get('salesOrderNo') or ''))
            seen.add(key)
    headers = sorted(check_headers)
    for offset in range(0, len(headers), 100):
        condition = 'FID IN (' + ','.join(headers[offset:offset+100]) + ')'
        cursor = 0
        while True:
            page = client.query(os.getenv('K3_FORM_MO', 'PRD_MO'),
                'FID,FTreeEntity_FEntryId,FMaterialId.FNumber,FStatus,FSaleOrderNo',
                condition, limit=1000, start_row=cursor, order_by=K3_MO_ORDER_SORT)
            if not page:
                break
            for header, entry, product, status, sale in page:
                key = (str(header), str(entry))
                if key in seen or key[0] not in check_headers or not entry or not _mo_status(status):
                    raise K3Error('生产订单状态明细重复或不完整')
                seen.add(key)
                groups.setdefault((str(header), str(product)), []).append((key, _mo_status(status), str(sale or '')))
            cursor += len(page)
    if active_by_key.keys() - seen:
        raise K3Error('活单读取期间源明细已变化，请重新同步')
    orders, updates = [], []
    for group, lines in groups.items():
        old = legacy.get(group, [])
        unmatched = [line for line in lines if line[0] not in by_key]
        unresolved = {r['orderId']: r for r in old}
        for key, status, sale in unmatched:
            candidates = [r for r in old if sale and r['salesOrderNo'] == sale]
            if len(old) == len(unmatched) == 1:
                match = old[0]
            elif len(candidates) == 1 and sum(line[2] == sale for line in unmatched) == 1:
                match = candidates[0]
            else:
                continue
            by_key[key] = match
            unresolved.pop(match['orderId'], None)
        for row in unresolved.values():
            updates.append({'orderId': row['orderId'], 'orderNo': row['orderNo'], 'membershipOnly': True,
                            'identityReview': [line[0][1] for line in unmatched]})
        for key, status, sale in lines:
            previous = by_key.get(key)
            if not previous and unresolved:
                continue
            active_row = active_by_key.get(key)
            order_id = previous['orderId'] if previous else f'K3-{key[0]}-{key[1]}'
            identity = {'sourceHeaderId':key[0], 'sourceEntryId':key[1], 'orderId':order_id,
                        'businessStatus':status, 'sourceUpdateTime':source_time}
            if active_row and status not in K3_MO_EXCLUDED_STATUSES:
                orders.append({**active_row, **identity})
            elif previous:
                updates.append({**identity, 'statusOnly':True})
    return orders, updates


BOM_LOOKUP_FIELDS = "FID,FNumber,FMaterialId.FNumber"


def _bom_index(client, product_codes):
    """Find the latest BOMs in batches using the same descending FID order."""
    codes = list(product_codes)
    index = {}
    for offset in range(0, len(codes), 150):
        group = codes[offset:offset + 150]
        numbers = ",".join("'" + code.replace("'", "''") + "'" for code in group)
        filters = f"FMaterialId.FNumber IN ({numbers})"
        group_index = {}
        group_codes = set(group)
        start_row = 0
        previous_fid = None
        try:
            while True:
                rows = client.query("ENG_BOM", BOM_LOOKUP_FIELDS, filters, limit=1000, start_row=start_row)
                if not rows:
                    break
                for fid, number, product in rows:
                    current_fid = int(fid)
                    if previous_fid is not None and current_fid >= previous_fid:
                        raise K3Error('BOM 分页顺序异常')
                    previous_fid = current_fid
                    if str(product) in group_codes:
                        group_index.setdefault(str(product), (fid, number))
                start_row += len(rows)
                if len(group_index) >= len(group):
                    break
        except K3SyncDeadlineExceeded:
            raise
        except (K3Error, requests.RequestException, TypeError, ValueError):
            # Older K3 APIs can reject IN on a joined field. Preserve the
            # existing exact product lookup for any affected group.
            continue
        index.update({code: group_index.get(code) for code in group})
    return index


def _product_catalog(client, product_code, route_form, route_candidates, bom_index):
    bom = {}
    bom_key = None
    errors = []
    key = bom_index.get(product_code)
    if product_code not in bom_index:
        try:
            rows = client.query(
                "ENG_BOM", BOM_LOOKUP_FIELDS,
                [{"Left":"(", "FieldName":"FMaterialId.FNumber", "Compare":"67",
                  "Value":product_code, "Right":")", "Logic":"0"}], limit=1,
            )
            key = tuple(rows[0][:2]) if rows else None
        except K3SyncDeadlineExceeded:
            raise
        except Exception as exc:
            errors.append({'productCode':product_code, 'stage':'query', 'error':str(exc)[:240]})
    if key:
        try:
            bom = client.view("ENG_BOM", {"Id":str(key[0])})
            bom_key = key
        except K3SyncDeadlineExceeded:
            raise
        except Exception as exc:
            errors.append({'productCode':product_code, 'stage':'view', 'error':str(exc)[:240]})

    for route_row in route_candidates:
        try:
            route_view = client.view(route_form, {"Id":str(route_row[0])})
            processes, resources = _route_processes(route_view)
        except K3SyncDeadlineExceeded:
            raise
        except Exception:
            continue
        if processes:
            route_key = f"{route_view.get('Id') or route_row[0]}-{product_code}"
            return bom, bom_key, errors, route_view, _normalize_processes(processes, route_key), resources
    return bom, bom_key, errors, {}, [], []


def _parallel_k3_reads(client, keys, read):
    """Use a few independent HTTP connections within the same K3 login and deadline."""
    state = threading.local()
    sessions = []

    def init_worker():
        worker = copy(client)
        worker.session = requests.Session()
        worker.session.cookies.update(client.session.cookies)
        sessions.append(worker.session)
        state.client = worker

    def run(key):
        return read(state.client, key)

    try:
        with ThreadPoolExecutor(max_workers=6, initializer=init_worker) as pool:
            yield from pool.map(run, keys)
    finally:
        for session in sessions:
            session.close()


def _read_product_catalogs(client, product_codes, route_form, route_by_product, bom_index):
    def read(worker, code):
        return _product_catalog(worker, code, route_form, route_by_product.get(code, ()), bom_index)
    return _parallel_k3_reads(client, product_codes, read)


def _products_for_order_refresh(orders, existing):
    previous = {line['orderId']: line for line in existing}
    needed = set()
    for order in orders:
        old = previous.get(order['orderId'])
        if (not old or not old.get('hasProductMaster') or old['productId'] != order['productId']
                or old.get('orderQuantity') is None
                or Decimal(str(old['orderQuantity'])) != Decimal(str(order['orderQuantity']))):
            needed.add(order['productId'])
    return needed


def _bom_quantity_rows(client, fields, condition, sort):
    offset = 0
    previous = None
    while True:
        rows = client.query('ENG_BOM', fields, condition, limit=1000, start_row=offset, order_by=sort)
        if not rows:
            return
        if rows == previous or any(not isinstance(row, list) or len(row) != 4 for row in rows):
            raise K3Error('工单 BOM 数量配置查询返回了重复页或不完整的明细')
        yield from rows
        previous = rows
        offset += len(rows)


def _attach_imposition(client, orders):
    """Read the checkbox and paper denominator from the BOM assigned to each MO line."""
    by_bom = defaultdict(list)
    mixed = set()
    for order in orders:
        profile = order['imposition']
        count = Decimal(profile['count'] or '0')
        if not count.is_finite() or count < 0:
            raise K3Error('金蝶生产工单拼数无效')
        if not profile['bomId'] or count == 0 or (profile['type'] == '1' and count == 1
                                                and float(order['orderQuantity']).is_integer()):
            continue
        by_bom[profile['bomId']].append(profile)
        if profile['type'] == '2':
            mixed.add(profile['bomId'])
    ids = sorted(by_bom)
    if any(not value.isascii() or not value.isdecimal() for value in ids):
        raise K3Error('生产工单 BOM 标识无效，无法核对工序计划数')

    def read(worker, group):
        flags = defaultdict(dict)
        denominators = defaultdict(set)
        for bom, _, code, checked in _bom_quantity_rows(worker,
                'FID,F_ywzc_gxid,F_ywzc_gxid.FNumber,F_ywzc_gxid.F_PMGG_CHECKBOX',
                'FID IN (' + ','.join(group) + ') AND F_ywzc_gxid > 0', 'FID ASC,F_ywzc_gxid ASC'):
            if code and isinstance(checked, bool):
                rule = flags[str(bom)]
                code = str(code).strip()
                rule[code] = checked if rule.get(code, checked) == checked else None
        mixed_group = [bom for bom in group if bom in mixed]
        if mixed_group:
            for bom, _, _, value in _bom_quantity_rows(worker,
                    'FID,FMaterialIdChild,FMaterialIdChild.FNumber,FDenominator',
                    'FID IN (' + ','.join(mixed_group) + ") AND FMaterialIdChild.FNumber LIKE '10%'",
                    'FID ASC,FMaterialIdChild ASC,FDenominator ASC'):
                denominators[str(bom)].add(str(Decimal(str(value or 0)).normalize()))
        return group, flags, denominators

    groups = [ids[start:start+100] for start in range(0, len(ids), 100)]
    results = _parallel_k3_reads(client, groups, read) if len(groups) > 1 else (read(client, group) for group in groups)
    for group, flags, denominators in results:
        for bom in group:
            for profile in by_bom[bom]:
                profile['processFlags'] = flags[bom]
                profile['denominators'] = sorted(denominators[bom])


def _purchase_pages(client, form, fields, condition, sort, key_columns):
    """Use a stable entry/link order, including when K3 caps the requested page size."""
    offset = 0
    previous = None
    while True:
        page = client.query(form, fields, condition, limit=2000, start_row=offset, order_by=sort)
        if not page:
            return
        for row in page:
            if not isinstance(row, list) or len(row) != len(fields.split(',')):
                raise K3Error(f'{form} 返回了不完整的物料明细')
            key = tuple(int(row[i] or 0) for i in key_columns)
            if previous is not None and key <= previous:
                raise K3Error(f'{form} 物料明细分页返回重复或乱序行')
            previous = key
            yield row
        offset += len(page)


def _purchase_qty(value):
    number = Decimal(str(value or 0))
    if not number.is_finite() or number < 0:
        raise K3Error('采购申请数量或入库数量无效')
    return number


def _attach_purchase_materials(client, orders):
    """Join the MO line to its PPBOM and the requisition's source-entry links."""
    active = {(o['sourceHeaderId'], o['sourceEntryId']): o for o in orders}
    for order in orders:
        order['purchaseMaterials'] = []
    numbers = sorted({o['orderNo'] for o in orders})
    groups = [numbers[start:start+200] for start in range(0, len(numbers), 200)]
    if len(groups) < 2:
        for group in groups:
            _read_purchase_group(client, group, active)
    else:
        def read(worker, group):
            _read_purchase_group(worker, group, active)
        # Each group owns distinct production documents and hence disjoint orders.
        list(_parallel_k3_reads(client, groups, read))


def _read_purchase_group(client, group, active):
    quoted = ','.join("'" + number.replace("'", "''") + "'" for number in group)
    documents = set(group)
    headers = {key[0] for key, order in active.items() if order['orderNo'] in documents}
    if any(not header.isascii() or not header.isdecimal() for header in headers):
        raise K3Error('生产订单源单头标识无效，无法读取用料清单')
    by_entry = {}
    by_material = defaultdict(set)
    materials = {}
    demand_by_owner = {}
    base_required = defaultdict(Decimal)
    fields = ('FID,FEntity_FEntryId,FMOId,FMOEntryId,FMOBillNo,FMaterialId2.FNumber,'
              'FMaterialId2.FName,FUnitId2.FNumber,FMustQty,FBaseMustQty')
    for bom, entry, mo, line, bill, code, name, unit, qty, base in _purchase_pages(
            client, 'PRD_PPBOM', fields, 'FMOId IN (' + ','.join(sorted(headers)) + ')',
            'FID ASC,FEntity_FEntryId ASC', (0, 1)):
        if not code or not entry or Decimal(str(qty or 0)) <= 0:
            continue
        owner = (str(mo), str(line))
        demand_by_owner[owner] = bill
        key = (owner, code, unit)
        material = materials.setdefault(key, dict(materialCode=code, materialName=name or code,
                                                   unit=unit, requiredQuantity=0, purchases=[]))
        required = _purchase_qty(qty)
        material['requiredQuantity'] += required
        base_required[key] += _purchase_qty(base)
        by_entry[str(bom), str(entry)] = key
        by_material[bill, code, unit].add(key)
    fields = ('FID,FEntity_FEntryId,FEntity_Link_FLinkId,FBillNo,FDEMANDBILLNO,'
              'FMaterialId.FNumber,FUnitId.FNumber,FReqQty,FStockQty,FArrivalDate,FBaseUnitQty,'
              'FEntity_Link_FSTableName,FEntity_Link_FSBillId,FEntity_Link_FSId,FEntity_Link_FBaseUnitQty')
    condition = (f"FCancelStatus='A' AND FDocumentStatus='C' AND (FDEMANDBILLNO IN ({quoted}) "
                 f"OR ((FDEMANDBILLNO IS NULL OR FDEMANDBILLNO='') AND FBillNo IN ({quoted})))")
    entries = defaultdict(list)
    for row in _purchase_pages(client, 'PUR_Requisition', fields, condition,
                               'FID ASC,FEntity_FEntryId ASC,FEntity_Link_FLinkId ASC', (0, 1, 2)):
        entries[row[0], row[1]].append(row)
    for rows in entries.values():
        _, entry, _, bill, demand, code, unit, requested, received, date, base = rows[0][:11]
        requested, received = _purchase_qty(requested), _purchase_qty(received)
        demand = str(demand or '').strip() or bill
        linked = any(r[2] for r in rows)
        weights = defaultdict(Decimal)
        if linked:
            # The denominator includes shares belonging to inactive MO lines, too.
            total = sum(_purchase_qty(r[14]) for r in rows)
            for row in rows:
                target = by_entry.get((str(row[12]), str(row[13])))
                if (target and str(row[11]).upper() == 'T_PRD_PPBOMENTRY'
                        and target[1] == code and demand_by_owner[target[0]] == demand):
                    weights[target] += _purchase_qty(row[14])
        else:
            # A manually entered requisition can be attributed by demand bill
            # and material only when the entire bill has a single owner.
            owners = by_material.get((demand, code, unit), set())
            if len(owners) != 1:
                continue
            weights[next(iter(owners))] = total = Decimal(1)
        for key, weight in weights.items():
            if not weight or not total or key[0] not in active:
                continue
            material = materials[key]
            numerator, denominator = weight, total
            if unit != material['unit']:
                # Convert the purchase unit through the two ERP base quantities.
                if not requested or not base or not base_required[key]:
                    continue
                numerator *= _purchase_qty(base) * material['requiredQuantity']
                denominator *= requested * base_required[key]
            def allocated(quantity):
                return float((quantity * numerator / denominator).quantize(Decimal('0.000001'), rounding=ROUND_DOWN))
            material['purchases'].append(dict(billNo=bill, entryId=str(entry), unit=unit,
                requestedQuantity=float(requested), receivedQuantity=float(received),
                expectedQuantity=allocated(requested), availableQuantity=allocated(received),
                arrivalTime=_plan_time(date, 'FArrivalDate')))
    for (owner, _, _), material in materials.items():
        if owner in active:
            material['requiredQuantity'] = float(material['requiredQuantity'])
            active[owner]['purchaseMaterials'].append(material)


def build_payload(*, include_terminal_orders: bool = False, orders_only: bool = False,
                  aps_token: str | None = None) -> dict:
    started = datetime.now(ZoneInfo('Asia/Shanghai'))
    order_from = started.date() - timedelta(days=K3_MO_WINDOW_DAYS - 1)
    order_until = started.date() + timedelta(days=1)
    client = K3Client(full_snapshot=not include_terminal_orders)
    max_rows = int(os.getenv("K3_MAX_ORDER_ROWS", "20"))
    now = started.astimezone(timezone.utc).isoformat()
    order_rows = production_order_rows(
        client, order_from, order_until,
        page_size=max(1, max_rows) if include_terminal_orders else max(1, min(int(os.getenv("K3_MAX_ORDER_ROWS", "1000")), 1000)),
        complete=not include_terminal_orders,
    )
    dated_orders = []
    for row in order_rows:
        if not isinstance(row, list) or len(row) < 7:
            continue
        order_time = _plan_time(row[2], 'FDate', required=True)
        if order_from <= datetime.fromisoformat(order_time).date() < order_until:
            dated_orders.append((row, order_time))
    sales_demand_customers = _sales_demand_customers(client, [row for row, _ in dated_orders])
    sales_demand_form = os.getenv("K3_FORM_SALES_DEMAND", "ZC_SCBOS_SCXQD")
    products: dict[str, dict] = {}
    routes: list[dict] = []
    route_views: dict[str, dict] = {}
    resource_rows: dict[str, dict] = {}
    shift_templates: list[dict] = []
    material_rows: dict[str, dict] = {}
    customers: dict[str, dict] = {}
    orders: list[dict] = []
    # K3 can return several requirement lines with the same production-order
    # header and material (for example, one line per sales demand).  The APS
    # contract needs a unique row key, while MES matching continues to use the
    # human-facing order number, material and process fields below.
    order_id_occurrences: dict[str, int] = {}
    unmapped_customer_orders: list[str] = []
    excluded_status_counts: dict[str, int] = {}
    excluded_bill_type_count = 0
    excluded_quantity_count = 0
    for row, order_time in dated_orders:
        if len(row) < 15 or not _mo_status(row[14]):
            raise K3Error('生产订单缺少业务状态 FStatus，不能执行状态筛选')
        if len(row) < 17 or not _mo_status(row[15]) or not _mo_status(row[16]):
            raise K3Error('生产订单缺少单据类型 FBillType，不能执行单据类型筛选')
        if _mo_status(row[15]) not in K3_MO_BILL_TYPES:
            excluded_bill_type_count += 1
            continue
        business_status = _mo_status(row[14])
        # 防止源端过滤未生效时将终态订单继续传给 Node-RED。
        if business_status in K3_MO_EXCLUDED_STATUSES:
            label = K3_MO_BUSINESS_STATUSES.get(business_status, business_status)
            excluded_status_counts[label] = excluded_status_counts.get(label, 0) + 1
            continue
        fid, order_no, _, status, product_code, product_name, quantity = row[:7]
        try:
            source_quantity = Decimal(str(quantity))
        except (InvalidOperation, ValueError) as exc:
            raise K3Error(f'生产订单 {order_no} 的 FQty 无效') from exc
        if not source_quantity.is_finite():
            raise K3Error(f'生产订单 {order_no} 的 FQty 无效')
        if source_quantity < 500:
            excluded_quantity_count += 1
            continue
        if not product_code:
            if not include_terminal_orders:
                raise K3Error(f'生产订单 {order_no} 缺少物料编码，未更新计划池')
            continue
        product_code = str(product_code)
        specification = str(row[13] or "").strip() if len(row) > 13 else ""
        product = products.setdefault(product_code, {"productId": product_code, "productCode": product_code, "productName": product_name or product_code, "specification": specification or None, "unit": "件", "bom": {"items": []}, "sourceUpdateTime": now})
        if specification and not product.get("specification"):
            product["specification"] = specification
        # FCustId is empty on PRD_MO in this K3 tenant.  Resolve it from the
        # referenced custom sales-demand document before building APS orders.
        customer_code = str(row[10] or "").strip() if len(row) > 10 else ""
        customer_name = str(row[11] or customer_code).strip() if len(row) > 11 else customer_code
        sales_demand_no = str(row[12] or "").strip() if len(row) > 12 else ""
        if not customer_code and sales_demand_no in sales_demand_customers:
            customer_code, customer_name = sales_demand_customers[sales_demand_no]
        customer_id = customer_code
        base_order_id = f"{fid}-{product_code}"
        plan_start = _plan_time(row[7], 'FPlanStartDate')
        plan_finish = _plan_time(row[8], 'FPlanFinishDate', required=True)
        if customer_id:
            customers.setdefault(customer_id, {
                "customerId": customer_id,
                "customerCode": customer_code or customer_id,
                "customerName": customer_name or customer_id,
                "customerGrade": "C",
                "sourceUpdateTime": now,
            })
        else:
            unmapped_customer_orders.append(str(order_no))
        occurrence = order_id_occurrences.get(base_order_id, 0)
        order_id_occurrences[base_order_id] = occurrence + 1
        order_id = base_order_id if occurrence == 0 else f"{base_order_id}-{occurrence + 1}"
        line_base = sales_demand_no or "LINE"
        order_line_no = f"{line_base}-{product_code}"
        if occurrence:
            order_line_no = f"{order_line_no}-{occurrence + 1}"
        orders.append({
            # Keep the source identifiers themselves as the APS key.  FID is
            # included only to distinguish multiple product lines sharing one
            # production-order number; no transport prefix is added.
            "orderId": order_id, "sourceHeaderId": str(fid), "sourceEntryId": str(row[17]),
            "orderNo": str(order_no),
            "orderTime": order_time,
            "orderLineNo": order_line_no,
            "businessStatus": business_status,
            "businessStatusName": K3_MO_BUSINESS_STATUSES.get(business_status, business_status),
            "documentStatus": str(status or ''),
            "billTypeCode": _mo_status(row[15]),
            "billTypeName": _mo_status(row[16]),
            "customerId": customer_id,
            "productId": product_code,
            "specification": specification or product.get("specification"),
            "salesOrderNo": sales_demand_no or None,
            "orderQuantity": float(quantity or 0),
            "imposition": {"type": str(row[18] or '').strip(),
                           "count": str(row[19]) if row[19] not in (None, '') else None,
                           "bomId": str(row[20] or '')},
            "quantityUnit": "件",
            "plannedStartTime": plan_start,
            "plannedFinishTime": plan_finish,
            "customerDueTime": plan_finish,
            "priority": "normal",
            "materialReadyStatus": "UNKNOWN",
            "sourceUpdateTime": now,
        })

    existing = tracked_source_lines(aps_token)
    orders, terminal_updates = resolve_order_lines(client, orders, existing, now)

    _attach_imposition(client, orders)
    _attach_purchase_materials(client, orders)
    for update in terminal_updates:
        if 'identityReview' in update:
            update['purchaseIdentityUnresolved'] = True
            update['sourceUpdateTime'] = now

    if orders_only:
        # Always return the complete order window and explicit terminal updates.
        # Only new lines, changed quantities/products or missing product masters
        # need BOM/route detail reads during a manual order-pool refresh.
        pool_entities = {'customers': list(customers.values()), 'orders': orders + terminal_updates}
        needed = _products_for_order_refresh(orders, existing)
        products = {code: product for code, product in products.items() if code in needed}
        pool_snapshot = {'sourceUpdatedAt': now, 'ordersComplete': True, 'entities': pool_entities,
                         'sourceDiagnostics': {'scope': 'orders', 'catalogProducts': len(products),
                                               'terminalUpdates': len(terminal_updates)}}
        if not products:
            return pool_snapshot

    # ENG_Route is the K3 manufacturing route master.  Query it once and
    # load the detailed route only for products represented by current orders.
    # Its RouteOperDetail rows contain the real work-center mapping that the
    # BOM custom entity does not expose.
    route_form = os.getenv("K3_FORM_ROUTE", "ENG_Route")
    route_fields = os.getenv(
        "K3_ROUTE_FIELDS",
        "FID,FNumber,FName,FDocumentStatus,FMaterialId.FNumber,FMaterialId.FName,FEffectDate,FExpireDate,FModifyDate",
    )
    route_rows = _optional_query(client, route_form, route_fields, int(os.getenv("K3_MAX_ROUTE_ROWS", str(max_rows * 3))))
    route_by_product: dict[str, list] = {}
    bom_sync_errors: list[dict[str, str]] = []
    for row in route_rows:
        if not isinstance(row, list) or len(row) < 5:
            continue
        material_code = str(row[4] or "").strip()
        if material_code:
            route_by_product.setdefault(material_code, []).append(row)

    order_nos_by_product: dict[str, list[str]] = {}
    for order in orders:
        order_nos_by_product.setdefault(order["productId"], []).append(order["orderNo"])
    bom_index = _bom_index(client, products)
    catalogs = _read_product_catalogs(client, products, route_form, route_by_product, bom_index)
    for product_code, (bom, bom_key, errors, route_view, processes, resources) in zip(products, catalogs):
        product = products[product_code]
        bom_sync_errors.extend(errors)
        bom_id, bom_no = bom_key or (product_code, product_code)
        if bom_key:
            source_time = _iso(bom.get("ModifyDate"), now)
            product["sourceUpdateTime"] = source_time
            product["bomVersion"] = str(bom_no)
            items = [_bom_item(row) for row in bom.get("TreeEntity") or []
                     if isinstance(row, dict) and (row.get("MATERIALIDCHILD") or row.get("MATERIALIDCHILD_Id"))]
            product["bom"] = {"items": items}
            for item in items:
                material_rows[item["materialCode"]] = {
                    "materialId": item["materialId"], "materialCode": item["materialCode"],
                    "materialName": item["materialName"], "availableQuantity": item["availableQuantity"],
                    "unit": item["unit"], "sourceUpdateTime": source_time,
                }
        route_source = ""
        if processes:
            route_source = "K3_ENG_Route"
            route_views[product_code] = route_view
            for resource in resources:
                for process in processes:
                    if resource.get("resourceCode") in (process.get("resourceCandidates") or []):
                        _merge_resource(resource_rows, resource, product_code, process.get("processCode", ""))
        else:
            for process in bom.get("T_ENG_BOMgxmx") or []:
                operation = process.get("F_ywzc_gxid") or {}
                code = str(operation.get("Number") or "").strip()
                if not code:
                    # K3 may return an empty custom route row while the BOM
                    # is still being maintained.  Do not turn its sequence
                    # number into a fake operation code.
                    continue
                processes.append({"processId": f"{bom_id}-{code}", "processCode": code, "processName": _first(operation.get("Name")) or code, "sequenceNo": int(process.get("Seq") or len(processes) + 1), "required": True, "standardDuration": 0, "durationUnit": "minute", "constraints": {"durationSource": "K3_STANDARD_TIME_MISSING", "sourceOperationId": operation.get("Id")}})
            processes = _normalize_processes(processes, f"{bom_id}-{product_code}")
            route_source = "K3_ENG_BOM.T_ENG_BOMgxmx" if processes else ""
        if processes or bom_key:
            route_row = (route_by_product.get(product_code) or [None])[0]
            source_route_id = str((route_views.get(product_code) or {}).get("Id") or (route_row[0] if route_row else bom_id))
            source_route_code = str((route_row[1] if route_row and len(route_row) > 1 else None) or bom_no)
            # K3 route/BOM numbers are reusable across products, while APS
            # enforces uniqueness on (routeCode, routeVersion).  Scope the
            # stored code to both the source route and product just as the
            # route id above (a displayed BOM number can also be reused).
            route_code = f"{source_route_code}-{source_route_id}-{product_code}"
            source_time = _iso((route_views.get(product_code) or {}).get("ModifyDate"), product.get("sourceUpdateTime") or now)
            # A single K3 route master can be referenced by several products;
            # APS route rows are product-scoped, so include the product in the
            # stable key to avoid merging their operation sets.
            route_id = f"{source_route_id}-{product_code}"
            routes.append({"routeId": route_id, "routeCode": route_code, "routeVersion": "1", "productId": product_code, "sourceUpdateTime": source_time, "name": str((route_views.get(product_code) or {}).get("Name") or route_code), "category": "K3Cloud", "products": [product_code], "orders": order_nos_by_product.get(product_code, []), "structure": [x["processName"] for x in processes], "processes": processes, "source": route_source, **_bom_route_metadata(bom)})
    inventory = []
    try:
        inv_rows = client.query("STK_Inventory", "FMATERIALID.FNumber,FMATERIALID.FName,FSTOCKID.FNumber,FLOT.FNumber,FBASEUNITID.FNumber,FBASEQTY", limit=int(os.getenv("K3_MAX_INVENTORY_ROWS", "500")))
        for row in inv_rows:
            if isinstance(row, list) and len(row) >= 6:
                material_rows.setdefault(str(row[0]), {"materialId": str(row[0]), "materialCode": str(row[0]), "materialName": row[1] or str(row[0]), "availableQuantity": float(row[5] or 0), "unit": row[4] or "件", "sourceUpdateTime": now})
    except K3SyncDeadlineExceeded:
        raise
    except K3Error:
        pass
    # K3 can contain multiple BOM records sharing a displayed number. APS has
    # a unique (routeCode, version) key, so retain the source number in
    # j_route_data and make the transport key deterministic for duplicates.
    seen_route_codes: set[tuple[str, str]] = set()
    for route in routes:
        key = (str(route["routeCode"]), str(route["routeVersion"]))
        if key in seen_route_codes:
            route["routeCode"] = f'{route["routeCode"]}-{route["productId"]}'
        seen_route_codes.add((str(route["routeCode"]), str(route["routeVersion"])))
    if orders_only:
        pool_entities.update(products=list(products.values()), routes=routes,
                             resources=list(resource_rows.values()),
                             materialInventory=list(material_rows.values()))
        return pool_snapshot

    # Optional K3 master forms can be enabled without changing the flow.  The
    # adapter intentionally returns an empty entity when a form is absent or
    # unauthorized; Node-RED still records the successful source response and
    # the APS page exposes the missing-data gate.
    resource_form = os.getenv("K3_FORM_RESOURCE", "ENG_WorkCenter")
    resource_fields = os.getenv("K3_RESOURCE_FIELDS", "FID,FNumber,FName,FDeptID.FNumber,FDeptID.FName,FDocumentStatus")
    for row in _optional_query(client, resource_form, resource_fields, int(os.getenv("K3_MAX_RESOURCE_ROWS", "2000"))):
        if not isinstance(row, list) or len(row) < 3 or not row[1]:
            continue
        code = str(row[1]); item = {"resourceId": code, "resourceCode": code, "resourceName": str(row[2] or code), "workshopCode": str(row[3] or row[4] or "") or None, "resourceType": "work_center", "status": "available", "enabled": True, "capability": {"processCodes": [], "productIds": [], "source": f"K3_{resource_form}"}, "sourceUpdateTime": now}
        _merge_resource(resource_rows, item, "", "")

    # ENG_Shift is the K3 shift master.  It is separate from dated calendar
    # exceptions, so it is sent through the APS calendar-template endpoint.
    # A missing shift master leaves the entity empty and is visible as a data
    # quality gate in the calendar page.
    shift_form = os.getenv("K3_FORM_SHIFT", "ENG_Shift")
    shift_fields = os.getenv("K3_SHIFT_FIELDS", "FID,FNumber,FName")
    for row in _optional_query(client, shift_form, shift_fields, int(os.getenv("K3_MAX_SHIFT_ROWS", "200"))):
        if not isinstance(row, list) or len(row) < 3 or not row[0]:
            continue
        try:
            detail = client.view(shift_form, {"Id": str(row[0])})
        except K3SyncDeadlineExceeded:
            raise
        except Exception:
            continue
        slices = []
        for item in detail.get("ShiftData") or []:
            start, end = _clock(item.get("StartTime")), _clock(item.get("EndTime"))
            if not start or not end:
                continue
            slice_ref = item.get("ShiftSliceId") or {}
            slices.append({"name": _name(slice_ref) or f"班次{item.get('Seq') or len(slices) + 1}", "start": start, "end": end, "break": 0})
        if slices:
            shift_templates.append({
                "id": str(row[0]),
                "name": _first(detail.get("Name")) or str(row[2] or row[1]),
                "scope": "全厂" if _number(detail.get("UseOrgId")) in {"100", "1"} else (_number(detail.get("UseOrgId")) or "K3"),
                "shifts": slices,
                "hours": float(detail.get("AllHours") or sum(float(x.get("hours") or 0) for x in detail.get("ShiftData") or [])),
                "overnight": any(x["end"] <= x["start"] for x in slices),
                "effective": _iso(detail.get("EffectDate"), now)[:10],
                "active": str(detail.get("ForbidStatus") or "A") == "A",
                "sourceUpdateTime": _iso(detail.get("ModifyDate"), now),
            })

    # Calendar/shift tables vary by K3 manufacturing installation.  Their
    # fields are configurable, but the default points at the standard ENG
    # calendar object and never fabricates a working day when it is missing.
    calendar_form = os.getenv("K3_FORM_CALENDAR", "ENG_Calendar")
    calendar_fields = os.getenv("K3_CALENDAR_FIELDS", "FID,FNumber,FName,FDate,FStartTime,FEndTime,FWorkCenterId.FNumber,FIsWorkingDay")
    calendar = []
    for row in _optional_query(client, calendar_form, calendar_fields, int(os.getenv("K3_MAX_CALENDAR_ROWS", "5000"))):
        if not isinstance(row, list) or len(row) < 4 or not row[3]:
            continue
        calendar.append({"calendarId": str(row[0]), "workshopCode": str(row[6] or "") if len(row) > 6 else None, "calendarDate": str(row[3]), "workingDay": bool(row[7]) if len(row) > 7 and row[7] is not None else True, "workPeriods": ([{"name": "K3", "start": str(row[4] or ""), "end": str(row[5] or ""), "break": 0}] if len(row) > 5 and row[4] and row[5] else []), "sourceUpdateTime": now})

    process_count = sum(len(route.get("processes") or []) for route in routes)
    return {"sourceUpdatedAt": now, "ordersComplete": not include_terminal_orders, "entities": {"customers": list(customers.values()), "products": list(products.values()), "routes": routes, "toolChangeover": [], "materialInventory": list(material_rows.values()), "resources": list(resource_rows.values()), "calendar": calendar, "shiftTemplates": shift_templates, "orders": orders + terminal_updates, "mesEvents": [], "mesDeviceEvents": [], "mesReceipts": []}, "sourceDiagnostics": {"orderDateFilter": {"field": "FDate", "days": K3_MO_WINDOW_DAYS, "fromInclusive": order_from.isoformat(), "toExclusive": order_until.isoformat(), "excludedAfterQuery": len(order_rows) - len(dated_orders)}, "orderQuantityFilter": {"field": "FQty", "minimumInclusive": 500, "excludedAfterQuery": excluded_quantity_count}, "orderBillTypeFilter": {"field": "FBillType.FNumber", "allowedCodes": list(K3_MO_BILL_TYPES), "allowedNames": list(K3_MO_BILL_TYPES.values()), "excludedAfterQuery": excluded_bill_type_count}, "orderStatusFilter": {"field": "FStatus", "excludedCodes": ["5", "6", "7"], "excludedNames": ["完工", "结案", "结算"], "sourceReturned": len(order_rows), "excludedAfterQuery": excluded_status_counts, "eligibleOrders": len(orders), "terminalUpdates": len(terminal_updates)}, "routeSource": "ENG_Route with BOM fallback", "resourceSource": resource_form, "calendarSource": calendar_form, "shiftSource": shift_form, "salesDemandCustomerSource": sales_demand_form, "routeCount": len(routes), "routeProcessCount": process_count, "routesWithoutProcesses": sum(1 for route in routes if not route.get("processes")), "resourceCount": len(resource_rows), "calendarCount": len(calendar), "shiftTemplateCount": len(shift_templates), "customerCount": len(customers), "unmappedCustomerOrderCount": len(unmapped_customer_orders), "unmappedCustomerOrders": unmapped_customer_orders[:100], "bomSyncErrorCount": len(bom_sync_errors), "bomSyncErrors": bom_sync_errors[:100], "standardTimePolicy": "K3 Activity1Qty only; missing remains zero and blocks scheduling"}}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path not in {"/api/aps/production/full", "/api/aps/production/incremental"}:
            self.send_error(404)
            return
        if not _source_request_authorized(self.headers.get("Authorization")):
            self.send_error(401, "Node-RED source token required")
            return
        aps_token = self.headers.get('X-APS-Token')
        if not _FULL_SYNC_LOCK.acquire(blocking=False):
            _report_sync_failure(self.headers.get('X-APS-Sync-Batch'), 'K3 全量同步正在运行，请稍后重试', aps_token)
            body = json.dumps({"error": "K3 全量同步正在运行，请稍后重试"}, ensure_ascii=False).encode()
            self.send_response(409)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        try:
            incremental = path.endswith("/incremental")
            payload = build_payload(include_terminal_orders=incremental,
                                    orders_only=not incremental and self.headers.get('X-APS-Sync-Scope') == 'orders',
                                    aps_token=aps_token)
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as exc:  # do not expose credentials or response bodies
            _report_sync_failure(self.headers.get('X-APS-Sync-Batch'), str(exc), aps_token)
            body = json.dumps({"error": str(exc)}).encode()
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        finally:
            _FULL_SYNC_LOCK.release()

    def log_message(self, fmt: str, *args: Any) -> None:
        print("[k3-adapter] " + fmt % args)


if __name__ == "__main__":
    host = os.getenv("K3_ADAPTER_HOST", "127.0.0.1")
    port = int(os.getenv("K3_ADAPTER_PORT", "9001"))
    print(f"K3Cloud source adapter listening on http://{host}:{port}")
    ThreadingHTTPServer((host, port), Handler).serve_forever()
