"""ERP/MES 主数据、现场事件和 APS 对外回写接口。"""
from datetime import datetime, timezone, date
import json
import hashlib
import os
import httpx
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, Field, model_validator
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.api.pagination import PublicPage
from app.db.session import get_db
from app.services.order_window import erp_order_time, erp_order_window
from app.services.adoption_baseline import lock_plan_writer
from app.security import get_current_user, require_permission
from app.services.tooling_audit import record_matrix_changes, record_route_changes, route_tool_assignments, stored_tool_steps
from app.services.ids import new_id
from app.services.material_status import calculate_material_status
from app.services.duration import CANONICAL_DURATION_UNIT, duration_to_minutes
from app.services.error_codes import INTEGRATION_BATCH_PAYLOAD_CONFLICT
from app.config.settings import get_settings
from app.services.order_quantity import below_minimum_order_quantity
from app.services.sync_transaction import DeferredCommitSession
from app.services.schedule_visibility import visible_report_orders, visible_tasks
from app.services.workshop_binding import workshop_options

router = APIRouter(prefix='/integration', tags=['integration-sync'])

def _iso_time(value):
    if value is None: return None
    if isinstance(value, datetime): return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try: parsed=datetime.fromisoformat(str(value).replace('Z','+00:00'))
    except ValueError: raise HTTPException(422, detail={'code':'INVALID_TIME','message':'时间字段必须为 ISO-8601'})
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)

def _iso_date(value):
    if value is None or value=='': return None
    try: return date.fromisoformat(str(value))
    except (TypeError,ValueError) as exc: raise HTTPException(422, detail={'code':'INVALID_DATE','message':'日期字段必须为 YYYY-MM-DD'}) from exc

def _validate_calendar_item(item: dict) -> tuple[str, list[dict], bool]:
    workshop=str(item.get('workshopCode') or '').strip()
    if not workshop:
        raise HTTPException(422, detail={'code':'CALENDAR_WORKSHOP_REQUIRED','message':'日历必须填写车间编码'})
    raw_date=item.get('calendarDate')
    try:
        calendar_date=date.fromisoformat(str(raw_date))
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, detail={'code':'CALENDAR_DATE_INVALID','message':'calendarDate 必须为 YYYY-MM-DD'}) from exc
    periods=item.get('workPeriods') or []
    if item.get('workingDay', True) and not periods:
        raise HTTPException(422, detail={'code':'CALENDAR_PERIOD_REQUIRED','message':f'{workshop} {calendar_date} 工作日必须至少配置一个班次'})
    normalized=[]
    for period in periods:
        try:
            start=datetime.strptime(str(period.get('start')), '%H:%M').time()
            end=datetime.strptime(str(period.get('end')), '%H:%M').time()
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, detail={'code':'CALENDAR_PERIOD_INVALID','message':'班次时间必须为 HH:MM'}) from exc
        if start == end:
            raise HTTPException(422, detail={'code':'CALENDAR_PERIOD_INVALID','message':'班次开始和结束时间不能相同'})
        start_min=start.hour*60+start.minute; end_min=end.hour*60+end.minute
        if end_min <= start_min: end_min += 1440
        normalized.append({'start':str(period.get('start')),'end':str(period.get('end')),'start_min':start_min,'end_min':end_min})
    pieces=[]
    for period in normalized:
        if period['end_min'] > 1440:
            pieces.extend([(period['start_min'],1440),(0,period['end_min']-1440)])
        else:
            pieces.append((period['start_min'],period['end_min']))
    for left,right in zip(sorted(pieces), sorted(pieces)[1:]):
        if right[0] < left[1]:
            raise HTTPException(422, detail={'code':'CALENDAR_PERIOD_OVERLAP','message':f'{workshop} {calendar_date} 班次存在重叠'})
    return workshop, [{k:v for k,v in p.items() if k in ('start','end')} for p in normalized], bool(item.get('workingDay',True))


def _normalize_device_overtime(db: Session, raw_value) -> list[dict]:
    """Validate the device-specific overtime rows stored on a shift template.

    The UI sends one row per workshop and allows one or more resource codes in
    that row.  Store normalized resource codes so the scheduling service can
    apply the rule without depending on display names.
    """
    if raw_value in (None, ''):
        return []
    if isinstance(raw_value, str):
        try:
            raw_value = json.loads(raw_value)
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, detail={'code': 'SHIFT_DEVICE_OVERTIME_INVALID', 'message': '设备加班配置必须是数组'}) from exc
    if not isinstance(raw_value, list):
        raise HTTPException(422, detail={'code': 'SHIFT_DEVICE_OVERTIME_INVALID', 'message': '设备加班配置必须是数组'})
    normalized = []
    seen = set()
    for index, row in enumerate(raw_value):
        if not isinstance(row, dict):
            raise HTTPException(422, detail={'code': 'SHIFT_DEVICE_OVERTIME_INVALID', 'message': f'第 {index + 1} 行设备加班配置无效'})
        workshop = str(row.get('workshop') or row.get('workshopCode') or '').strip()
        resource_ids = row.get('resourceIds') or row.get('resources') or row.get('deviceIds') or []
        if isinstance(resource_ids, str):
            resource_ids = [resource_ids]
        resource_ids = sorted({str(value).strip() for value in resource_ids if str(value).strip()})
        start = str(row.get('start') or '').strip()
        end = str(row.get('end') or '').strip()
        if not workshop or not resource_ids or not start or not end:
            raise HTTPException(422, detail={'code': 'SHIFT_DEVICE_OVERTIME_REQUIRED', 'message': f'第 {index + 1} 行需填写车间、设备和起止时间'})
        try:
            start_time = datetime.strptime(start, '%H:%M').time()
            end_time = datetime.strptime(end, '%H:%M').time()
        except ValueError as exc:
            raise HTTPException(422, detail={'code': 'SHIFT_DEVICE_OVERTIME_TIME_INVALID', 'message': '设备加班时间必须为 HH:MM'}) from exc
        if start_time == end_time:
            raise HTTPException(422, detail={'code': 'SHIFT_DEVICE_OVERTIME_TIME_INVALID', 'message': '设备加班开始和结束时间不能相同'})
        devices = db.execute(text('''select c_resource_id,c_resource_code,c_workshop_code
            from t_res_base_resource where b_enabled=true
              and (c_resource_code = any(:codes) or c_resource_id = any(:codes))'''), {'codes': resource_ids}).mappings().all()
        device_map = {str(item.get('c_resource_code')): item for item in devices if item.get('c_resource_code')}
        device_map.update({str(item.get('c_resource_id')): item for item in devices if item.get('c_resource_id')})
        missing = [code for code in resource_ids if code not in device_map]
        if missing:
            raise HTTPException(422, detail={'code': 'SHIFT_DEVICE_NOT_FOUND', 'message': f'设备不存在或已停用：{", ".join(missing)}'})
        wrong_workshop = [code for code in resource_ids if str(device_map[code].get('c_workshop_code') or '') != workshop]
        if wrong_workshop:
            raise HTTPException(422, detail={'code': 'SHIFT_DEVICE_WORKSHOP_MISMATCH', 'message': f'设备不属于所选车间：{", ".join(wrong_workshop)}'})
        key = (workshop, tuple(resource_ids), start, end)
        if key in seen:
            continue
        seen.add(key)
        canonical_ids = sorted({str(device_map[code].get('c_resource_code') or code) for code in resource_ids})
        normalized.append({'workshop': workshop, 'resourceIds': canonical_ids, 'start': start, 'end': end})
    return normalized



def _payload_hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str, separators=(',', ':')).encode()).hexdigest()


