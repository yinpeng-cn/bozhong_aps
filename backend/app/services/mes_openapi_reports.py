"""Read MES report quantities and reconcile them with APS production tasks."""
from collections import Counter
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import json
import time
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from sqlalchemy import text

from app.services.mes_execution import receive_mes_event

PAGE_SIZE = 50
MAX_PAGES = 100
PULL_BUDGET = 45
IDENTITY = ('reportCode', 'manufactureOrderId', 'itemId', 'processId')
TEXT_FIELDS = IDENTITY + (
    'manufactureOrderCode', 'saleOrderCode', 'itemCode', 'processCode',
    'processName', 'workShopName', 'unitName',
)
QUANTITY_FIELDS = ('qty', 'qualifiedQty', 'unqualifiedQty')


class ReportSnapshot(list):
    """Fetched report rows plus whether the provider returned a full snapshot.

    Some deployed MES instances advertise multiple pages but ignore the page
    argument and return the first page repeatedly.  Keeping the completeness
    bit next to the rows lets the caller stage the rows that were actually
    returned without marking older inbox rows as absent.
    """

    def __init__(self, rows=(), *, complete=True, expected=None):
        super().__init__(rows)
        self.complete = complete
        self.expected = expected


def _error(status, code, message):
    return HTTPException(status, detail={'code': code, 'message': message})


def _upstream_error():
    return _error(502, 'MES_REPORT_RESPONSE_INVALID', 'MES 报工接口返回的数据或分页不符合约定，本次未导入')


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _record(raw):
    if not isinstance(raw, dict):
        raise _upstream_error()
    result = {}
    for field in TEXT_FIELDS:
        val = raw.get(field)
        if val is not None and (not isinstance(val, str) or len(val) > 512):
            raise _upstream_error()
        result[field] = val.strip() or None if val is not None else None
    try:
        # A voucher date is never interpreted as an execution timestamp.
        voucher = raw.get('voucherDate')
        if voucher is not None and not isinstance(voucher, str):
            raise ValueError()
        result['voucherDate'] = ((date.fromisoformat(voucher) if len(voucher) == 10
                                  else datetime.fromisoformat(voucher).date()).isoformat()
                                 if voucher is not None else None)
        for field in QUANTITY_FIELDS:
            value = raw.get(field)
            if value is None:
                result[field] = None
                continue
            if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
                raise ValueError()
            n = Decimal(value)
            if not n.is_finite() or len(n.as_tuple().digits) > 40 or abs(n.as_tuple().exponent) > 40:
                raise ValueError()
            fixed = format(n, 'f')
            result[field] = (fixed.rstrip('0').rstrip('.') if '.' in fixed else fixed) if n else '0'
    except (ValueError, ArithmeticError):
        raise _upstream_error() from None
    return result


