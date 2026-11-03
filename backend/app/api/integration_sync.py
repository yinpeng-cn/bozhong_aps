"""ERP/MES 主数据、现场事件和 APS 对外回写接口。"""
from datetime import datetime, timezone, date
import json
import hashlib
import os
import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.security import get_current_user, require_permission
from app.services.ids import new_id
from app.services.material_status import calculate_material_status
from app.services.duration import CANONICAL_DURATION_UNIT, duration_to_minutes
from app.services.error_codes import INTEGRATION_BATCH_PAYLOAD_CONFLICT
from app.config.settings import get_settings
from app.services.order_quantity import below_minimum_order_quantity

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



def _payload_hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str, separators=(',', ':')).encode()).hexdigest()


def _status_text(value) -> str:
    """Normalize K3/Node-RED status values for the production-pool gate."""
    if isinstance(value, bool):
        return 'true' if value else 'false'
    return str(value or '').strip().lower().replace(' ', '').replace('_', '').replace('-', '')


def _order_sync_gate(item: dict) -> tuple[bool, str | None]:
    """Exclude terminal business states and original line quantities below 500.

    PRD_MO FStatus: 1计划、2计划确认、3下达、4开工、5完工、6结案、7结算。
    Never interpret FDocumentStatus (A/B/C/...) as a business status.
    """
    if item.get('syncEligible') is False or item.get('sync_eligible') is False:
        return False, 'Node-RED 标记为不可同步'
    bill_type_code = str(item.get('billTypeCode') or '').strip()
    bill_type_name = str(item.get('billTypeName') or '').strip()
    if (bill_type_code and bill_type_code not in {'SCDD03_SYS','SCDD031_SYS'}) or (not bill_type_code and bill_type_name and bill_type_name not in {'直接入库-半成品普通生产','直接入库-包装普通生产'}):
        return False, '单据类型不属于直接入库-半成品/包装普通生产'
    flags = {
        '完工': ('isCompleted', 'completed', 'isFinished', 'finished', '完工'),
        '结案': ('isClosed', 'closed', '结案'),
        '结算': ('isSettled', 'settled', '结算'),
    }
    for label, keys in flags.items():
        if any(item.get(key) is True for key in keys):
            return False, f'订单已{label}'
    terminal = {
        '5': '完工', '完工': '完工', '已完工': '完工', '完成': '完工', '已完成': '完工', 'completed': '完工', 'finished': '完工',
        '6': '结案', '结案': '结案', '已结案': '结案', '关闭': '结案', '已关闭': '结案', 'closed': '结案', 'close': '结案',
        '7': '结算', '结算': '结算', '已结算': '结算', 'settled': '结算',
    }
    # Only business-status fields use the numeric K3 enumeration.  A numeric
    # close/settlement flag has a separate dictionary and must not be guessed.
    for key in ('businessStatus', 'businessStatusName', 'FStatus', 'orderStatus', 'status', '生产订单状态', '业务状态',
                'closeStatus', 'closedStatus', 'settlementStatus', 'orderCloseStatus', '结案状态', '关闭状态'):
        value = _status_text(item.get(key))
        if key in ('closeStatus', 'closedStatus', 'settlementStatus', 'orderCloseStatus', '结案状态', '关闭状态') and value in {'5','6','7'}:
            continue
        if value in terminal:
            return False, f'订单已{terminal[value]}'
    if below_minimum_order_quantity(item.get('orderQuantity')):
        return False, '订单数量小于500'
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