def _erp_sync_timeout_seconds() -> int:
    """Cover the Node-RED source and merge requests, plus polling/dispatch time."""
    def configured(name, default):
        try:
            return int(os.getenv(name, str(default)))
        except (TypeError, ValueError):
            return default

    source_ms = max(750_000, configured('K3_FULL_SYNC_TIMEOUT_MS', 750_000),
                    (configured('K3_FULL_SYNC_DEADLINE_SECONDS', 720) + 30) * 1000)
    merge_ms = max(450_000, configured('K3_APS_WRITE_TIMEOUT_MS', 450_000))
    return max(configured('ERP_SYNC_TIMEOUT_SECONDS', 1260), (source_ms + merge_ms + 999) // 1000 + 60)


def _can_expire_erp_sync(db) -> bool:
    # The full merge holds this lock until it commits. A status poll or an
    # overlapping trigger must not mark a still-writing batch as timed out.
    return bool(db.execute(text("select pg_try_advisory_xact_lock(hashtext('aps:erp-full-sync'))")).scalar())


def _finish_erp_sync_log(
    db: Session,
    batch_id: str,
    *,
    status: str,
    http_status: int,
    response: dict | None = None,
    request_summary: dict | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
) -> int:
    """Finish the running trigger record without creating a second log row."""
    result = db.execute(text('''
        update t_int_log_interface_log
           set c_request_status=:status,
               n_http_status=:http_status,
               j_request_summary=coalesce(cast(:request_summary as jsonb),j_request_summary),
               j_response_summary=cast(:response as jsonb),
               c_error_code=:error_code,
               c_error_message=:error_message,
               d_response_time=clock_timestamp()
         where c_interface_no='IF-ERP-FULL'
           and c_business_batch_id=:batch_id
           and c_request_status='running'
    '''), {
        'status': status,
        'http_status': http_status,
        'request_summary': json.dumps(request_summary, ensure_ascii=False, default=str) if request_summary is not None else None,
        'response': json.dumps(response or {}, ensure_ascii=False, default=str),
        'error_code': error_code,
        'error_message': error_message,
        'batch_id': batch_id,
    })
    return int(result.rowcount or 0)


def _status_text(value) -> str:
    """Normalize K3/Node-RED status values for the production-pool gate."""
    if isinstance(value, bool):
        return 'true' if value else 'false'
    return str(value or '').strip().lower().replace(' ', '').replace('_', '').replace('-', '')


def _erp_order_business_status(item: dict) -> str | None:
    labels = {'1':'计划','2':'计划确认','3':'下达','4':'开工','5':'已完工','6':'结案','7':'结算',
              '完工':'已完工','已结案':'结案','已结算':'结算'}
    for field in ('FStatus', 'businessStatus', 'businessStatusName', '生产订单状态', '业务状态'):
        value = _status_text(item.get(field))
        if value in labels or value in labels.values():
            return labels.get(value, value)
    return None


def _order_sync_gate(item: dict, *, window=None) -> tuple[bool, str | None]:
    """Check the active ERP order window, business state and line quantity.

    PRD_MO FStatus: 1计划、2计划确认、3下达、4开工、5完工、6结案、7结算。
    Never interpret FDocumentStatus (A/B/C/...) as a business status.
    """
    if item.get('syncEligible') is False or item.get('sync_eligible') is False:
        return False, 'Node-RED 标记为不可同步'
    bill_type_code = str(item.get('billTypeCode') or '').strip()
    bill_type_name = str(item.get('billTypeName') or '').strip()
    if (bill_type_code and bill_type_code not in {'SCDD03_SYS','SCDD031_SYS'}) or (not bill_type_code and bill_type_name and bill_type_name not in {'直接入库-半成品普通生产','直接入库-包装普通生产'}):
        return False, '单据类型不属于直接入库-半成品/包装普通生产'
    status = _erp_order_business_status(item)
    if status in ('已完工', '结案', '结算'):
        return False, status
    if below_minimum_order_quantity(item.get('orderQuantity')):
        return False, '订单数量小于500'
    try:
        order_time = erp_order_time(item.get('orderTime'))
    except ValueError as exc:
        raise HTTPException(422, detail={'code': 'ERP_ORDER_DATE_INVALID', 'message': 'orderTime 必须是有效的金蝶生产订单单据日期'}) from exc
    if order_time:
        start, end = window or erp_order_window(datetime.now(timezone.utc))
        if not start <= order_time.date() < end:
            return False, '单据日期不在最近180天'
    return True, None


def _previous(db: Session, no: str, batch: str, payload: dict | None = None):
    row=db.execute(text("select j_request_summary,j_response_summary from t_int_log_interface_log where c_interface_no=:no and c_idempotency_key=:key limit 1"), {'no':no,'key':f'{no}:{batch}'}).mappings().first()
    if row:
        request_summary=row['j_request_summary'] if isinstance(row['j_request_summary'],dict) else json.loads(row['j_request_summary'] or '{}')
        if payload is not None and request_summary.get('payloadHash') and request_summary['payloadHash'] != _payload_hash(payload):
            raise HTTPException(409, detail={'code':INTEGRATION_BATCH_PAYLOAD_CONFLICT,'message':'同一 batchId 的同步内容发生变化'})
        response=row['j_response_summary']
        return response if isinstance(response,dict) else json.loads(response or '{}')
    return None

def _log(db: Session, no: str, direction: str, batch: str, request: dict, response: dict) -> None:
    db.execute(text("""insert into t_int_log_interface_log
        (c_log_id,c_interface_no,c_direction,c_idempotency_key,c_business_batch_id,c_request_status,n_http_status,n_retry_count,j_request_summary,j_response_summary)
        values (:log,:no,:direction,:key,:batch,'success',200,0,cast(:req as jsonb),cast(:resp as jsonb))"""), {
        'log': new_id('ilog'), 'no': no, 'direction': direction, 'key': f'{no}:{batch}', 'batch': batch,
        'req': json.dumps(request, ensure_ascii=False, default=str), 'resp': json.dumps(response, ensure_ascii=False, default=str),
    })


@router.post('/erp/full-reset', deprecated=True)
def full_reset(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    """Old destructive flows fail before writing; upgrade to the atomic full-load API."""
    raise HTTPException(409, detail={'code': 'FULL_RESET_DISABLED',
        'message': '已停用清空式同步，请更新 Node-RED，调用 /integration/erp/full-sync 整批合并接口'})


@router.post('/erp/full-sync', dependencies=[Depends(lock_plan_writer)])
def full_sync(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    """Atomically merge a complete ERP snapshot, retaining APS execution history.

    All entity imports and pool reconciliation commit together. Any invalid
    entity rolls back the request. A repeated batch is idempotent; changing
    its payload returns 409. ordersComplete must only describe a full source read.
    """
    from app.api.integration import merge_erp_orders
    entities=payload.get('entities')
    batch=str(payload.get('batchId') or '').strip()
    if not batch or not isinstance(entities,dict) or not isinstance(entities.get('orders'),list):
        raise HTTPException(422, detail={'code':'FULL_SYNC_SNAPSHOT_REQUIRED','message':'必须提供 batchId 和完整 entities.orders 数组'})
    source=_iso_time(payload.get('sourceUpdatedAt'))
    if not source or payload.get('ordersComplete') is not True:
        raise HTTPException(422, detail={'code':'FULL_SYNC_COMPLETENESS_REQUIRED','message':'必须提供 sourceUpdatedAt 和 ordersComplete=true，增量数据不能作为全量快照'})
    allowed={'customers','products','routes','resources','calendar','shiftTemplates','orders','materialInventory','materialReadiness','toolChangeover'}
    if any(key not in allowed or not isinstance(value,list) for key,value in entities.items()):
        raise HTTPException(422, detail={'code':'FULL_SYNC_ENTITIES_INVALID','message':'全量快照只能包含协议定义的 ERP 实体数组'})
    if any(not isinstance(item,dict) for values in entities.values() for item in values):
        raise HTTPException(422, detail={'code':'FULL_SYNC_ITEM_INVALID','message':'每条同步记录必须是对象'})
    order_ids=[str(item.get('orderId') or item.get('order_id') or '').strip() for item in entities['orders']]
    if any(not key for key in order_ids) or len(set(order_ids)) != len(order_ids):
        raise HTTPException(422, detail={'code':'FULL_SYNC_ORDER_IDS_INVALID','message':'全量订单行必须提供唯一 orderId'})
    try:
        db.execute(text("select pg_advisory_xact_lock(hashtext('aps:erp-full-sync'))"))
        previous_row = db.execute(text('''
            select c_request_status,j_response_summary
              from t_int_log_interface_log
             where c_interface_no='IF-ERP-FULL'
               and c_idempotency_key=:key
             limit 1
        '''), {'key': f'IF-ERP-FULL:{batch}'}).mappings().first()
        if previous_row and previous_row['c_request_status'] == 'success':
            _previous(db, 'IF-ERP-FULL', batch, payload)
            previous = previous_row['j_response_summary']
            if isinstance(previous, str):
                previous = json.loads(previous or '{}')
            return {**(previous or {}), 'duplicate': True}
        latest=db.execute(text("""select j_request_summary->>'sourceUpdatedAt'
            from t_int_log_interface_log where c_interface_no='IF-ERP-FULL' and c_request_status='success'
            order by d_request_time desc,n_record_seq desc limit 1""")).scalar()
        if latest and source <= _iso_time(latest):
            raise HTTPException(409, detail={'code':'FULL_SYNC_SNAPSHOT_STALE','message':'该全量快照早于或等于已提交快照，请重新读取金蝶数据'})
        db.execute(text("select pg_advisory_xact_lock(hashtext('aps:erp-order-lines'))"))
        db.execute(text('lock table t_ord_base_production_order in share row exclusive mode'))
        # Existing manual material decisions remain part of the current workflow.
        db.execute(text('''create temp table erp_prior_materials on commit drop as
            select c_order_id,c_material_ready_status,d_expected_arrival_time from t_ord_base_production_order'''))
        session=DeferredCommitSession(db)
        handlers=[('customers',sync_customers),('products',sync_products),('routes',sync_routes),
                  ('resources',sync_resources),('calendar',sync_calendar),('shiftTemplates',save_calendar_templates),
                  ('orders',merge_erp_orders),('materialInventory',sync_material_inventory),
                  ('materialReadiness',sync_material_readiness),('toolChangeover',sync_tool_changeover)]
        results={}
        for entity,handler in handlers:
            items=entities.get(entity) or []
            if not items: continue
            request={'batchId':f'{batch}-{entity}','items':items}
            if entity=='shiftTemplates': request={'shiftTemplates':items}
            if entity=='orders':
                request['sourceUpdatedAt'] = source.isoformat()
                results[entity] = handler(request, session, snapshot_locked=True)
            else:
                results[entity] = handler(request, db=session, user=user)
        db.execute(text('''update t_ord_base_production_order o set
            c_material_ready_status=m.c_material_ready_status,d_expected_arrival_time=m.d_expected_arrival_time
            from pg_temp.erp_prior_materials m where o.c_order_id=m.c_order_id and o.j_purchase_materials is null
            and (o.c_material_ready_status,o.d_expected_arrival_time) is distinct from
                (m.c_material_ready_status,m.d_expected_arrival_time)'''))
        window = erp_order_window(source)
        eligible = []
        membership_only = []
        for key, item in zip(order_ids, entities['orders']):
            if not item.get('statusOnly') and _order_sync_gate(item, window=window)[0]:
                (membership_only if item.get('membershipOnly') is True else eligible).append(key)
        if membership_only:
            eligible.extend(db.execute(text('select c_order_id from t_ord_base_production_order where c_order_id=any(:ids)'),
                                       {'ids':membership_only}).scalars())
        # Absence changes membership only; keep all execution records and states.
        membership=db.execute(text('''update t_ord_base_production_order
            set b_source_excluded=true,c_source_exclusion_reason='本次全量未出现',d_update_time=now()
            where d_source_update_time is not null and d_source_update_time<=:source
              and not b_source_excluded and not (c_order_id=any(:ids))'''),{'ids':eligible,'source':source})
        result={'batchId':batch,'status':'success','mode':'atomic-merge','entities':results,
                'eligibleOrders':len(eligible),'poolMembershipChanged':membership.rowcount,
                'syncScope':'orders' if payload.get('syncScope')=='orders' else 'full',
                'executionHistoryPreserved':True}
        finished = _finish_erp_sync_log(
            db, batch, status='success', http_status=200,
            request_summary={'payloadHash': _payload_hash(payload), 'sourceUpdatedAt': source.isoformat()},
            response=result,
        )
        if not finished:
            _log(db,'IF-ERP-FULL','IN',batch,{'payloadHash':_payload_hash(payload),'sourceUpdatedAt':source.isoformat()},result)
        db.commit()
        return result
    except Exception as exc:
        db.rollback()
        try:
            _finish_erp_sync_log(
                db, batch, status='failed', http_status=500,
                error_code='ERP_FULL_SYNC_FAILED',
                error_message=str(exc)[:500],
            )
            db.commit()
        except Exception:
            db.rollback()
        raise


@router.post('/erp/k3/full-sync')
def trigger_k3_full_sync(db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE')),
                         scope: Literal['full', 'orders'] = 'full'):
    """Trigger the real K3 full load through the local Node-RED flow.

    The browser never writes ERP entities directly.  It only asks Node-RED to
    run the configured source adapter and waits for the normal backend refresh.
    """
    settings = get_settings()
    trigger_url = os.getenv('NODERED_K3_TRIGGER_URL', settings.nodered_k3_trigger_url).strip()
    trigger_token = os.getenv('NODERED_TRIGGER_TOKEN', settings.nodered_trigger_token).strip()
    if not trigger_token:
        raise HTTPException(503, detail={'code': 'NODERED_TRIGGER_AUTH_NOT_CONFIGURED', 'message': 'Node-RED 触发令牌未配置'})
    timeout_seconds = _erp_sync_timeout_seconds()
    # Serialize trigger creation so two browser clicks cannot both pass the
    # running check and start two expensive K3 snapshots.
    if not db.execute(text("select pg_try_advisory_xact_lock(hashtext('aps:erp-k3-trigger'))")).scalar():
        raise HTTPException(409, detail={'code': 'ERP_SYNC_RUNNING', 'message': 'ERP 全量同步正在启动，请稍后再试'})
    running = db.execute(text('''
        select c_business_batch_id,d_request_time,j_request_summary->>'scope' as scope
          from t_int_log_interface_log
         where c_interface_no='IF-ERP-FULL' and c_request_status='running'
         order by d_request_time desc, n_record_seq desc
         limit 1
    ''')).mappings().first()
    if running:
        started = running['d_request_time']
        if started and started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        elapsed = (datetime.now(timezone.utc) - started).total_seconds() if started else 0
        if elapsed < timeout_seconds or not _can_expire_erp_sync(db):
            db.rollback()
            if scope == 'full' and running['scope'] == 'orders':
                raise HTTPException(409, detail={'code':'ERP_SYNC_RUNNING','message':'订单同步进行中，请在完成后同步全部基础资料'})
            return {
                'accepted': True,
                'joined': True,
                'batchId': running['c_business_batch_id'],
                'timeoutSeconds': timeout_seconds,
            }
        _finish_erp_sync_log(
            db, str(running['c_business_batch_id']), status='timeout', http_status=504,
            error_code='ERP_SYNC_TIMEOUT', error_message=f'全量同步超过 {timeout_seconds} 秒',
        )
    batch_id = new_id('erpfull')
    db.execute(text('''
        insert into t_int_log_interface_log
            (c_log_id,c_interface_no,c_direction,c_idempotency_key,c_business_batch_id,
             c_request_status,n_http_status,n_retry_count,j_request_summary)
        values (:log,'IF-ERP-FULL','OUT',:key,:batch,'running',0,0,cast(:summary as jsonb))
    '''), {
        'log': new_id('ilog'),
        'key': f'IF-ERP-FULL:{batch_id}',
        'batch': batch_id,
        'summary': json.dumps({'batchId': batch_id, 'trigger': 'k3-full-sync', 'scope': scope, 'timeoutSeconds': timeout_seconds}, ensure_ascii=False),
    })
    db.commit()
    try:
        response = httpx.post(
            trigger_url,
            headers={'Authorization': f'Bearer {trigger_token}'},
            json={'batchId': batch_id, 'scope': scope},
            timeout=float(os.getenv('NODERED_TRIGGER_TIMEOUT_SECONDS', settings.nodered_trigger_timeout_seconds)),
        )
    except httpx.HTTPError as exc:
        _finish_erp_sync_log(db, batch_id, status='failed', http_status=502,
                             error_code='NODERED_UNAVAILABLE', error_message='Node-RED 全量同步触发失败')
        db.commit()
        raise HTTPException(502, detail={'code': 'NODERED_UNAVAILABLE', 'message': 'Node-RED 全量同步触发失败'}) from exc
    if response.status_code < 200 or response.status_code >= 300:
        _finish_erp_sync_log(db, batch_id, status='failed', http_status=502,
                             error_code='NODERED_TRIGGER_REJECTED', error_message=f'Node-RED 返回 HTTP {response.status_code}')
        db.commit()
        raise HTTPException(502, detail={'code': 'NODERED_TRIGGER_REJECTED', 'message': f'Node-RED 返回 HTTP {response.status_code}'})
    try:
        accepted = response.json()
    except ValueError:
        accepted = {'accepted': True}
    return {'accepted': True, 'transport': 'node-red', 'batchId': batch_id,
            'timeoutSeconds': timeout_seconds, 'trigger': accepted}


@router.post('/erp/k3/full-sync/{batch_id}/failure')
def report_k3_full_sync_failure(batch_id: str, payload: dict | None = None, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    """Record a source or merge failure while preserving an active merge."""
    payload = payload or {}
    merge = payload.get('phase') == 'merge'
    if merge and not _can_expire_erp_sync(db):
        db.rollback()
        return {'batchId': batch_id, 'status': 'running', 'updated': False}
    message = str(payload.get('message') or ('APS 全量写入失败' if merge else '金蝶全量读取失败'))[:500]
    updated = _finish_erp_sync_log(
        db, batch_id, status='failed', http_status=502,
        error_code='ERP_FULL_SYNC_FAILED' if merge else 'ERP_SOURCE_SYNC_FAILED', error_message=message,
    )
    db.commit()
    return {'batchId': batch_id, 'status': 'failed', 'updated': bool(updated), 'errorMessage': message}


@router.get('/erp/sync-status')
def erp_sync_status(db: Session = Depends(get_db), user=Depends(require_permission('INTERFACE_LOG_VIEW', action='read')),
                    batch_id: str | None = None):
    """Return the latest completed K3 full-sync outcome.

    The K3 trigger is intentionally asynchronous: Node-RED acknowledges the
    request before it has finished reading K3 and committing the APS snapshot.
    The pool UI uses this endpoint to wait for the new snapshot instead of
    guessing that a fixed delay was long enough.
    """
    status_sql = text('''
        select c_business_batch_id,c_request_status,n_http_status,c_error_code,
               c_error_message,d_request_time,d_response_time,
               j_request_summary,j_response_summary
        from t_int_log_interface_log
        where c_interface_no='IF-ERP-FULL'
          and (cast(:batch as text) is null or c_business_batch_id=:batch)
        order by d_request_time desc,n_record_seq desc
        limit 1
    ''')
    params = {'batch': batch_id}
    row = db.execute(status_sql, params).mappings().first()
    if not row:
        return {'status': 'never', 'requestTime': None, 'responseTime': None,
                'batchId': None, 'sourceUpdatedAt': None}
    timeout_seconds = _erp_sync_timeout_seconds()
    if row['c_request_status'] == 'running':
        started = row['d_request_time']
        if started and started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        elapsed = (datetime.now(timezone.utc) - started).total_seconds() if started else 0
        if elapsed >= timeout_seconds:
            if _can_expire_erp_sync(db):
                _finish_erp_sync_log(
                    db, str(row['c_business_batch_id']), status='timeout', http_status=504,
                    error_code='ERP_SYNC_TIMEOUT',
                    error_message=f'ERP 全量同步超过 {timeout_seconds} 秒',
                )
            # Release any transaction lock even when the batch completed in
            # another connection between the first read and this check.
            db.commit()
            row = db.execute(status_sql, params).mappings().first()
    request = row['j_request_summary'] if isinstance(row['j_request_summary'], dict) else {}
    response = row['j_response_summary'] if isinstance(row['j_response_summary'], dict) else {}
    elapsed_seconds = None
    if row['d_request_time']:
        started = row['d_request_time']
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        finished = row['d_response_time']
        if finished and finished.tzinfo is None:
            finished = finished.replace(tzinfo=timezone.utc)
        if finished or row['c_request_status'] == 'running':
            elapsed_seconds = max(0, int(((finished or datetime.now(timezone.utc)) - started).total_seconds()))
    return {
        'status': row['c_request_status'],
        'httpStatus': row['n_http_status'],
        'errorCode': row['c_error_code'],
        'errorMessage': row['c_error_message'],
        'requestTime': row['d_request_time'],
        'responseTime': row['d_response_time'],
        'batchId': row['c_business_batch_id'],
        'sourceUpdatedAt': request.get('sourceUpdatedAt'),
        'eligibleOrders': response.get('eligibleOrders'),
        'syncScope': response.get('syncScope') or request.get('scope'),
        'poolMembershipChanged': response.get('poolMembershipChanged'),
        'elapsedSeconds': elapsed_seconds,
        'timeoutSeconds': timeout_seconds,
    }


@router.post('/mes/actual-sync')
def trigger_mes_actual_sync(db: Session=Depends(get_db), user=Depends(require_permission('MES_PUSH'))):
    """Pull signed MES reports into the inbox, or trigger the legacy adapter."""
    settings = get_settings()
    if settings.mes_report_openapi_url.strip():
        from app.services.mes_openapi_reports import fetch_reports, stage_reports

        locked = db.execute(text("select pg_try_advisory_xact_lock(hashtext('aps:mes-report-pull'))")).scalar()
        if not locked:
            raise HTTPException(409, detail={'code': 'MES_REPORT_SYNC_RUNNING', 'message': '正在同步 MES 报工，请稍后再试'})
        reports = fetch_reports(settings)
        lock_plan_writer(db)
        stats = stage_reports(db, reports)
        db.commit()
        return {'accepted': True, 'transport': 'mes-openapi', **stats}

    trigger_url = os.getenv('NODERED_MES_ACTUAL_TRIGGER_URL', settings.nodered_mes_actual_trigger_url).strip()
    if not trigger_url:
        raise HTTPException(503, detail={'code': 'MES_ACTUAL_NOT_CONFIGURED', 'message': '客户 MES 报工接口尚未接入，暂不能同步报工'})
    trigger_token = os.getenv('NODERED_TRIGGER_TOKEN', settings.nodered_trigger_token).strip()
    if not trigger_token:
        raise HTTPException(503, detail={'code': 'NODERED_TRIGGER_AUTH_NOT_CONFIGURED', 'message': 'Node-RED 报工同步令牌未配置'})
    try:
        response = httpx.post(
            trigger_url,
            headers={'Authorization': f'Bearer {trigger_token}'},
            timeout=float(os.getenv('NODERED_TRIGGER_TIMEOUT_SECONDS', settings.nodered_trigger_timeout_seconds)),
        )
    except httpx.HTTPError as exc:
        raise HTTPException(502, detail={'code': 'NODERED_UNAVAILABLE', 'message': 'Node-RED 报工同步触发失败'}) from exc
    if response.status_code < 200 or response.status_code >= 300:
        raise HTTPException(502, detail={'code': 'NODERED_TRIGGER_REJECTED', 'message': f'Node-RED 返回 HTTP {response.status_code}'})
    try:
        accepted = response.json()
    except ValueError:
        accepted = {'accepted': True}
    return {'accepted': True, 'transport': 'node-red', 'trigger': accepted}


class MesReportConfirmation(BaseModel):
    taskId: str | None = Field(default=None, min_length=1, max_length=64)
    orderId: str | None = Field(default=None, min_length=1, max_length=64)
    eventTime: AwareDatetime | None = None

    @model_validator(mode='after')
    def validate_target(self):
        if (self.taskId is None) == (self.orderId is None):
            raise ValueError('请选择对应的排产任务或生产工单')
        return self


@router.get('/mes/reports')
def mes_reports(page: int=Query(1, ge=1, le=10000), page_size: int=Query(25, ge=1, le=100),
                inbox_only: bool = False,
                db: Session=Depends(get_db), user=Depends(require_permission('MES_PUSH'))):
    from app.services.mes_openapi_reports import list_reports
    return list_reports(db, page, page_size, user['sub'], inbox_only=inbox_only)


class MesScheduleIntakeRequest(BaseModel):
    order_ids: list[str] = Field(min_length=1)


@router.get('/mes/reports/schedule-intake')
def mes_schedule_intake_preview(db: Session=Depends(get_db), user=Depends(require_permission('MES_PUSH'))):
    from app.scheduling.mes_intake import intake_candidates
    return {'items':intake_candidates(db, user['sub'])}


@router.post('/mes/reports/schedule-intake', dependencies=[Depends(lock_plan_writer), Depends(require_permission('ORDER_LOCK')),
                                                        Depends(require_permission('SCHEDULE_RUN'))])
def mes_schedule_intake(payload: MesScheduleIntakeRequest, db: Session=Depends(get_db),
                        user=Depends(require_permission('MES_PUSH'))):
    from app.scheduling.mes_intake import confirm_mes_intake
    result = confirm_mes_intake(db, user['sub'], payload.order_ids)
    db.commit()
    return result


@router.get('/mes/report-logs')
def mes_report_logs(paging: PublicPage = Depends(), db: Session = Depends(get_db),
                    user=Depends(require_permission('MES_PUSH', action='read'))):
    cte, scope, _ = visible_tasks(db, user['sub'])
    order_cte, order_scope = visible_report_orders(db, user['sub'])
    predicate, search = paging.sql_filter('o.c_order_no', 'o.c_order_line_no', 'o.c_product_id',
        'p.c_process_code', 'p.c_process_name', 'e.c_event_id', "e.j_event_data->>'sourceReportCode'", 'o.c_erp_source_header')
    rows = db.execute(text(cte + ', ' + order_cte + f''', report_logs as not materialized (
        select e.c_event_id as "eventId", e.d_event_time as "eventTime", e.c_event_type as "eventType",
            e.n_report_quantity as "reportQuantity", e.j_event_data->>'source' as source,
            e.j_event_data->>'timeBasis' as "timeBasis", e.j_event_data->>'sourceReportCode' as "reportCode",
            o.c_order_no as "orderNo", o.c_order_line_no as "orderLine", o.c_product_id as "productId",
            o.c_erp_source_header as "manufactureOrderId",
            p.c_process_name as "processName", p.c_process_code as "processCode",
            v.c_schedule_version_no as "versionNo"
        from t_mes_actual_execution e left join visible_tasks t on t.c_task_id=e.c_task_id
        left join t_ord_base_production_order o on o.c_order_id=coalesce(t.c_order_id,e.c_order_id)
        left join t_ord_route_order_process op on op.c_order_process_id=coalesce(t.c_order_process_id,e.c_order_process_id)
        left join t_mst_route_process p on p.c_process_id=op.c_process_id
        left join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
        where e.c_event_type in ('report','completed','scrap') and {predicate}
          and (v.c_schedule_version_id is not null or (e.c_task_id is null
            and e.j_event_data->>'source'='mes-report-openapi'
            and exists (select 1 from visible_report_orders where c_order_id=e.c_order_id)))
    ), page as (
        select * from report_logs order by "eventTime" desc,"eventId" desc limit :limit offset :offset
    ) select total.*,page.* from (select count(*) as total from report_logs) total
      left join page on true order by page."eventTime" desc,page."eventId" desc
    '''), {**scope, **order_scope, **search, **paging.bounds()}).mappings().all()
    items = [{key: value for key, value in row.items() if key != 'total'} for row in rows if row['eventId']]
    return {**paging.metadata(rows[0]['total']), 'items': items}


@router.get('/mes/reports/{source_key}/tasks')
def mes_report_tasks(source_key: str, db: Session=Depends(get_db), user=Depends(require_permission('MES_PUSH'))):
    from app.services.mes_openapi_reports import report_candidates
    return report_candidates(db, source_key,user['sub'])


@router.post('/mes/reports/{source_key}/confirm', dependencies=[Depends(lock_plan_writer)])
def mes_report_confirm(source_key: str, payload: MesReportConfirmation,
                       db: Session=Depends(get_db), user=Depends(require_permission('MES_PUSH'))):
    from app.services.mes_openapi_reports import confirm_report
    result = confirm_report(db, source_key, payload.taskId, payload.eventTime, user, order_id=payload.orderId)
    db.commit()
    return result


@router.post('/erp/customers/sync', dependencies=[Depends(lock_plan_writer)])
def sync_customers(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    items = payload.get('items') or []; batch = str(payload.get('batchId') or new_id('batch')); prev=_previous(db,'IF-ORD-002',batch,payload)
    if prev: return prev
    created = updated = ignored = 0
    for item in items:
        cid = str(item.get('customerId') or item.get('customerCode') or '')
        if not cid: continue
        values = {'id':cid, 'code':item.get('customerCode') or cid, 'name':item.get('customerName') or cid,
                  'source':_iso_time(item.get('sourceUpdateTime'))}
        inserted = db.execute(text("""insert into t_mst_customer_customer
            (c_customer_id,c_customer_code,c_customer_name,c_customer_grade,d_grade_effective_time,d_source_update_time)
            values (:id,:code,:name,'C',now(),:source) on conflict(c_customer_id) do nothing"""), values)
        if inserted.rowcount:
            created += 1
            continue
        # Older imports could copy an ERP grade before APS tracked its effective date.
        # Preserve locally saved grades, including ones identified by legacy audit entries.
        result = db.execute(text("""update t_mst_customer_customer c set c_customer_code=:code,c_customer_name=:name,
            c_customer_grade=case when c.d_source_update_time is not null and c.d_grade_effective_time is null
                and not exists (select 1 from t_aud_log_operation_log a where a.c_business_type='customer'
                    and a.c_business_id in (c.c_customer_id,c.c_customer_code) and a.c_action_code='CUSTOMER_GRADE_UPDATE'
                    and a.c_result_status='success') then 'C' else coalesce(nullif(trim(c.c_customer_grade),''),'C') end,
            d_grade_effective_time=coalesce(c.d_grade_effective_time,now()),d_source_update_time=:source,d_update_time=now()
            where c_customer_id=:id and (c.d_source_update_time is null or c.d_source_update_time<:source)"""), values)
        if result.rowcount:
            updated += 1
        else:
            ignored += 1
    result={'batchId':batch,'total':len(items),'created':created,'updated':updated,'ignored':ignored}; _log(db,'IF-ORD-002','IN',batch,{'count':len(items),'payloadHash':_payload_hash(payload)},result); db.commit(); return result


@router.post('/erp/products/sync', dependencies=[Depends(lock_plan_writer)])
def sync_products(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    items = payload.get('items') or []; batch = str(payload.get('batchId') or new_id('batch')); prev=_previous(db,'IF-ORD-003',batch,payload)
    if prev: return prev
    created = updated = ignored = 0
    for item in items:
        pid = str(item.get('productId') or item.get('productCode') or '')
        if not pid: continue
        source=_iso_time(item.get('sourceUpdateTime'))
        bom_payload = {'items': []} if str(item.get('bomStatus') or '').lower() in ('deleted','inactive','停用','删除') or item.get('isBomDeleted') else item.get('bom',{})
        values={'id':pid,'code':item.get('productCode',pid),'name':item.get('productName',pid),'version':item.get('productVersion'),'material':item.get('materialCode'),'spec':item.get('specification'),'unit':item.get('unit','件'),'bom':json.dumps(bom_payload,ensure_ascii=False),'source':source,'bom_version':item.get('bomVersion') or item.get('productVersion'),'bom_effective':_iso_time(item.get('bomEffectiveTime')),'bom_batch':item.get('bomSourceBatchId') or item.get('sourceBatchId')}
        if db.execute(text('select c_product_id from t_mst_product_product where c_product_id=:id'),{'id':pid}).scalar():
            current=db.execute(text('select d_source_update_time from t_mst_product_product where c_product_id=:id'),{'id':pid}).scalar()
            if current and (source is None or source <= current): ignored += 1; continue
            db.execute(text("""update t_mst_product_product set c_product_code=:code,c_product_name=:name,c_product_version=:version,c_material_code=:material,c_specification=:spec,c_unit=:unit,
                j_bom_data=case when :bom <> '{}' and (d_bom_source_update_time is null or (cast(:source as timestamptz) is not null and cast(:source as timestamptz) > d_bom_source_update_time)) then cast(:bom as jsonb) else j_bom_data end,
                d_bom_source_update_time=case when :bom <> '{}' and (d_bom_source_update_time is null or (cast(:source as timestamptz) is not null and cast(:source as timestamptz) > d_bom_source_update_time)) then cast(:source as timestamptz) else d_bom_source_update_time end,
                c_bom_version=case when :bom <> '{}' and (d_bom_source_update_time is null or (cast(:source as timestamptz) is not null and cast(:source as timestamptz) > d_bom_source_update_time)) then :bom_version else c_bom_version end,
                d_bom_effective_time=case when :bom <> '{}' and (d_bom_source_update_time is null or (cast(:source as timestamptz) is not null and cast(:source as timestamptz) > d_bom_source_update_time)) then cast(:bom_effective as timestamptz) else d_bom_effective_time end,
                c_bom_source_batch_id=case when :bom <> '{}' and (d_bom_source_update_time is null or (cast(:source as timestamptz) is not null and cast(:source as timestamptz) > d_bom_source_update_time)) then :bom_batch else c_bom_source_batch_id end,
                d_source_update_time=:source,d_update_time=now() where c_product_id=:id"""),values); updated+=1
        else:
            db.execute(text("insert into t_mst_product_product (c_product_id,c_product_code,c_product_name,c_product_version,c_material_code,c_specification,c_unit,j_bom_data,d_source_update_time,d_bom_source_update_time,c_bom_version,d_bom_effective_time,c_bom_source_batch_id) values (:id,:code,:name,:version,:material,:spec,:unit,cast(:bom as jsonb),:source,:source,:bom_version,:bom_effective,:bom_batch)"),values); created+=1
    result={'batchId':batch,'total':len(items),'created':created,'updated':updated,'ignored':ignored}; _log(db,'IF-ORD-003','IN',batch,{'count':len(items),'payloadHash':_payload_hash(payload)},result); db.commit(); return result

@router.post('/erp/tool-changeover/sync', dependencies=[Depends(lock_plan_writer)])
def sync_tool_changeover(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    items=payload.get('items') or []; batch=str(payload.get('batchId') or new_id('batch')); prev=_previous(db,'IF-ORD-015',batch,payload)
    if prev: return prev
    created=updated=ignored=0
    for item in items:
        matrix_id=str(item.get('matrixId') or new_id('matrix'))
        if not (item.get('fromToolInstance') or item.get('toToolInstance')):
            raise HTTPException(422,detail={'code':'TOOL_MATRIX_TOOL_REQUIRED','message':'前后工装实例至少填写一个'})
        if not (item.get('fromProduct') or item.get('toProduct')):
            raise HTTPException(422,detail={'code':'TOOL_MATRIX_PRODUCT_REQUIRED','message':'前后产品至少填写一个'})
        if any(float(item.get(k) or 0) < 0 for k in ('changeoverMinutes','changeMoldMinutes','trialMinutes','cleaningMinutes','lineClearMinutes')):
            raise HTTPException(422,detail={'code':'TOOL_MATRIX_TIME_INVALID','message':'切换时间不能为负数'})
        if not item.get('sourceUpdateTime'):
            raise HTTPException(422,detail={'code':'SOURCE_UPDATE_TIME_REQUIRED','message':'切换矩阵必须提供带时区 sourceUpdateTime'})
        raw_source=str(item.get('sourceUpdateTime'))
        try: parsed_source=datetime.fromisoformat(raw_source.replace('Z','+00:00'))
        except ValueError as exc:
            raise HTTPException(422, detail={'code':'INVALID_TIME','message':'sourceUpdateTime 必须为 ISO-8601'}) from exc
        if parsed_source.tzinfo is None or parsed_source.utcoffset() is None:
            raise HTTPException(422, detail={'code':'SOURCE_UPDATE_TIME_TIMEZONE_REQUIRED','message':'sourceUpdateTime 必须包含时区偏移或 Z'})
        source=_iso_time(parsed_source)
        if item.get('resourceCode') and not db.execute(text('select 1 from t_res_base_resource where c_resource_code=:code'),{'code':item['resourceCode']}).scalar():
            raise HTTPException(422,detail={'code':'RESOURCE_NOT_FOUND','message':f"设备不存在：{item['resourceCode']}"})
        for field, value, code, table, id_col, code_col in (
            ('fromToolInstance', item.get('fromToolInstance'), 'TOOLING_NOT_FOUND', 't_mst_tooling_resource', 'c_tool_id', 'c_tool_code'),
            ('toToolInstance', item.get('toToolInstance'), 'TOOLING_NOT_FOUND', 't_mst_tooling_resource', 'c_tool_id', 'c_tool_code'),
            ('fromProduct', item.get('fromProduct'), 'PRODUCT_NOT_FOUND', 't_mst_product_product', 'c_product_id', 'c_product_code'),
            ('toProduct', item.get('toProduct'), 'PRODUCT_NOT_FOUND', 't_mst_product_product', 'c_product_id', 'c_product_code'),
        ):
            if value and not db.execute(text(f'select 1 from {table} where {id_col}=:value or {code_col}=:value limit 1'), {'value': value}).scalar():
                raise HTTPException(422, detail={'code': code, 'message': f'{field} 对应主数据不存在：{value}'})
        values={'id':matrix_id,'from_tool':item.get('fromToolInstance'),'to_tool':item.get('toToolInstance'),'from_product':item.get('fromProduct'),'to_product':item.get('toProduct'),'resource':item.get('resourceCode'),'changeover':float(item.get('changeoverMinutes') or 0),'mold':float(item.get('changeMoldMinutes') or 0),'trial':float(item.get('trialMinutes') or 0),'cleaning':float(item.get('cleaningMinutes') or 0),'clear':float(item.get('lineClearMinutes') or 0),'source':source}
        business_existing=db.execute(text("""select c_matrix_id,d_source_update_time
            from t_mst_tooling_changeover_matrix
            where coalesce(c_from_tool_instance,'')=coalesce(:from_tool,'')
              and coalesce(c_to_tool_instance,'')=coalesce(:to_tool,'')
              and coalesce(c_from_product,'')=coalesce(:from_product,'')
              and coalesce(c_to_product,'')=coalesce(:to_product,'')
              and coalesce(c_resource_code,'')=coalesce(:resource,'')
            limit 1"""), values).mappings().first()
        # 业务组合是稳定主键；ERP 更换 matrixId 时仍沿用已有记录，避免唯一索引
        # 冲突和半批次写入，并按源更新时间决定更新或忽略。
        if business_existing and business_existing['c_matrix_id'] != matrix_id:
            matrix_id=business_existing['c_matrix_id']; values['id']=matrix_id
        previous=db.execute(text('select * from t_mst_tooling_changeover_matrix where c_matrix_id=:id for update'),
                            {'id':matrix_id}).mappings().first()
        if previous:
            current=previous['d_source_update_time']
            if current and (values['source'] is None or values['source'] <= current): ignored+=1; continue
            db.execute(text("update t_mst_tooling_changeover_matrix set c_from_tool_instance=:from_tool,c_to_tool_instance=:to_tool,c_from_product=:from_product,c_to_product=:to_product,c_resource_code=:resource,n_changeover_minutes=:changeover,n_change_mold_minutes=:mold,n_trial_minutes=:trial,n_cleaning_minutes=:cleaning,n_line_clear_minutes=:clear,d_source_update_time=:source,d_update_time=now() where c_matrix_id=:id"),values); updated+=1
        else:
            db.execute(text("insert into t_mst_tooling_changeover_matrix(c_matrix_id,c_from_tool_instance,c_to_tool_instance,c_from_product,c_to_product,c_resource_code,n_changeover_minutes,n_change_mold_minutes,n_trial_minutes,n_cleaning_minutes,n_line_clear_minutes,d_source_update_time) values(:id,:from_tool,:to_tool,:from_product,:to_product,:resource,:changeover,:mold,:trial,:cleaning,:clear,:source)"),values); created+=1
        record_matrix_changes(db, user, previous, values)
    result={'batchId':batch,'total':len(items),'created':created,'updated':updated,'ignored':ignored}; _log(db,'IF-ORD-015','IN',batch,{'count':len(items),'payloadHash':_payload_hash(payload)},result); db.commit(); return result


@router.post('/erp/routes/sync', dependencies=[Depends(lock_plan_writer)])
def sync_routes(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    items=payload.get('items') or []; batch=str(payload.get('batchId') or new_id('batch')); prev=_previous(db,'IF-ORD-004',batch,payload)
    if prev: return prev
    routes_created=routes_updated=routes_ignored=0
    processes_created=processes_updated=processes_ignored=0
    for item in items:
        rid=str(item.get('routeId') or item.get('routeCode') or '')
        if not rid: continue
        source=_iso_time(item.get('sourceUpdateTime'))
        existing_route=db.execute(text('select d_source_update_time,j_route_data from t_mst_route_process_route where c_route_id=:id for update'), {'id':rid}).mappings().first()
        existing_route_source=existing_route.get('d_source_update_time') if existing_route else None
        existing_route_data=existing_route.get('j_route_data') if existing_route else {}
        if isinstance(existing_route_data, str):
            try:
                existing_route_data=json.loads(existing_route_data)
            except (TypeError, ValueError):
                existing_route_data={}
        manual_route_override=bool(db.execute(text('''select 1 from t_mst_route_process
            where c_route_id=:route and coalesce(b_manual_override,false)=true limit 1'''), {'route': rid}).scalar())
        route_writable=not existing_route or (source is not None and (existing_route_source is None or source > existing_route_source))
        route_payload = existing_route_data or {}
        if route_writable:
            route_payload=dict(item)
            if existing_route_data and existing_route_data.get('structureManaged'):
                route_payload.update({key:existing_route_data[key] for key in
                    ('processes','structure','structureManaged','variants','configRevision','allowIncomplete')
                    if key in existing_route_data})
            elif manual_route_override and isinstance(existing_route_data, dict):
                # Keep APS-maintained takt, resource rules and variants visible
                # in the route snapshot. K3 still refreshes order/source fields,
                # but a missing source standard time must not make the UI show
                # an apparently unconfigured route after every sync.
                incoming_processes=route_payload.get('processes') or []
                manual_processes=existing_route_data.get('processes') or []
                manual_by_code={str(p.get('processCode') or p.get('code') or ''): p for p in manual_processes if isinstance(p, dict)}
                merged_processes=[]
                for process in incoming_processes:
                    code=str(process.get('processCode') or process.get('code') or '')
                    merged_processes.append(manual_by_code.get(code, process) if code else process)
                known={str(p.get('processCode') or p.get('code') or '') for p in merged_processes if isinstance(p, dict)}
                merged_processes.extend(p for p in manual_processes if str(p.get('processCode') or p.get('code') or '') not in known)
                route_payload['processes']=merged_processes
                route_payload['structure']=[p.get('processName') or p.get('processCode') for p in merged_processes if isinstance(p, dict)]
            if existing_route_data and existing_route_data.get('variants'):
                route_payload['variants'] = existing_route_data['variants']
            if existing_route_data:
                revision = int(existing_route_data.get('configRevision') or 0)
                changed = existing_route_data.get('processes') != route_payload.get('processes')
                route_payload['configRevision'] = revision + int(changed)
                if 'allowIncomplete' in existing_route_data:
                    route_payload['allowIncomplete'] = existing_route_data['allowIncomplete']
            db.execute(text("insert into t_mst_route_process_route (c_route_id,c_route_code,c_route_version,c_product_id,c_route_status,j_route_data,d_source_update_time) values (:id,:code,:version,:product,'active',cast(:data as jsonb),:source) on conflict (c_route_id) do update set c_route_code=excluded.c_route_code,c_route_version=excluded.c_route_version,c_product_id=excluded.c_product_id,j_route_data=excluded.j_route_data,d_source_update_time=excluded.d_source_update_time,d_update_time=now() where t_mst_route_process_route.d_source_update_time is null or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_mst_route_process_route.d_source_update_time)"), {'id':rid,'code':item.get('routeCode',rid),'version':item.get('routeVersion','1'),'product':item.get('productId',''),'data':json.dumps(route_payload,ensure_ascii=False,default=str),'source':source})
            if existing_route:
                routes_updated += 1
            else:
                routes_created += 1
        else:
            routes_ignored += 1
        if existing_route_data and existing_route_data.get('structureManaged'):
            processes_ignored += len(item.get('processes') or [])
            continue
        # A K3 route can change an operation code while keeping its sequence
        # number. The old APS row then has a different c_process_id but still
        # occupies the (route, sequence) unique key, so a plain upsert by
        # c_process_id raises a 500 and rolls back the whole ERP snapshot.
        # Reconcile stale, unreferenced rows before inserting the new route
        # version. Referenced legacy rows are retained and can be reused below
        # at the same sequence, preserving existing order-process links.
        incoming_processes = item.get('processes') or []
        previous_steps = stored_tool_steps(db, rid) if existing_route or incoming_processes else []
        before = {**(existing_route_data or {}), 'processes':previous_steps}
        if route_writable and incoming_processes:
            incoming_ids = {str(p.get('processId') or f'{rid}-{p.get("sequenceNo", 1)}') for p in incoming_processes}
            stale_ids = {str(step['processId']) for step in previous_steps} - incoming_ids
            if stale_ids:
                referenced = set(db.execute(text('''select distinct c_process_id
                    from t_ord_route_order_process where c_process_id = any(:ids)'''), {'ids': list(stale_ids)}).scalars().all())
                deletable = stale_ids - {str(value) for value in referenced}
                if deletable:
                    db.execute(text('''delete from t_mst_route_process
                        where c_route_id=:route and c_process_id = any(:ids)'''), {'route': rid, 'ids': list(deletable)})
        for process in item.get('processes',[]):
            pid=str(process.get('processId') or f'{rid}-{process.get("sequenceNo",1)}')
            process_code=str(process.get('processCode') or pid).strip()
            process_name=str(process.get('processName') or process_code).strip()
            # 设备绑定使用 local_process 作为稳定外键，但工序主数据的来源
            # 仍然是 K3 路线快照。按工序编码幂等回填，避免路线同步后两套
            # 工序目录再次分叉。
            if process_code:
                db.execute(text('''insert into t_mst_local_process
                    (c_process_id,c_process_code,c_process_name,c_process_type,c_status,c_created_by)
                    values(:id,:code,:name,'route','active','SYSTEM')
                    on conflict(c_process_code) do update set
                      c_process_name=excluded.c_process_name,
                      c_status='active', d_update_time=now()'''), {
                        'id': f"K3-PROC-{hashlib.md5(process_code.encode('utf-8')).hexdigest()}",
                        'code': process_code, 'name': process_name})
            duration=process.get('standardDuration')
            # A real K3 operation may be available before its standard time is
            # maintained. Persist the operation with zero duration so the
            # implementation page can show and complete it; the scheduler
            # still rejects zero duration with ROUTE_DURATION_MISSING.
            duration_unit = process.get('durationUnit') or CANONICAL_DURATION_UNIT
            try:
                duration = duration_to_minutes(duration or 0, duration_unit)
            except ValueError as exc:
                raise HTTPException(422, detail={'code': 'ROUTE_DURATION_UNIT_INVALID', 'message': str(exc)}) from exc
            existing_process=db.execute(text('select d_source_update_time,b_manual_override from t_mst_route_process where c_process_id=:id'), {'id':pid}).mappings().first()
            existing_source=existing_process.get('d_source_update_time') if existing_process else None
            manual_override=bool(existing_process and existing_process.get('b_manual_override'))
            # APS-maintained takt/standard time is authoritative once a user
            # has saved it. A K3 snapshot with a missing/zero activity time
            # must never erase that value on the next real-time sync.
            process_writable=not manual_override and (not existing_source or (source is not None and source > existing_source))
            if process_writable:
                constraints = process.get('constraints',{}) if isinstance(process.get('constraints',{}),dict) else {}
                candidates = process.get('resourceCandidates') or process.get('resource_candidates')
                if candidates:
                    constraints = {**constraints, 'resourceCandidates': [str(value) for value in candidates]}
                if duration <= 0:
                    constraints = {**constraints, 'durationQuality': 'MISSING', 'durationSource': constraints.get('durationSource') or 'K3_STANDARD_TIME_MISSING'}
                if str(duration_unit).strip().lower() not in {'minute', 'minutes', 'min', 'm', '分钟', '分', 'minute/order', '分钟/工单'}:
                    constraints = {**constraints, 'durationSourceUnit': str(duration_unit)}
                sequence = int(process.get('sequenceNo', 1) or 1)
                # If a source operation was renamed, reuse a referenced legacy
                # row at this sequence instead of violating the unique key.
                sequence_owner = db.execute(text('''select c_process_id from t_mst_route_process
                    where c_route_id=:route and n_sequence_no=:seq and c_process_id<>:id'''),
                    {'route': rid, 'seq': sequence, 'id': pid}).scalar()
                effective_pid = pid
                if sequence_owner:
                    owner_referenced = db.execute(text('''select 1 from t_ord_route_order_process
                        where c_process_id=:id limit 1'''), {'id': sequence_owner}).scalar()
                    if owner_referenced:
                        effective_pid = str(sequence_owner)
                    else:
                        db.execute(text('''delete from t_mst_route_process
                            where c_route_id=:route and c_process_id=:id'''), {'route': rid, 'id': sequence_owner})
                db.execute(text("insert into t_mst_route_process (c_process_id,c_route_id,c_process_code,c_process_name,n_sequence_no,b_required,n_standard_duration,c_duration_unit,j_process_constraints,d_source_update_time,b_manual_override) values (:id,:route,:code,:name,:seq,:required,:duration,'minute',cast(:constraints as jsonb),:source,false) on conflict (c_process_id) do update set c_route_id=excluded.c_route_id,c_process_code=excluded.c_process_code,c_process_name=excluded.c_process_name,n_sequence_no=excluded.n_sequence_no,b_required=excluded.b_required,n_standard_duration=excluded.n_standard_duration,j_process_constraints=excluded.j_process_constraints,d_source_update_time=excluded.d_source_update_time,b_manual_override=false,d_update_time=now() where coalesce(t_mst_route_process.b_manual_override,false)=false and (t_mst_route_process.d_source_update_time is null or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_mst_route_process.d_source_update_time))"), {'id':effective_pid,'route':rid,'code':process_code,'name':process_name,'seq':sequence,'required':process.get('required',True),'duration':duration,'constraints':json.dumps(constraints,ensure_ascii=False),'source':source})
                if existing_process:
                    processes_updated += 1
                else:
                    processes_created += 1
            else:
                processes_ignored += 1
        if route_tool_assignments(before) or route_tool_assignments({**route_payload,'processes':incoming_processes}):
            saved = {**route_payload, 'processes':stored_tool_steps(db, rid)}
            record_route_changes(db, user, item.get('routeCode') or rid, before, saved, source='ERP')
    result={'batchId':batch,'routes':routes_created + routes_updated,'processes':processes_created + processes_updated,
            'created':routes_created + processes_created,'updated':routes_updated + processes_updated,'ignored':routes_ignored + processes_ignored,
            'routesCreated':routes_created,'routesUpdated':routes_updated,'routesIgnored':routes_ignored,
            'processesCreated':processes_created,'processesUpdated':processes_updated,'processesIgnored':processes_ignored}
    _log(db,'IF-ORD-004','IN',batch,{'count':len(items),'payloadHash':_payload_hash(payload)},result); db.commit(); return result


@router.post('/erp/material-readiness/sync', dependencies=[Depends(lock_plan_writer)])
def sync_material_readiness(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    items=payload.get('items') or []; batch=str(payload.get('batchId') or new_id('batch')); prev=_previous(db,'IF-ORD-005',batch,payload)
    if prev: return prev
    updated=ignored=0; latest_source_by_order={}
    purchase_orders = set(db.execute(text("""select c_order_id from t_ord_base_production_order
        where c_order_id=any(:ids) and j_purchase_materials is not null"""),
        {'ids':[item.get('orderId') for item in items]}).scalars())
    for item in items:
        source=_iso_time(item.get('sourceUpdateTime'))
        order_id=item.get('orderId')
        if order_id in purchase_orders:
            ignored += 1
            continue
        previous_source = latest_source_by_order.setdefault(order_id, None)
        if source and (previous_source is None or source > previous_source):
            latest_source_by_order[order_id] = source
        current=db.execute(text('select d_source_update_time from t_ord_base_production_order where c_order_id=:id'),{'id':order_id}).scalar()
        if current and (source is None or source <= current): ignored += 1; continue
        material_id=item.get('materialId') or item.get('materialCode')
        if material_id:
            required=float(item.get('requiredQuantity') or 0); available=float(item.get('availableQuantity') or 0)
            if required <= 0 or available < 0:
                raise HTTPException(422, detail={'code':'MATERIAL_QUANTITY_INVALID','message':'物料必需数量必须大于 0 且可用数量不能为负'})
            shortage=max(0, required-available)
            db.execute(text("""insert into t_ord_material_readiness_detail
                (c_order_id,c_material_id,n_required_quantity,n_available_quantity,n_shortage_quantity,c_material_ready_status,d_expected_arrival_time,d_source_update_time)
                values(:order,:material,:required,:available,:shortage,:status,:arrival,:source)
                on conflict(c_order_id,c_material_id) do update set n_required_quantity=excluded.n_required_quantity,n_available_quantity=excluded.n_available_quantity,
                n_shortage_quantity=excluded.n_shortage_quantity,c_material_ready_status=excluded.c_material_ready_status,d_expected_arrival_time=excluded.d_expected_arrival_time,
                d_source_update_time=excluded.d_source_update_time,d_update_time=now()
                where t_ord_material_readiness_detail.d_source_update_time is null or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_ord_material_readiness_detail.d_source_update_time)"""),
                {'order':order_id,'material':material_id,'required':required,'available':available,'shortage':shortage,'status':item.get('materialReadyStatus') or 'UNKNOWN','arrival':_iso_time(item.get('expectedArrivalTime')),'source':source})
        updated += 1
    for order_id, latest_source in latest_source_by_order.items():
        if not order_id: continue
        order=db.execute(text('select c_product_id from t_ord_base_production_order where c_order_id=:id'),{'id':order_id}).scalar()
        bom=db.execute(text("select coalesce(j_bom_data->'items','[]'::jsonb) from t_mst_product_product where c_product_id=:product"),{'product':order}).scalar() or []
        details=db.execute(text("select c_material_id,n_required_quantity,n_available_quantity,n_shortage_quantity,c_material_ready_status,max(d_expected_arrival_time) over () arrival from t_ord_material_readiness_detail where c_order_id=:id"),{'id':order_id}).mappings().all()
        status=calculate_material_status(bom, details)
        db.execute(text("update t_ord_base_production_order set c_material_ready_status=:status,d_expected_arrival_time=(select max(d_expected_arrival_time) from t_ord_material_readiness_detail where c_order_id=:id),d_source_update_time=coalesce(d_source_update_time,:source),d_update_time=now() where c_order_id=:id"),{'status':status,'id':order_id,'source':latest_source})
    result={'batchId':batch,'total':len(items),'updated':updated,'ignored':ignored}; _log(db,'IF-ORD-005','IN',batch,{'count':len(items),'payloadHash':_payload_hash(payload)},result); db.commit(); return result

@router.post('/erp/material-inventory/sync', dependencies=[Depends(lock_plan_writer)])
def sync_material_inventory(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    items=payload.get('items') or []; batch=str(payload.get('batchId') or new_id('batch')); prev=_previous(db,'IF-ORD-007',batch,payload)
    if prev: return prev
    updated=ignored=0
    for item in items:
        mid=str(item.get('materialId') or item.get('materialCode') or '')
        if not mid: continue
        source=_iso_time(item.get('sourceUpdateTime'))
        current=db.execute(text('select d_source_update_time from t_mst_material_inventory where c_material_id=:id'),{'id':mid}).scalar()
        if current and (source is None or source <= current): ignored += 1; continue
        db.execute(text('''insert into t_mst_material_inventory(c_material_id,c_material_code,c_material_name,n_available_quantity,c_unit,c_expected_arrival_date,d_source_update_time) values(:id,:code,:name,:qty,:unit,:arrival,:source) on conflict(c_material_id) do update set c_material_code=excluded.c_material_code,c_material_name=excluded.c_material_name,n_available_quantity=excluded.n_available_quantity,c_unit=excluded.c_unit,c_expected_arrival_date=excluded.c_expected_arrival_date,d_source_update_time=excluded.d_source_update_time,d_update_time=now()'''), {'id':mid,'code':item.get('materialCode',mid),'name':item.get('materialName'),'qty':item.get('availableQuantity',0),'unit':item.get('unit','件'),'arrival':_iso_date(item.get('expectedArrivalDate')),'source':source}); updated+=1
    result={'batchId':batch,'total':len(items),'updated':updated,'ignored':ignored}; _log(db,'IF-ORD-007','IN',batch,{'count':len(items),'payloadHash':_payload_hash(payload)},result); db.commit(); return result


@router.post('/erp/resources/sync', dependencies=[Depends(lock_plan_writer)])
def sync_resources(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    items=payload.get('items') or []; batch=str(payload.get('batchId') or new_id('batch')); prev=_previous(db,'IF-ORD-006',batch,payload)
    if prev: return prev
    updated=ignored=0
    for item in items:
        rid=str(item.get('resourceId') or item.get('resourceCode') or '')
        if not rid: continue
        source=_iso_time(item.get('sourceUpdateTime')); current=db.execute(text('select d_source_update_time from t_res_base_resource where c_resource_id=:id'),{'id':rid}).scalar()
        if current and (source is None or source <= current): ignored += 1; continue
        # 设备能力、状态、车间和启用状态属于 APS 现场维护数据。ERP
        # 全量同步只负责发现新设备及更新来源时间，不能把源端的默认
        # available/空能力覆盖掉计划员已经在“设备与能力”中保存的配置。
        # 新设备仍完整写入；已有设备只更新来源标识和可安全更新的主档字段。
        existing_row=db.execute(text('''select r.c_resource_id,r.j_capability_data,
                (select count(*) from t_res_process_binding b
                 where b.c_resource_id=r.c_resource_id and b.c_status='active') as active_bindings
            from t_res_base_resource r where r.c_resource_id=:id'''),{'id':rid}).mappings().first()
        source=_iso_time(item.get('sourceUpdateTime'))
        if existing_row:
            existing_cap=existing_row.get('j_capability_data') or {}
            if isinstance(existing_cap,str):
                try: existing_cap=json.loads(existing_cap)
                except (TypeError,ValueError): existing_cap={}
            if not isinstance(existing_cap,dict):
                existing_cap={}
            # A row with no APS capability yet may be initialized from ERP on
            # its first sync. Once a process, area, rate or binding exists,
            # the APS copy is authoritative and must survive later snapshots.
            local_capability=bool(existing_row.get('active_bindings')) or any(
                key in existing_cap and existing_cap.get(key) not in (None,'',[],{})
                for key in ('processCodes','process','processPriorities','range','capacity','changeover','workArea','compatibleDevices')
            ) or ('concurrentAllowed' in existing_cap and existing_cap.get('concurrentAllowed') is False)
            update_sql='''update t_res_base_resource set
                c_resource_code=coalesce(:code,c_resource_code),
                c_resource_name=coalesce(nullif(:name,''),c_resource_name),
                c_resource_type=coalesce(nullif(:type,''),c_resource_type),
                d_source_update_time=:source,d_update_time=now()'''
            if not local_capability:
                update_sql=update_sql.replace('d_source_update_time=:source', 'j_capability_data=cast(:cap as jsonb),d_source_update_time=:source')
            db.execute(text(update_sql + ' where c_resource_id=:id'),
                {'id':rid,'code':item.get('resourceCode') or rid,'name':item.get('resourceName'),'type':item.get('resourceType','equipment'),'cap':json.dumps(item.get('capability',{}),ensure_ascii=False),'source':source})
        else:
            db.execute(text('''insert into t_res_base_resource
                (c_resource_id,c_resource_code,c_resource_name,c_workshop_code,c_resource_type,j_capability_data,c_resource_status,b_enabled,d_source_update_time)
                values (:id,:code,:name,:workshop,:type,cast(:cap as jsonb),:status,:enabled,:source)'''),
                {'id':rid,'code':item.get('resourceCode',rid),'name':item.get('resourceName',rid),'workshop':item.get('workshopCode'),'type':item.get('resourceType','equipment'),'cap':json.dumps(item.get('capability',{}),ensure_ascii=False),'status':item.get('status','available'),'enabled':item.get('enabled',True),'source':source})
        updated+=1
    result={'batchId':batch,'total':len(items),'updated':updated,'ignored':ignored}; _log(db,'IF-ORD-006','IN',batch,{'count':len(items),'payloadHash':_payload_hash(payload)},result); db.commit(); return result


@router.post('/erp/calendar/sync', dependencies=[Depends(lock_plan_writer)])
def sync_calendar(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    items=payload.get('items') or []; batch=str(payload.get('batchId') or new_id('batch')); prev=_previous(db,'IF-ORD-008',batch,payload)
    if prev: return prev
    updated=ignored=0
    for item in items:
        workshop, periods, working_day = _validate_calendar_item(item)
        cid=str(item.get('calendarId') or f"{workshop}-{item.get('calendarDate')}")
        source=_iso_time(item.get('sourceUpdateTime'))
        calendar_result=db.execute(text("insert into t_res_calendar_work_calendar (c_calendar_id,c_workshop_code,d_calendar_date,j_work_periods,b_working_day,j_exception_data,d_source_update_time) values (:id,:workshop,:date,cast(:periods as jsonb),:working,cast(:exception as jsonb),:source) on conflict (c_workshop_code,d_calendar_date) do update set c_calendar_id=excluded.c_calendar_id,j_work_periods=excluded.j_work_periods,b_working_day=excluded.b_working_day,j_exception_data=excluded.j_exception_data,d_source_update_time=excluded.d_source_update_time,d_update_time=now() where t_res_calendar_work_calendar.d_source_update_time is null or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_res_calendar_work_calendar.d_source_update_time)"),{'id':cid,'workshop':workshop,'date':item.get('calendarDate'),'periods':json.dumps(periods,ensure_ascii=False),'working':working_day,'exception':json.dumps(item.get('exception',{}),ensure_ascii=False),'source':source})
        if calendar_result.rowcount:
            updated += 1
        else:
            ignored += 1
    result={'batchId':batch,'total':len(items),'updated':updated,'ignored':ignored}
    _log(db,'IF-ORD-008','IN',batch,{'count':len(items),'payloadHash':_payload_hash(payload)},result)
    db.execute(text("""insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status)
        values(:log,:user,'CALENDAR_SYNC','calendar',:id,cast(:after as jsonb),'success')"""), {'log':new_id('audit'),'user':user['sub'],'id':batch,'after':json.dumps({'summary':f'同步排产引擎：{updated} 个日期','updated':updated,'ignored':ignored},ensure_ascii=False)})
    db.commit(); return result

@router.get('/calendar')
def calendar(db: Session = Depends(get_db), user=Depends(require_permission('SCHEDULE_PARAM_VIEW', action='read'))):
    rows = db.execute(text('select c_calendar_id,c_workshop_code,d_calendar_date,j_work_periods,b_working_day,j_exception_data from t_res_calendar_work_calendar order by d_calendar_date,c_workshop_code')).mappings().all()
    return {'items':[dict(row) for row in rows], 'workshops':workshop_options(db)}

@router.delete('/calendar/{workshop}/{calendar_date}', dependencies=[Depends(lock_plan_writer)])
def delete_calendar(workshop: str, calendar_date: str, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    result=db.execute(text('delete from t_res_calendar_work_calendar where c_workshop_code=:workshop and d_calendar_date=:date'),{'workshop':workshop,'date':calendar_date})
    db.commit(); return {'deleted':result.rowcount}

@router.get('/calendar/templates')
def calendar_templates(db: Session = Depends(get_db), user=Depends(require_permission('SCHEDULE_PARAM_VIEW', action='read'))):
    shifts=db.execute(text('select * from t_res_shift_template order by c_shift_id')).mappings().all()
    from app.services.schedule_visibility import visible_tasks
    cte, params, _ = visible_tasks(db, user['sub'],current_formal=True)
    stops=db.execute(text(cte + """ select s.*, coalesce(impact.items,'[]'::jsonb) as impacts
        from t_res_shutdown_plan s left join lateral (
            select jsonb_agg(jsonb_build_object('order',o.c_order_no,'device',r.c_resource_code,
                'version',v.c_schedule_version_no,'status',v.c_schedule_status)
                order by t.d_plan_start_time,t.c_task_id) as items
            from visible_tasks t join t_res_base_resource r using(c_resource_id)
            join t_ord_base_production_order o using(c_order_id)
            join t_aps_version_schedule_version v using(c_schedule_version_id)
            where v.c_schedule_status in ('formal','candidate') and t.c_task_status not in ('cancelled','completed')
              and r.c_workshop_code=s.c_workshop_code and t.d_plan_end_time>s.d_start_time
              and least(t.d_plan_start_time,nullif(t.j_schedule_details->>'setupStart','')::timestamptz)<s.d_end_time
              and s.c_status not in ('cancelled','completed','已取消','已结束')
        ) impact on true order by s.d_start_time"""),params).mappings().all()
    return {'shiftTemplates':[dict(x) for x in shifts], 'shutdownPlans':[dict(x) for x in stops]}

@router.post('/calendar/templates', dependencies=[Depends(lock_plan_writer)])
def save_calendar_templates(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    for item in payload.get('shiftTemplates') or []:
        raw_device_overtime = item.get('deviceOvertime', item.get('j_device_overtime'))
        if raw_device_overtime is None:
            raw_device_overtime = db.execute(text('select j_device_overtime from t_res_shift_template where c_shift_id=:id'), {'id': item.get('id')}).scalar()
        device_overtime = _normalize_device_overtime(db, raw_device_overtime or [])
        db.execute(text('''insert into t_res_shift_template(c_shift_id,c_shift_name,c_scope,j_shifts,j_device_overtime,n_hours,b_overnight,d_effective_date,b_active)
            values(:id,:name,:scope,cast(:shifts as jsonb),cast(:device_overtime as jsonb),:hours,:overnight,:effective,:active)
            on conflict(c_shift_id) do update set c_shift_name=excluded.c_shift_name,c_scope=excluded.c_scope,
              j_shifts=excluded.j_shifts,j_device_overtime=excluded.j_device_overtime,n_hours=excluded.n_hours,
              b_overnight=excluded.b_overnight,d_effective_date=excluded.d_effective_date,b_active=excluded.b_active,d_update_time=now()'''),
            {'id':item.get('id'),'name':item.get('name'),'scope':item.get('scope','全厂'),
             'shifts':json.dumps(item.get('shifts',[]),ensure_ascii=False),
             'device_overtime':json.dumps(device_overtime,ensure_ascii=False),
             'hours':item.get('hours',0),'overnight':item.get('overnight',False),
             'effective':str(item.get('effective','')).split(' ')[0] or None,'active':item.get('active',True)})
    for item in payload.get('shutdownPlans') or []:
        workshop=str(item.get('workshop') or '').strip()
        if not workshop: raise HTTPException(422,detail={'code':'SHUTDOWN_WORKSHOP_REQUIRED','message':'停机计划必须填写车间'})
        start=_iso_time(item.get('start')); end=_iso_time(item.get('end'))
        if not start or not end or end <= start: raise HTTPException(422,detail={'code':'SHUTDOWN_TIME_INVALID','message':'停机开始时间必须早于结束时间'})
        status = item.get('status') or 'planned'
        status = {'待生效':'planned', 'pending':'planned', '已生效':'active', '生效中':'active',
                  '已取消':'cancelled', '已结束':'completed'}.get(status, status)
        if status not in ('planned', 'approved', 'active', 'cancelled', 'completed'):
            raise HTTPException(422, detail={'code':'SHUTDOWN_STATUS_INVALID','message':'停产状态无效，请刷新后重新保存'})
        overlap=db.execute(text("select c_shutdown_id from t_res_shutdown_plan where c_status not in ('cancelled','completed','已取消','已结束') and c_workshop_code=:workshop and c_shutdown_id<>coalesce(:id,'') and d_start_time < :end and d_end_time > :start limit 1"),{'workshop':workshop,'id':item.get('id'),'start':start,'end':end}).scalar()
        if overlap and status in ('planned','approved','active'): raise HTTPException(422,detail={'code':'SHUTDOWN_OVERLAP','message':'同一车间停机计划存在时间重叠','conflictId':overlap})
        db.execute(text('''insert into t_res_shutdown_plan(c_shutdown_id,c_workshop_code,d_start_time,d_end_time,c_shift_scope,c_reason,c_status,j_extra_data) values(:id,:workshop,:start,:end,:scope,:reason,:status,cast(:extra as jsonb)) on conflict(c_shutdown_id) do update set c_workshop_code=excluded.c_workshop_code,d_start_time=excluded.d_start_time,d_end_time=excluded.d_end_time,c_shift_scope=excluded.c_shift_scope,c_reason=excluded.c_reason,c_status=excluded.c_status,j_extra_data=excluded.j_extra_data,d_update_time=now()'''), {'id':item.get('id'),'workshop':workshop,'start':start,'end':end,'scope':item.get('shifts'),'reason':item.get('reason'),'status':status,'extra':json.dumps(item,ensure_ascii=False,default=str)})
    change_id=new_id('calendar-change')
    audit_payload={'summary':f"保存班次模板 {len(payload.get('shiftTemplates') or [])} 套、停产计划 {len(payload.get('shutdownPlans') or [])} 条",'shiftTemplates':len(payload.get('shiftTemplates') or []),'deviceOvertimeRows':sum(len(item.get('deviceOvertime') or item.get('j_device_overtime') or []) for item in (payload.get('shiftTemplates') or []) if isinstance(item,dict)),'shutdownPlans':len(payload.get('shutdownPlans') or [])}
    for action, count in (('SHIFT_TEMPLATE_SAVE',len(payload.get('shiftTemplates') or [])),('SHUTDOWN_PLAN_SAVE',len(payload.get('shutdownPlans') or []))):
        if count:
            db.execute(text("""insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status)
                values(:log,:user,:action,'calendar',:id,cast(:after as jsonb),'success')"""), {'log':new_id('audit'),'user':user['sub'],'action':action,'id':change_id,'after':json.dumps(audit_payload,ensure_ascii=False)})
    db.commit(); return {'status':'saved','changeId':change_id}

@router.delete('/calendar/templates/{template_type}/{item_id}', dependencies=[Depends(lock_plan_writer)])
def delete_calendar_template(template_type: str, item_id: str, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    if template_type == 'shift':
        result=db.execute(text('delete from t_res_shift_template where c_shift_id=:id'), {'id':item_id})
        action='SHIFT_TEMPLATE_DELETE'
    elif template_type == 'shutdown':
        result=db.execute(text('delete from t_res_shutdown_plan where c_shutdown_id=:id'), {'id':item_id})
        action='SHUTDOWN_PLAN_DELETE'
    else:
        raise HTTPException(422, detail={'code':'CALENDAR_TEMPLATE_TYPE_INVALID','message':'模板类型必须是 shift 或 shutdown'})
    if not result.rowcount: raise HTTPException(404, detail={'code':'CALENDAR_TEMPLATE_NOT_FOUND','message':'日历配置不存在'})
    db.execute(text("""insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status)
        values(:log,:user,:action,'calendar',:id,cast(:after as jsonb),'success')"""), {'log':new_id('audit'),'user':user['sub'],'action':action,'id':item_id,'after':json.dumps({'summary':f'删除日历配置 {item_id}'},ensure_ascii=False)})
    db.commit(); return {'deleted':1,'id':item_id}


@router.post('/mes/device-events', dependencies=[Depends(lock_plan_writer)])
def device_event(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MES_PUSH'))):
    """兼容设备事件入口；开工、报工、完工使用与 mes/events 相同的事务校验。"""
    from app.services.mes_execution import receive_mes_event
    result=receive_mes_event(payload,db,user,device_defaults=True)
    db.commit()
    return result


@router.post('/aps/risk-writeback', dependencies=[Depends(lock_plan_writer)])
def risk_writeback(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('RISK_CLOSE'))):
    batch=str(payload.get('batchId') or new_id('batch')); items=payload.get('items') or []; updated=0
    for item in items:
        risk_id=item.get('riskId') or item.get('cRiskId')
        if not risk_id: continue
        result=db.execute(text("update t_aps_risk_schedule_risk set c_risk_status=coalesce(:status,c_risk_status),c_owner_id=coalesce(:owner,c_owner_id),d_closed_time=case when :status='closed' then now() else d_closed_time end where c_risk_id=:id"), {'id':risk_id,'status':item.get('status'),'owner':item.get('ownerId') or item.get('owner')})
        updated += result.rowcount
    result={'batchId':batch,'status':'accepted','total':len(items),'updated':updated}; _log(db,'IF-APS-014','OUT',batch,{'count':result['total'],'payloadHash':_payload_hash(payload)},result); db.commit(); return result