def fetch_reports(settings):
    url = settings.mes_report_openapi_url.strip()
    ak = settings.mes_report_openapi_appkey.get_secret_value()
    sk = settings.mes_report_openapi_secret.get_secret_value()
    try:
        parsed = urlsplit(url)
        valid_url = (parsed.scheme in {'http', 'https'} and parsed.hostname and
                     not (parsed.username or parsed.password or parsed.query or parsed.fragment))
    except ValueError:
        valid_url = False
    if not valid_url or not ak or not sk:
        raise _error(503, 'MES_REPORT_OPENAPI_NOT_CONFIGURED', '请配置 MES 报工查询地址和签名凭据')

    records = []
    first_page_rows = None
    seen_page_fingerprints = set()
    snapshot = None
    deadline = time.monotonic() + PULL_BUDGET
    # Connect directly; follow no redirects so signed headers stay on this configured endpoint.
    with httpx.Client(trust_env=False, follow_redirects=False) as client:
        for page in range(1, MAX_PAGES + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _error(504, 'MES_REPORT_TIMEOUT', 'MES 报工查询超时，本次未导入')
            stamp = str(time.time_ns() // 1_000_000)
            headers = {'Content-Type': 'application/json', 'appkey': ak, 'timestamp': stamp,
                       'signature': hashlib.md5((ak + sk + stamp).encode('utf-8')).hexdigest()}
            try:
                # Customer MES deployments expose the same paged endpoint with
                # either the legacy ``pageNo/pageSize`` names or the
                # MyBatis-Plus ``current/size`` names.  Send both aliases so
                # the provider can consume the one it implements.  Unknown
                # query parameters are ignored by both versions, while this
                # prevents a second-page request from silently returning page
                # one (the old behaviour when only pageNo/pageSize were sent).
                response = client.get(url, headers=headers, params={
                    'pageNo': page, 'pageSize': PAGE_SIZE,
                    'current': page, 'size': PAGE_SIZE,
                },
                                      timeout=min(10, remaining))
            except httpx.TimeoutException:
                raise _error(504, 'MES_REPORT_TIMEOUT', 'MES 报工查询超时，本次未导入') from None
            except (httpx.RequestError, httpx.InvalidURL):
                raise _error(502, 'MES_REPORT_UNAVAILABLE', '无法连接 MES 报工接口，本次未导入') from None
            if not response.is_success:
                raise _error(502, 'MES_REPORT_HTTP_ERROR', f'MES 报工接口返回 HTTP {response.status_code}，本次未导入')
            try:
                body = response.json(parse_float=Decimal)
            except ValueError:
                raise _upstream_error() from None
            if not isinstance(body, dict) or type(body.get('code')) is not int:
                raise _upstream_error()
            if body['code'] != 200 or body.get('success') is not True:
                raise _error(502, 'MES_REPORT_BUSINESS_ERROR', f'MES 报工接口业务码 {body["code"]}，本次未导入')
            result = body.get('result')
            if not isinstance(result, dict):
                raise _upstream_error()
            current, size, total, pages, rows = (result.get(k) for k in ('current', 'size', 'total', 'pages', 'records'))
            if (any(type(n) is not int for n in (current, size, total, pages)) or not isinstance(rows, list)
                    or not 1 <= size <= PAGE_SIZE or total < 0
                    or pages != (total + size - 1) // size
                    or current < 1 or current > pages
                    or (snapshot is not None and snapshot != (size, total, pages))):
                raise _upstream_error()
            if pages > MAX_PAGES:
                raise _error(502, 'MES_REPORT_SNAPSHOT_TOO_LARGE', 'MES 报工数据超过单次同步上限，本次未导入')
            # Normalize before fingerprinting.  ``parse_float=Decimal`` is
            # intentional for quantity precision, but Decimal is not JSON
            # serializable by the default encoder used by ``_dump``.
            normalized = [_record(row) for row in rows]
            page_fingerprint = _dump(normalized)
            if page == 1:
                first_page_rows = page_fingerprint
            elif current != page:
                # A live customer endpoint currently ignores pageNo/current
                # and repeats page one.  Do not reject the usable first page,
                # but mark the snapshot incomplete so staging will preserve
                # previously imported rows that were not returned this time.
                if current == 1 and first_page_rows == page_fingerprint:
                    return ReportSnapshot(records, complete=False, expected=total)
                raise _upstream_error()
            elif page_fingerprint in seen_page_fingerprints:
                # Some gateways rewrite the page metadata while still
                # returning the same rows.  A repeated page is incomplete
                # even when ``current`` happens to equal the requested page.
                return ReportSnapshot(records, complete=False, expected=total)
            expected_rows = min(size, max(total - (current - 1) * size, 0))
            if len(rows) != expected_rows:
                raise _upstream_error()
            snapshot = (size, total, pages)
            seen_page_fingerprints.add(page_fingerprint)
            records.extend(normalized)
            if page >= pages:
                return ReportSnapshot(records, complete=True, expected=total)
    raise _upstream_error()


def _source_key(row):
    if not all(row.get(field) for field in IDENTITY):
        return None
    return hashlib.sha256(_dump([row[field] for field in IDENTITY]).encode()).hexdigest()


def stage_reports(db, records, *, complete=None):
    """The provider exposes no line ID. Only unique, unchanged groups are confirmable."""
    if complete is None:
        complete = getattr(records, 'complete', True)
    keys = Counter(_source_key(row) for row in records)
    stats = {'fetched': len(records), 'new': 0, 'unchanged': 0, 'conflicts': 0,
             'missingIdentity': keys.get(None, 0), 'complete': bool(complete),
             'expected': getattr(records, 'expected', None)}
    processed = set()
    for row in records:
        key = _source_key(row)
        if key is None or key in processed:
            continue
        processed.add(key)
        observed = {k: v for k, v in row.items() if k not in {'processName', 'workShopName'}}
        digest = hashlib.sha256(_dump(observed).encode()).hexdigest()
        values = {'key': key, 'digest': digest, 'report': _dump(row), 'conflict': keys[key] > 1}
        inserted = db.execute(text('''
            insert into t_int_mes_report_inbox (c_source_key,c_fingerprint,j_report,b_conflict)
            values (:key,:digest,cast(:report as jsonb),:conflict)
            on conflict (c_source_key) do nothing returning b_conflict
        '''), values).first()
        conflict = inserted.b_conflict if inserted else db.execute(text('''
            update t_int_mes_report_inbox set
                b_conflict=b_conflict or :conflict or c_fingerprint<>:digest, b_present=true
            where c_source_key=:key returning b_conflict
        '''), values).scalar_one()
        stats['conflicts' if conflict else 'new' if inserted else 'unchanged'] += keys[key]
    if complete:
        db.execute(text('''update t_int_mes_report_inbox
            set b_present=false where b_present and not (c_source_key=any(:keys))'''), {'keys': sorted(processed)})
    return stats


def _item(row):
    return {'sourceKey': row['c_source_key'], 'report': row['j_report'],
            'status': 'conflict' if row['b_conflict'] else 'imported' if row['c_event_id']
                      else 'pending' if row['b_present'] else 'absent',
            'eventId': row['c_event_id'], 'taskId': row['c_task_id']}


# Prefer the matching sales reference before filtering out released tasks. A
# voucher for a closed line must not fall back to its still-active sibling.
REPORT_TASK_MATCHES = """
    select work.*, o.c_order_line_no as "orderLine", o.c_sales_order_no as "salesOrder", o.c_order_no as "orderNo",
        coalesce(work.task_released, o.j_route_snapshot->>'erpBusinessStatus' in ('已完工','完工','结案','结算'), false) as released,
        dense_rank() over (order by coalesce(o.c_sales_order_no=(input.report->>'saleOrderCode'), false) desc,
                                    (work."taskId" is not null) desc) as match_rank
    from t_ord_base_production_order o
    left join lateral (
        select t.c_task_id as "taskId", v.c_schedule_version_no as "versionNo",
            t.d_plan_start_time as "planStart", t.d_plan_end_time as "planEnd",
            r.c_resource_code as "resourceCode", p.c_process_name as "processName",
            v.c_schedule_status='formal' as is_formal, active.c_task_id is null as task_released
        from visible_tasks t join t_aps_version_schedule_version v using(c_schedule_version_id)
        join t_ord_route_order_process op using(c_order_process_id)
        join t_mst_route_process p using(c_process_id)
        left join t_res_base_resource r on r.c_resource_id=t.c_resource_id
        left join t_int_mes_dispatch_task d using(c_schedule_version_id,c_task_id)
        left join v_aps_effective_schedule_task active on active.c_task_id=t.c_task_id
        where t.c_order_id=o.c_order_id and p.c_process_code=input.report->>'processCode'
          and t.c_task_status not in ('cancelled','pending_schedule') and (v.c_schedule_status='formal'
              or (v.c_schedule_status='archived' and (d.c_status<>'failed'
                  or (active.c_task_id is null and v.d_adopted_time is not null))))
    ) work on true
    where o.c_order_no=input.report->>'manufactureOrderCode' and o.c_product_id=input.report->>'itemCode'
"""


def list_reports(db, page, page_size, user_id):
    from app.services.schedule_visibility import visible_tasks
    cte,params,restricted=visible_tasks(db,user_id)
    reports=cte+''', reports as (
        select c_source_key,j_report,b_conflict,b_present,c_event_id,c_task_id,
            j_report->>'voucherDate' as report_day,'mes' as origin from t_int_mes_report_inbox
        union all
        select e.c_event_id,jsonb_build_object('reportCode',e.c_event_id,'qty',e.n_report_quantity,
            'voucherDate',(e.d_event_time at time zone 'Asia/Shanghai')::date),false,true,
            e.c_event_id,e.c_task_id,((e.d_event_time at time zone 'Asia/Shanghai')::date)::text,'manual'
        from t_mes_actual_execution e where e.j_event_data->>'source'='aps-quantity-report' and e.c_event_type='report'
    ), scoped_reports as (
        select b.* from reports b where (not :restricted or exists(
            select 1 from visible_tasks t join t_ord_base_production_order o using(c_order_id)
            join t_ord_route_order_process op using(c_order_process_id)
            join t_mst_route_process p using(c_process_id)
            where t.c_task_id=b.c_task_id or (b.c_task_id is null
              and o.c_order_no=b.j_report->>'manufactureOrderCode' and o.c_product_id=b.j_report->>'itemCode'
              and p.c_process_code=b.j_report->>'processCode')))
        and (b.c_event_id is not null or not b.b_present or b.b_conflict or not exists (
            select 1 from (select b.j_report as report) input
            cross join lateral (''' + REPORT_TASK_MATCHES + ''') matches
            where matches.match_rank=1 having bool_and(matches.released)
        ))
    )'''
    params.update(restricted=restricted,limit=page_size,offset=(page-1)*page_size)
    total=db.execute(text(reports+' select count(*) from scoped_reports'),params).scalar_one()
    rows=db.execute(text(reports+''', page_rows as (
        select * from scoped_reports order by (c_event_id is null and b_present) desc,report_day desc nulls last,c_source_key
        limit :limit offset :offset
    )
    select b.*,v.c_schedule_version_no,o.c_order_no,o.c_product_id,p.c_process_code,p.c_process_name
    from page_rows b left join t_aps_task_schedule_task t on t.c_task_id=b.c_task_id
    left join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
    left join t_ord_base_production_order o on o.c_order_id=t.c_order_id
    left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
    left join t_mst_route_process p on p.c_process_id=op.c_process_id
    order by (b.c_event_id is null and b.b_present) desc,b.report_day desc nulls last,b.c_source_key
    '''), params).mappings()
    items = []
    for row in rows:
        item = {**_item(row), 'versionNo': row['c_schedule_version_no'], 'origin': row['origin']}
        if row['origin'] == 'manual':
            item['report'].update(manufactureOrderCode=row['c_order_no'], itemCode=row['c_product_id'],
                                  processCode=row['c_process_code'], processName=row['c_process_name'])
        items.append(item)
    return {'items': items, 'total': total, 'page': page, 'pageSize': page_size}


def _get_report(db, source_key, *, lock=False):
    suffix = ' for update' if lock else ''
    row = db.execute(text('select * from t_int_mes_report_inbox where c_source_key=:key' + suffix),
                     {'key': source_key}).mappings().first()
    if row is None:
        raise _error(404, 'MES_REPORT_NOT_FOUND', '找不到该报工明细')
    return row


def matching_tasks(db, row, user_id, task_id=None):
    from app.services.schedule_visibility import visible_tasks
    cte, scope, _ = visible_tasks(db, user_id)
    rows = db.execute(text(cte + """
        select "taskId","versionNo","planStart","planEnd","resourceCode","orderLine","salesOrder","orderNo","processName",released
        from (select cast(:report as jsonb) as report) input
        cross join lateral (""" + REPORT_TASK_MATCHES + """) matches
        where matches.match_rank=1 and matches."taskId" is not null
        order by matches.is_formal desc, matches."planStart" desc, matches."taskId"
    """), {**scope, 'report': _dump(row['j_report'])}).mappings()
    candidates = []
    for match in rows:
        if task_id is not None and match['taskId'] != task_id:
            continue
        if match['released']:
            if task_id is not None:
                raise _error(409, 'REPORT_PLAN_CHANGED', '订单列表已更新，本次未提交')
            continue
        candidates.append({k: v for k, v in match.items() if k != 'released'})
    return candidates


def report_candidates(db, source_key, user_id):
    row = _get_report(db, source_key)
    return {'items': matching_tasks(db, row,user_id) if _item(row)['status'] == 'pending' else []}


def confirm_report(db, source_key, task_id, event_time, user):
    row = _get_report(db, source_key, lock=True)
    if row['c_event_id']:
        from app.services.schedule_visibility import visible_tasks
        cte,params,_=visible_tasks(db,user['sub'])
        if not db.execute(text(cte+' select 1 from visible_tasks where c_task_id=:id'),{**params,'id':row['c_task_id']}).scalar():
            raise _error(404,'MES_REPORT_NOT_FOUND','找不到该报工明细')
        if row['c_task_id'] != task_id or (event_time is not None and row['d_event_time'] != event_time):
            raise _error(409, 'MES_REPORT_ALREADY_IMPORTED', '该明细已入账，不能改绑或重复入账')
        return {'eventId': row['c_event_id'], 'taskId': task_id, 'duplicate': True}
    if _item(row)['status'] != 'pending':
        raise _error(409, 'MES_REPORT_NOT_CONFIRMABLE', '该明细有冲突或已不在 MES 查询结果中')
    booked_now = event_time is None
    if booked_now:
        event_time = datetime.now(timezone.utc)
    if event_time.tzinfo is None or event_time.utcoffset() is None or event_time > datetime.now(timezone.utc):
        raise _error(422, 'MES_REPORT_TIME_INVALID', '请填写带时区且不晚于当前的实际报工时间')
    if not matching_tasks(db, row,user['sub'],task_id):
        raise _error(409, 'MES_REPORT_TASK_MISMATCH', '找不到与该报工明细对应的正式排产任务，请刷新后核对')
    report = row['j_report']
    if report['qty'] is None:
        raise _error(422, 'MES_REPORT_QUANTITY_MISSING', 'MES 未提供报工数量，不能入账')
    event_key = f'mes-openapi:{source_key}'
    payload = {'eventId': event_key, 'idempotencyKey': event_key, 'eventType': 'report',
               'taskId': task_id, 'eventTime': event_time.astimezone(timezone.utc).isoformat(),
               'reportQuantity': report['qty'], 'goodQuantity': report['qualifiedQty'],
               'scrapQuantity': report['unqualifiedQty'], 'source': 'mes-report-openapi',
               'sourceReportCode': report['reportCode'], 'sourceVoucherDate': report['voucherDate'],
               'timeBasis': 'booking' if booked_now else 'reported'}
    result = receive_mes_event(payload, db, user, plan_report=True)
    db.execute(text('''update t_int_mes_report_inbox set
        c_event_id=:event,c_task_id=:task,d_event_time=:time,c_confirmed_by=:operator
        where c_source_key=:key'''), {'key': source_key, 'event': result['eventId'], 'task': task_id,
                                     'time': event_time, 'operator': user['sub']})
    return result