@router.post('/erp/full-reset')
def full_reset(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    """Clear the replaceable APS business snapshot before a K3 full load.

    Full synchronization is a source-of-truth replacement, so rows that were
    removed or stopped in K3 must not survive as local orders or replaceable
    master data. Customer records are retained to protect APS-owned grades.
    The reset is intentionally explicit and only callable by the integration
    flow with the confirmation marker; audit and security tables are retained.
    """
    if payload.get('replaceAll') is not True or payload.get('confirmation') != 'K3CLOUD_FULL_REPLACE':
        raise HTTPException(422, detail={'code': 'FULL_RESET_CONFIRMATION_REQUIRED', 'message': '全量替换必须由 Node-RED 提供确认标记'})
    tables = [
        't_int_mes_receipt_fact', 't_int_mes_dispatch_task', 't_int_mes_compensation_task',
        't_mes_actual_execution', 't_aps_risk_schedule_risk', 't_aps_eval_promise_evaluation',
        't_aps_task_schedule_task', 't_aps_version_schedule_version', 't_aps_run_algorithm_run',
        't_ord_material_readiness_detail', 't_ord_route_order_process', 't_ord_base_production_order',
        't_mst_route_process', 't_mst_route_process_route', 't_mst_product_bom_version',
        't_mst_product_product', 't_mst_material_inventory',
    ]
    # Customers retain APS-maintained grades across full loads; customer
    # names/codes are refreshed by upsert. Equipment, tooling, work areas and
    # workshop calendars are APS-owned implementation data outside this reset. Node-RED
    # does not own or replace them. Source snapshots below are the only rows
    # replaced by a K3 full load.
    source_replace_tables = {
        't_mst_route_process', 't_mst_route_process_route', 't_mst_product_bom_version',
        't_mst_product_product', 't_mst_material_inventory',
        't_ord_base_production_order',
    }
    deleted = {}
    for table in tables:
        predicate = ' WHERE d_source_update_time IS NOT NULL' if table in source_replace_tables else ''
        result = db.execute(text(f'DELETE FROM {table}{predicate}'))
        deleted[table] = int(result.rowcount or 0)
    batch = str(payload.get('batchId') or new_id('full-reset'))
    result = {'batchId': batch, 'status': 'reset', 'deleted': deleted, 'totalDeleted': sum(deleted.values())}
    _log(db, 'IF-ORD-001', 'IN', batch, {'replaceAll': True, 'confirmation': 'K3CLOUD_FULL_REPLACE'}, result)
    db.commit()
    return result


@router.post('/erp/k3/full-sync')
def trigger_k3_full_sync(user=Depends(require_permission('MASTER_DATA_WRITE'))):
    """Trigger the real K3 full load through the local Node-RED flow.

    The browser never writes ERP entities directly.  It only asks Node-RED to
    run the configured source adapter and waits for the normal backend refresh.
    """
    settings = get_settings()
    trigger_url = os.getenv('NODERED_K3_TRIGGER_URL', settings.nodered_k3_trigger_url).strip()
    trigger_token = os.getenv('NODERED_TRIGGER_TOKEN', settings.nodered_trigger_token).strip()
    if not trigger_token:
        raise HTTPException(503, detail={'code': 'NODERED_TRIGGER_AUTH_NOT_CONFIGURED', 'message': 'Node-RED 触发令牌未配置'})
    try:
        response = httpx.post(
            trigger_url,
            headers={'Authorization': f'Bearer {trigger_token}'},
            timeout=float(os.getenv('NODERED_TRIGGER_TIMEOUT_SECONDS', settings.nodered_trigger_timeout_seconds)),
        )
    except httpx.HTTPError as exc:
        raise HTTPException(502, detail={'code': 'NODERED_UNAVAILABLE', 'message': 'Node-RED 全量同步触发失败'}) from exc
    if response.status_code < 200 or response.status_code >= 300:
        raise HTTPException(502, detail={'code': 'NODERED_TRIGGER_REJECTED', 'message': f'Node-RED 返回 HTTP {response.status_code}'})
    try:
        accepted = response.json()
    except ValueError:
        accepted = {'accepted': True}
    return {'accepted': True, 'transport': 'node-red', 'trigger': accepted}


@router.post('/mes/actual-sync')
def trigger_mes_actual_sync(user=Depends(get_current_user)):
    """Manually trigger the Node-RED/MES report-quantity synchronization.

    The browser does not submit actual quantities.  Node-RED reads the MES
    report facts and posts them through ``/integration/mes/events``; this
    endpoint only starts that flow and returns its transport acknowledgement.
    """
    settings = get_settings()
    trigger_url = os.getenv('NODERED_MES_ACTUAL_TRIGGER_URL', settings.nodered_mes_actual_trigger_url).strip()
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


@router.post('/erp/customers/sync')
def sync_customers(payload: dict, db: Session = Depends(get_db), user=Depends(get_current_user)):
    items = payload.get('items') or []; batch = str(payload.get('batchId') or new_id('batch')); prev=_previous(db,'IF-ORD-002',batch,payload)
    if prev: return prev
    created = updated = ignored = 0
    for item in items:
        cid = str(item.get('customerId') or item.get('customerCode') or '')
        if not cid: continue
        exists = db.execute(text('select c_customer_id from t_mst_customer_customer where c_customer_id=:id'), {'id': cid}).scalar()
        # ERP owns identity fields; APS owns grades. Imports initialize C and
        # never overwrite a grade maintained in APS, including with default C.
        values = {'id': cid, 'code': item.get('customerCode', cid), 'name': item.get('customerName', cid), 'grade': 'C', 'source': _iso_time(item.get('sourceUpdateTime'))}
        if exists:
            current=db.execute(text('select d_source_update_time from t_mst_customer_customer where c_customer_id=:id'),{'id':cid}).scalar()
            if current and (values['source'] is None or values['source'] <= current): ignored += 1; continue
            db.execute(text("update t_mst_customer_customer set c_customer_code=:code,c_customer_name=:name,c_customer_grade=coalesce(nullif(trim(c_customer_grade),''),'C'),d_grade_effective_time=coalesce(d_grade_effective_time,now()),d_source_update_time=:source,d_update_time=now() where c_customer_id=:id"), values); updated += 1
        else:
            db.execute(text("insert into t_mst_customer_customer (c_customer_id,c_customer_code,c_customer_name,c_customer_grade,d_grade_effective_time,d_source_update_time) values (:id,:code,:name,:grade,now(),:source)"), values); created += 1
    result={'batchId':batch,'total':len(items),'created':created,'updated':updated,'ignored':ignored}; _log(db,'IF-ORD-002','IN',batch,{'count':len(items),'payloadHash':_payload_hash(payload)},result); db.commit(); return result


@router.post('/erp/products/sync')
def sync_products(payload: dict, db: Session = Depends(get_db), user=Depends(get_current_user)):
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

@router.post('/erp/tool-changeover/sync')
def sync_tool_changeover(payload: dict, db: Session = Depends(get_db), user=Depends(get_current_user)):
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
        exists=db.execute(text('select c_matrix_id from t_mst_tooling_changeover_matrix where c_matrix_id=:id'),{'id':matrix_id}).scalar()
        if exists:
            current=db.execute(text('select d_source_update_time from t_mst_tooling_changeover_matrix where c_matrix_id=:id'),{'id':matrix_id}).scalar()
            if current and (values['source'] is None or values['source'] <= current): ignored+=1; continue
            db.execute(text("update t_mst_tooling_changeover_matrix set c_from_tool_instance=:from_tool,c_to_tool_instance=:to_tool,c_from_product=:from_product,c_to_product=:to_product,c_resource_code=:resource,n_changeover_minutes=:changeover,n_change_mold_minutes=:mold,n_trial_minutes=:trial,n_cleaning_minutes=:cleaning,n_line_clear_minutes=:clear,d_source_update_time=:source,d_update_time=now() where c_matrix_id=:id"),values); updated+=1
        else:
            db.execute(text("insert into t_mst_tooling_changeover_matrix(c_matrix_id,c_from_tool_instance,c_to_tool_instance,c_from_product,c_to_product,c_resource_code,n_changeover_minutes,n_change_mold_minutes,n_trial_minutes,n_cleaning_minutes,n_line_clear_minutes,d_source_update_time) values(:id,:from_tool,:to_tool,:from_product,:to_product,:resource,:changeover,:mold,:trial,:cleaning,:clear,:source)"),values); created+=1
    result={'batchId':batch,'total':len(items),'created':created,'updated':updated,'ignored':ignored}; _log(db,'IF-ORD-015','IN',batch,{'count':len(items),'payloadHash':_payload_hash(payload)},result); db.commit(); return result


@router.post('/erp/routes/sync')
def sync_routes(payload: dict, db: Session = Depends(get_db), user=Depends(get_current_user)):
    items=payload.get('items') or []; batch=str(payload.get('batchId') or new_id('batch')); prev=_previous(db,'IF-ORD-004',batch,payload)
    if prev: return prev
    routes_created=routes_updated=routes_ignored=0
    processes_created=processes_updated=processes_ignored=0
    for item in items:
        rid=str(item.get('routeId') or item.get('routeCode') or '')
        if not rid: continue
        source=_iso_time(item.get('sourceUpdateTime'))
        existing_route=db.execute(text('select d_source_update_time from t_mst_route_process_route where c_route_id=:id'), {'id':rid}).scalar()
        route_writable=not existing_route or (source is not None and source > existing_route)
        if route_writable:
            db.execute(text("insert into t_mst_route_process_route (c_route_id,c_route_code,c_route_version,c_product_id,c_route_status,j_route_data,d_source_update_time) values (:id,:code,:version,:product,'active',cast(:data as jsonb),:source) on conflict (c_route_id) do update set c_route_code=excluded.c_route_code,c_route_version=excluded.c_route_version,c_product_id=excluded.c_product_id,j_route_data=excluded.j_route_data,d_source_update_time=excluded.d_source_update_time,d_update_time=now() where t_mst_route_process_route.d_source_update_time is null or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_mst_route_process_route.d_source_update_time)"), {'id':rid,'code':item.get('routeCode',rid),'version':item.get('routeVersion','1'),'product':item.get('productId',''),'data':json.dumps(item,ensure_ascii=False,default=str),'source':source})
            if existing_route:
                routes_updated += 1
            else:
                routes_created += 1
        else:
            routes_ignored += 1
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
            existing_process=db.execute(text('select d_source_update_time from t_mst_route_process where c_process_id=:id'), {'id':pid}).scalar()
            process_writable=not existing_process or (source is not None and source > existing_process)
            if process_writable:
                constraints = process.get('constraints',{}) if isinstance(process.get('constraints',{}),dict) else {}
                candidates = process.get('resourceCandidates') or process.get('resource_candidates')
                if candidates:
                    constraints = {**constraints, 'resourceCandidates': [str(value) for value in candidates]}
                if duration <= 0:
                    constraints = {**constraints, 'durationQuality': 'MISSING', 'durationSource': constraints.get('durationSource') or 'K3_STANDARD_TIME_MISSING'}
                if str(duration_unit).strip().lower() not in {'minute', 'minutes', 'min', 'm', '分钟', '分', 'minute/order', '分钟/工单'}:
                    constraints = {**constraints, 'durationSourceUnit': str(duration_unit)}
                db.execute(text("insert into t_mst_route_process (c_process_id,c_route_id,c_process_code,c_process_name,n_sequence_no,b_required,n_standard_duration,c_duration_unit,j_process_constraints,d_source_update_time) values (:id,:route,:code,:name,:seq,:required,:duration,'minute',cast(:constraints as jsonb),:source) on conflict (c_process_id) do update set c_route_id=excluded.c_route_id,c_process_code=excluded.c_process_code,c_process_name=excluded.c_process_name,n_sequence_no=excluded.n_sequence_no,b_required=excluded.b_required,n_standard_duration=excluded.n_standard_duration,j_process_constraints=excluded.j_process_constraints,d_source_update_time=excluded.d_source_update_time,d_update_time=now() where t_mst_route_process.d_source_update_time is null or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_mst_route_process.d_source_update_time)"), {'id':pid,'route':rid,'code':process_code,'name':process_name,'seq':process.get('sequenceNo',1),'required':process.get('required',True),'duration':duration,'constraints':json.dumps(constraints,ensure_ascii=False),'source':source})
                if existing_process:
                    processes_updated += 1
                else:
                    processes_created += 1
            else:
                processes_ignored += 1
    result={'batchId':batch,'routes':routes_created + routes_updated,'processes':processes_created + processes_updated,
            'created':routes_created + processes_created,'updated':routes_updated + processes_updated,'ignored':routes_ignored + processes_ignored,
            'routesCreated':routes_created,'routesUpdated':routes_updated,'routesIgnored':routes_ignored,
            'processesCreated':processes_created,'processesUpdated':processes_updated,'processesIgnored':processes_ignored}
    _log(db,'IF-ORD-004','IN',batch,{'count':len(items),'payloadHash':_payload_hash(payload)},result); db.commit(); return result


@router.post('/erp/material-readiness/sync')
def sync_material_readiness(payload: dict, db: Session = Depends(get_db), user=Depends(get_current_user)):
    items=payload.get('items') or []; batch=str(payload.get('batchId') or new_id('batch')); prev=_previous(db,'IF-ORD-005',batch,payload)
    if prev: return prev
    updated=ignored=0; touched_orders=set()
    for item in items:
        source=_iso_time(item.get('sourceUpdateTime'))
        order_id=item.get('orderId'); touched_orders.add(order_id)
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
    for order_id in touched_orders:
        if not order_id: continue
        order=db.execute(text('select c_product_id from t_ord_base_production_order where c_order_id=:id'),{'id':order_id}).scalar()
        bom=db.execute(text("select coalesce(j_bom_data->'items','[]'::jsonb) from t_mst_product_product where c_product_id=:product"),{'product':order}).scalar() or []
        details=db.execute(text("select c_material_id,n_required_quantity,n_available_quantity,n_shortage_quantity,c_material_ready_status,max(d_expected_arrival_time) over () arrival from t_ord_material_readiness_detail where c_order_id=:id"),{'id':order_id}).mappings().all()
        status=calculate_material_status(bom, details)
        db.execute(text("update t_ord_base_production_order set c_material_ready_status=:status,d_expected_arrival_time=(select max(d_expected_arrival_time) from t_ord_material_readiness_detail where c_order_id=:id),d_source_update_time=coalesce(d_source_update_time,:source),d_update_time=now() where c_order_id=:id"),{'status':status,'id':order_id,'source':max((_iso_time(x.get('sourceUpdateTime')) for x in items if x.get('orderId')==order_id and x.get('sourceUpdateTime')),default=None)})
    result={'batchId':batch,'total':len(items),'updated':updated,'ignored':ignored}; _log(db,'IF-ORD-005','IN',batch,{'count':len(items),'payloadHash':_payload_hash(payload)},result); db.commit(); return result

@router.post('/erp/material-inventory/sync')
def sync_material_inventory(payload: dict, db: Session = Depends(get_db), user=Depends(get_current_user)):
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


@router.post('/erp/resources/sync')
def sync_resources(payload: dict, db: Session = Depends(get_db), user=Depends(get_current_user)):
    items=payload.get('items') or []; batch=str(payload.get('batchId') or new_id('batch')); prev=_previous(db,'IF-ORD-006',batch,payload)
    if prev: return prev
    updated=ignored=0
    for item in items:
        rid=str(item.get('resourceId') or item.get('resourceCode') or '')
        if not rid: continue
        source=_iso_time(item.get('sourceUpdateTime')); current=db.execute(text('select d_source_update_time from t_res_base_resource where c_resource_id=:id'),{'id':rid}).scalar()
        if current and (source is None or source <= current): ignored += 1; continue
        db.execute(text("insert into t_res_base_resource (c_resource_id,c_resource_code,c_resource_name,c_workshop_code,c_resource_type,j_capability_data,c_resource_status,b_enabled,d_source_update_time) values (:id,:code,:name,:workshop,:type,cast(:cap as jsonb),:status,:enabled,:source) on conflict (c_resource_id) do update set c_resource_code=excluded.c_resource_code,c_resource_name=excluded.c_resource_name,c_workshop_code=excluded.c_workshop_code,j_capability_data=excluded.j_capability_data,c_resource_status=excluded.c_resource_status,b_enabled=excluded.b_enabled,d_source_update_time=excluded.d_source_update_time,d_update_time=now()"),{'id':rid,'code':item.get('resourceCode',rid),'name':item.get('resourceName',rid),'workshop':item.get('workshopCode'),'type':item.get('resourceType','equipment'),'cap':json.dumps(item.get('capability',{}),ensure_ascii=False),'status':item.get('status','available'),'enabled':item.get('enabled',True),'source':_iso_time(item.get('sourceUpdateTime'))}); updated+=1
    result={'batchId':batch,'total':len(items),'updated':updated,'ignored':ignored}; _log(db,'IF-ORD-006','IN',batch,{'count':len(items),'payloadHash':_payload_hash(payload)},result); db.commit(); return result


@router.post('/erp/calendar/sync')
def sync_calendar(payload: dict, db: Session = Depends(get_db), user=Depends(get_current_user)):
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
def calendar(db: Session = Depends(get_db), user=Depends(get_current_user)):
    rows = db.execute(text('select c_calendar_id,c_workshop_code,d_calendar_date,j_work_periods,b_working_day,j_exception_data from t_res_calendar_work_calendar order by d_calendar_date,c_workshop_code')).mappings().all()
    return {'items':[dict(row) for row in rows]}

@router.delete('/calendar/{workshop}/{calendar_date}')
def delete_calendar(workshop: str, calendar_date: str, db: Session = Depends(get_db), user=Depends(get_current_user)):
    result=db.execute(text('delete from t_res_calendar_work_calendar where c_workshop_code=:workshop and d_calendar_date=:date'),{'workshop':workshop,'date':calendar_date})
    db.commit(); return {'deleted':result.rowcount}

@router.get('/calendar/templates')
def calendar_templates(db: Session = Depends(get_db), user=Depends(get_current_user)):
    shifts=db.execute(text('select * from t_res_shift_template order by c_shift_id')).mappings().all()
    stops=db.execute(text('select * from t_res_shutdown_plan order by d_start_time')).mappings().all()
    return {'shiftTemplates':[dict(x) for x in shifts], 'shutdownPlans':[dict(x) for x in stops]}

@router.post('/calendar/templates')
def save_calendar_templates(payload: dict, db: Session = Depends(get_db), user=Depends(get_current_user)):
    for item in payload.get('shiftTemplates') or []:
        db.execute(text('''insert into t_res_shift_template(c_shift_id,c_shift_name,c_scope,j_shifts,n_hours,b_overnight,d_effective_date,b_active) values(:id,:name,:scope,cast(:shifts as jsonb),:hours,:overnight,:effective,:active) on conflict(c_shift_id) do update set c_shift_name=excluded.c_shift_name,c_scope=excluded.c_scope,j_shifts=excluded.j_shifts,n_hours=excluded.n_hours,b_overnight=excluded.b_overnight,d_effective_date=excluded.d_effective_date,b_active=excluded.b_active,d_update_time=now()'''), {'id':item.get('id'),'name':item.get('name'),'scope':item.get('scope','全厂'),'shifts':json.dumps(item.get('shifts',[]),ensure_ascii=False),'hours':item.get('hours',0),'overnight':item.get('overnight',False),'effective':str(item.get('effective','')).split(' ')[0] or None,'active':item.get('active',True)})
    for item in payload.get('shutdownPlans') or []:
        workshop=str(item.get('workshop') or '').strip()
        if not workshop: raise HTTPException(422,detail={'code':'SHUTDOWN_WORKSHOP_REQUIRED','message':'停机计划必须填写车间'})
        start=_iso_time(item.get('start')); end=_iso_time(item.get('end'))
        if not start or not end or end <= start: raise HTTPException(422,detail={'code':'SHUTDOWN_TIME_INVALID','message':'停机开始时间必须早于结束时间'})
        overlap=db.execute(text("select c_shutdown_id from t_res_shutdown_plan where c_workshop_code=:workshop and c_shutdown_id<>coalesce(:id,'') and d_start_time < :end and d_end_time > :start limit 1"),{'workshop':workshop,'id':item.get('id'),'start':start,'end':end}).scalar()
        if overlap: raise HTTPException(422,detail={'code':'SHUTDOWN_OVERLAP','message':'同一车间停机计划存在时间重叠','conflictId':overlap})
        db.execute(text('''insert into t_res_shutdown_plan(c_shutdown_id,c_workshop_code,d_start_time,d_end_time,c_shift_scope,c_reason,c_status,j_extra_data) values(:id,:workshop,:start,:end,:scope,:reason,:status,cast(:extra as jsonb)) on conflict(c_shutdown_id) do update set c_workshop_code=excluded.c_workshop_code,d_start_time=excluded.d_start_time,d_end_time=excluded.d_end_time,c_shift_scope=excluded.c_shift_scope,c_reason=excluded.c_reason,c_status=excluded.c_status,j_extra_data=excluded.j_extra_data,d_update_time=now()'''), {'id':item.get('id'),'workshop':workshop,'start':start,'end':end,'scope':item.get('shifts'),'reason':item.get('reason'),'status':item.get('status','pending'),'extra':json.dumps(item,ensure_ascii=False,default=str)})
    change_id=new_id('calendar-change')
    audit_payload={'summary':f"保存班次模板 {len(payload.get('shiftTemplates') or [])} 套、停产计划 {len(payload.get('shutdownPlans') or [])} 条",'shiftTemplates':len(payload.get('shiftTemplates') or []),'shutdownPlans':len(payload.get('shutdownPlans') or [])}
    for action, count in (('SHIFT_TEMPLATE_SAVE',len(payload.get('shiftTemplates') or [])),('SHUTDOWN_PLAN_SAVE',len(payload.get('shutdownPlans') or []))):
        if count:
            db.execute(text("""insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status)
                values(:log,:user,:action,'calendar',:id,cast(:after as jsonb),'success')"""), {'log':new_id('audit'),'user':user['sub'],'action':action,'id':change_id,'after':json.dumps(audit_payload,ensure_ascii=False)})
    db.commit(); return {'status':'saved','changeId':change_id}

@router.delete('/calendar/templates/{template_type}/{item_id}')
def delete_calendar_template(template_type: str, item_id: str, db: Session = Depends(get_db), user=Depends(get_current_user)):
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


@router.post('/mes/device-events')
def device_event(payload: dict, db: Session = Depends(get_db), user=Depends(get_current_user)):
    key=str(payload.get('idempotencyKey') or payload.get('eventId') or new_id('event'))
    existing=db.execute(text('select c_event_id,j_event_data from t_mes_actual_execution where c_idempotency_key=:key'),{'key':key}).mappings().first()
    if existing:
        previous=existing['j_event_data'] if isinstance(existing['j_event_data'],dict) else json.loads(existing['j_event_data'] or '{}')
        if previous != payload:
            raise HTTPException(409, detail={'code':'MES_IDEMPOTENCY_PAYLOAD_CONFLICT','message':'同一幂等键对应的设备事件内容发生变化'})
        return {'eventId':existing['c_event_id'],'duplicate':True}
    event_id=str(payload.get('eventId') or new_id('event')); event_type=payload.get('eventType','device_fault')
    raw_event_time=payload.get('eventTime')
    if raw_event_time:
        try:
            parsed_event_time=datetime.fromisoformat(str(raw_event_time).replace('Z','+00:00'))
            if parsed_event_time.tzinfo is None or parsed_event_time.utcoffset() is None:
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, detail={'code':'EVENT_TIME_INVALID','message':'eventTime 必须是带时区的 ISO-8601 时间'}) from exc
        event_time=parsed_event_time
    else:
        event_time=datetime.now(timezone.utc)
    allowed_events={'report','completed','started','paused','device_fault','device_recovered'}
    if event_type not in allowed_events: raise HTTPException(422,detail={'code':'EVENT_TYPE_INVALID','message':'eventType 不在协议允许范围内'})
    if db.execute(text('select 1 from t_mes_actual_execution where c_event_id=:event'), {'event': event_id}).scalar():
        raise HTTPException(409, detail={'code':'MES_EVENT_ID_CONFLICT','message':'eventId 已存在但幂等键不同'})
    resource_code=payload.get('resourceId') or payload.get('resourceCode')
    if resource_code and not db.execute(text('select 1 from t_res_base_resource where c_resource_id=:id or c_resource_code=:id'), {'id':resource_code}).scalar():
        raise HTTPException(422, detail={'code':'MES_RESOURCE_NOT_FOUND','message':'设备事件关联设备不存在'})
    if payload.get('taskId') and not db.execute(text('select 1 from t_aps_task_schedule_task where c_task_id=:id'), {'id':payload['taskId']}).scalar():
        raise HTTPException(422, detail={'code':'MES_TASK_NOT_FOUND','message':'设备事件关联任务不存在'})
    db.execute(text("insert into t_mes_actual_execution (c_event_id,c_task_id,c_order_id,c_order_process_id,c_event_type,d_event_time,c_equipment_status,j_event_data,c_idempotency_key) values (:event,:task,:order,:process,:type,:time,:status,cast(:data as jsonb),:key)"),{'event':event_id,'task':payload.get('taskId'),'order':payload.get('orderId'),'process':payload.get('orderProcessId'),'type':event_type,'time':event_time,'status':payload.get('equipmentStatus','fault'),'data':json.dumps(payload,ensure_ascii=False,default=str),'key':key}); db.commit(); return {'eventId':event_id,'duplicate':False,'status':'accepted'}


@router.post('/aps/risk-writeback')
def risk_writeback(payload: dict, db: Session = Depends(get_db), user=Depends(get_current_user)):
    batch=str(payload.get('batchId') or new_id('batch')); items=payload.get('items') or []; updated=0
    for item in items:
        risk_id=item.get('riskId') or item.get('cRiskId')
        if not risk_id: continue
        result=db.execute(text("update t_aps_risk_schedule_risk set c_risk_status=coalesce(:status,c_risk_status),c_owner_id=coalesce(:owner,c_owner_id),d_closed_time=case when :status='closed' then now() else d_closed_time end where c_risk_id=:id"), {'id':risk_id,'status':item.get('status'),'owner':item.get('ownerId') or item.get('owner')})
        updated += result.rowcount
    result={'batchId':batch,'status':'accepted','total':len(items),'updated':updated}; _log(db,'IF-APS-014','OUT',batch,{'count':result['total'],'payloadHash':_payload_hash(payload)},result); db.commit(); return result
