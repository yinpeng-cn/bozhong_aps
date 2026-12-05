"""One transactional path for MES execution facts and equipment events."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json

from fastapi import HTTPException
from sqlalchemy import text

from app.services.dispatch_boundary import PENDING_SCHEDULE, is_plan_paused
from app.services.execution_completion import report_progress
from app.services.ids import new_id
from app.services.mes_dispatch import acknowledge_tasks, refresh_order_execution, resolve_mes_task_id

EXECUTION_EVENTS = {'started', 'report', 'completed', 'paused', 'scrap'}
DEVICE_EVENTS = {'device_fault', 'device_recovered'}
MAX_QUANTITY = Decimal('999999999999.999999')
QUANTITY_SCALE = Decimal('0.000001')


def _quantity(value, *, stored=False):
    code = 'MES_STORED_QUANTITY_INVALID' if stored else 'MES_QUANTITY_INVALID'
    message = '已有计划或报工数量异常，请核对原始数据' if stored else '报工数量必须是有限非负数字，最多6位小数且不超过数据库范围'
    try:
        if isinstance(value, bool):
            raise ValueError
        number = Decimal(str(value if value is not None else 0))
        if not number.is_finite() or number < 0 or number > MAX_QUANTITY:
            raise ValueError
        if number != number.quantize(QUANTITY_SCALE):
            raise ValueError
    except (InvalidOperation, ValueError, TypeError):
        raise HTTPException(409 if stored else 422, detail={'code': code, 'message': message}) from None
    return number


def report_quantity(payload):
    good = _quantity(payload.get('goodQuantity'))
    scrap = _quantity(payload.get('scrapQuantity'))
    report = _quantity(payload['reportQuantity']) if payload.get('reportQuantity') is not None else _quantity(good + scrap)
    if good + scrap > report:
        raise HTTPException(422, detail={'code': 'MES_QUANTITY_INVALID', 'message': '良品与废品数量之和不能超过报工数量'})
    return report


def _execution(db, payload, event_time, event_type, *, plan_report=False):
    task_id = payload.get('taskId')
    if not isinstance(task_id, str) or not task_id:
        raise HTTPException(422, detail={'code': 'TASK_ID_REQUIRED', 'message': '执行事实必须提供 taskId'})
    # Both ERP sync paths take this lock exclusively. Read the effective task
    # after it is acquired and keep the normal task/receipt update order.
    db.execute(text("select pg_advisory_xact_lock_shared(hashtext('aps:erp-order-lines'))"))
    task = db.execute(text('''select t.*,v.c_schedule_status,d.c_first_batch_id,
            active.c_task_id is not null as effective
        from t_aps_task_schedule_task t
        left join v_aps_effective_schedule_task active on active.c_task_id=t.c_task_id
        join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
        left join t_int_mes_dispatch_task d on d.c_schedule_version_id=t.c_schedule_version_id and d.c_task_id=t.c_task_id
        where t.c_task_id=:task for update of t'''), {'task': task_id}).mappings().first()
    if not task:
        raise HTTPException(422, detail={'code': 'MES_TASK_NOT_FOUND', 'message': 'taskId 不存在于 APS 任务事实'})
    if task['c_schedule_status'] not in {'formal', 'archived'}:
        raise HTTPException(409, detail={'code': 'MES_TASK_VERSION_INVALID', 'message': '候选任务不能接收生产执行实绩'})
    if task['c_task_status'] == 'cancelled':
        raise HTTPException(409, detail={'code': 'MES_TASK_CANCELLED', 'message': '已取消任务不能接收生产报工'})
    if not task['effective']:
        raise HTTPException(409, detail={'code': 'REPORT_PLAN_CHANGED', 'message': '订单列表已更新，本次未提交'})
    if is_plan_paused(task):
        raise HTTPException(409, detail={'code': 'PLAN_TASK_PAUSED', 'message': '任务已暂停，请恢复任务并完成重排后再报工'})
    if task['c_task_status'] == PENDING_SCHEDULE:
        raise HTTPException(409, detail={'code': 'PLAN_TASK_PENDING_SCHEDULE', 'message': '任务待排产，请生成滚动版本后再报工'})
    # A durable dispatch reservation is also valid while its receipt is pending:
    # MES can report execution before its delivery acknowledgement arrives.
    # Task state alone never proves that anything was sent to MES.
    if plan_report and task['c_schedule_status'] != 'formal' and (
            payload.get('source') == 'aps-quantity-report' or not task['c_first_batch_id']):
        raise HTTPException(409, detail={'code': 'REPORT_PLAN_CHANGED', 'message': '正式排产版本已变更，请刷新任务后报工'})
    if not plan_report and not task['c_first_batch_id']:
        raise HTTPException(409, detail={'code': 'MES_TASK_NOT_DISPATCHED', 'message': '任务没有正式下发记录，不能接收报工'})
    if task['c_schedule_status'] == 'archived' and db.execute(text("""select 1
        from t_aps_task_schedule_task t join t_aps_version_schedule_version v
        on v.c_schedule_version_id=t.c_schedule_version_id where v.c_schedule_status='formal'
        and t.c_order_id=:order and t.c_order_process_id=:process
        and t.j_schedule_details->'rollingSplit'->>'part'='reported'
        and (t.j_schedule_details->'executionSourceTaskIds') ? :task limit 1"""),
        {'task':task_id,'order':task['c_order_id'],'process':task['c_order_process_id']}).scalar():
        raise HTTPException(409, detail={'code':'MES_TASK_REMAINDER_REPLANNED',
            'message':'该任务已按报工数量结转，请将新增执行实绩关联当前正式计划的余量任务'})
    for field, column, code in (
        ('scheduleVersionId', 'c_schedule_version_id', 'MES_VERSION_MISMATCH'),
        ('orderId', 'c_order_id', 'MES_ORDER_MISMATCH'),
        ('orderProcessId', 'c_order_process_id', 'MES_PROCESS_MISMATCH'),
        ('resourceId', 'c_resource_id', 'MES_RESOURCE_MISMATCH'),
    ):
        if payload.get(field) and str(payload[field]) != str(task[column]):
            raise HTTPException(422, detail={'code': code, 'message': f'{field} 与 APS 任务不一致'})
    if payload.get('resourceCode'):
        actual = db.execute(text('select c_resource_code from t_res_base_resource where c_resource_id=:id'), {'id': task['c_resource_id']}).scalar()
        if str(payload['resourceCode']) != str(actual):
            raise HTTPException(422, detail={'code': 'MES_RESOURCE_MISMATCH', 'message': 'resourceCode 与 APS 任务不一致'})
    if payload.get('batchId') and not db.execute(text('''select 1 from t_int_mes_dispatch_task
        where c_task_id=:task and c_schedule_version_id=:version and (c_first_batch_id=:batch or c_last_batch_id=:batch)'''),
        {'task': task_id, 'version': task['c_schedule_version_id'], 'batch': payload['batchId']}).scalar():
        raise HTTPException(422, detail={'code': 'MES_BATCH_MISMATCH', 'message': 'batchId 与任务原下发批次不一致'})
    check_execution_time = not plan_report or payload.get('timeBasis') == 'reported'
    if check_execution_time and task['d_plan_start_time'] and event_time < task['d_plan_start_time']:
        raise HTTPException(422, detail={'code': 'MES_EVENT_BEFORE_TASK_START', 'message': 'eventTime 不能早于任务计划开始时间'})
    report = report_quantity(payload)
    planned = _quantity(task['n_plan_quantity'], stored=True)
    if planned <= 0:
        raise HTTPException(409, detail={'code': 'MES_STORED_QUANTITY_INVALID', 'message': '任务计划数量必须大于0'})
    if event_type == 'scrap':
        current = db.execute(text('''select coalesce(sum(n_report_quantity),0) from t_mes_actual_execution
            where c_task_id=:task and c_event_type in ('report','completed','scrap')'''), {'task': task_id}).scalar_one()
        if current + report > planned:
            raise HTTPException(422, detail={'code': 'MES_QUANTITY_EXCEEDS_PLAN', 'message': '累计报工数量超过计划数量'})
    if task['c_task_status'] == 'completed' and event_type not in {'completed','report'}:
        raise HTTPException(409, detail={'code': 'MES_TASK_ALREADY_COMPLETED', 'message': '已完成任务禁止继续普通报工或变更执行状态'})
    if event_type == 'completed' and db.execute(text("select 1 from t_mes_actual_execution where c_task_id=:task and c_event_type='completed' limit 1"), {'task': task_id}).scalar():
        raise HTTPException(409, detail={'code': 'MES_COMPLETION_DUPLICATE', 'message': '同一任务不允许重复完成事件'})
    return task, report if event_type in {'report', 'completed', 'scrap'} else Decimal(0)


def receive_mes_event(payload, db, user, *, device_defaults=False, plan_report=False):
    """Validate, append and advance states; the route commits the transaction."""
    event_type = str(payload.get('eventType') or ('device_fault' if device_defaults else ''))
    if event_type not in EXECUTION_EVENTS | DEVICE_EVENTS:
        raise HTTPException(422, detail={'code': 'EVENT_TYPE_INVALID', 'message': 'eventType 必须属于协议定义枚举'})
    raw_time = payload.get('eventTime')
    if not raw_time and ((device_defaults and event_type in DEVICE_EVENTS) or (plan_report and event_type == 'report')):
        event_time = datetime.now(timezone.utc)
    elif not raw_time:
        raise HTTPException(422, detail={'code': 'EVENT_TIME_REQUIRED', 'message': 'eventTime 不能为空'})
    else:
        try:
            event_time = datetime.fromisoformat(str(raw_time).replace('Z', '+00:00'))
            if event_time.tzinfo is None or event_time.utcoffset() is None:
                raise ValueError
        except (TypeError, ValueError):
            raise HTTPException(422, detail={'code': 'EVENT_TIME_INVALID', 'message': 'eventTime 必须是带时区的 ISO-8601 时间'}) from None
    event_id = str(payload.get('eventId') or new_id('mes'))
    key = str(payload.get('idempotencyKey') or payload.get('eventId') or event_id)
    if len(event_id) > 128 or len(key) > 255:
        raise HTTPException(422, detail={'code': 'MES_EVENT_ID_INVALID', 'message': '事件编号或幂等键超过允许长度'})
    # Shared across both routes, before checking uniqueness or taking task locks.
    for lock in sorted({f'aps:mes-event:{key}', f'aps:mes-event-id:{event_id}'}):
        db.execute(text('select pg_advisory_xact_lock(hashtext(:key))'), {'key': lock})
    existing = db.execute(text('select c_event_id,j_event_data from t_mes_actual_execution where c_idempotency_key=:key'), {'key': key}).mappings().first()
    if existing:
        old = existing['j_event_data']
        if old != payload:
            raise HTTPException(409, detail={'code': 'MES_IDEMPOTENCY_PAYLOAD_CONFLICT', 'message': '同一幂等键对应的事件内容发生变化'})
        return {'eventId': existing['c_event_id'], 'duplicate': True}
    if db.execute(text('select 1 from t_mes_actual_execution where c_event_id=:event'), {'event': event_id}).scalar():
        raise HTTPException(409, detail={'code': 'MES_EVENT_ID_CONFLICT', 'message': 'eventId 已存在但幂等键不同'})
    task = None
    report = Decimal(0)
    equipment_status = None
    if event_type in EXECUTION_EVENTS:
        incoming = payload
        if not plan_report:
            task_id = resolve_mes_task_id(db,payload.get('taskId'),payload.get('scheduleVersionId'),payload.get('batchId'))
            if task_id != payload.get('taskId'):
                incoming = {**payload,'taskId':task_id}
        task, report = _execution(db, incoming, event_time, event_type, plan_report=plan_report)
    else:
        resource = payload.get('resourceId') or payload.get('resourceCode')
        if not resource:
            raise HTTPException(422, detail={'code': 'MES_RESOURCE_REQUIRED', 'message': '设备故障或恢复事件必须指定设备'})
        if not db.execute(text('select 1 from t_res_base_resource where c_resource_id=:id or c_resource_code=:id'), {'id': resource}).scalar():
            raise HTTPException(422, detail={'code': 'MES_RESOURCE_NOT_FOUND', 'message': '设备事件关联设备不存在'})
        if payload.get('taskId') and not db.execute(text('select 1 from t_aps_task_schedule_task where c_task_id=:id'), {'id': payload['taskId']}).scalar():
            raise HTTPException(422, detail={'code': 'MES_TASK_NOT_FOUND', 'message': '设备事件关联任务不存在'})
        equipment_status = 'recovered' if event_type == 'device_recovered' else 'fault'
        if payload.get('equipmentStatus') not in (None, equipment_status, '恢复' if equipment_status == 'recovered' else '故障'):
            raise HTTPException(422, detail={'code': 'MES_EQUIPMENT_STATUS_MISMATCH', 'message': '设备状态与故障或恢复事件类型不一致'})
    try:
        data = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        raise HTTPException(422, detail={'code': 'MES_EVENT_PAYLOAD_INVALID', 'message': '事件数据必须是有效 JSON，不能包含非有限数字'}) from None
    db.execute(text('''insert into t_mes_actual_execution
        (c_event_id,c_task_id,c_order_id,c_order_process_id,c_event_type,n_report_quantity,d_event_time,c_equipment_status,j_event_data,c_idempotency_key)
        values (:event,:task,:order,:process,:type,:qty,:time,:status,cast(:data as jsonb),:key)'''),
        {'event': event_id, 'task': task['c_task_id'] if task else payload.get('taskId'),
         'order': task['c_order_id'] if task else payload.get('orderId'),
         'process': task['c_order_process_id'] if task else payload.get('orderProcessId'),
         'type': event_type, 'qty': report, 'time': event_time, 'status': equipment_status, 'data': data, 'key': key})
    completion = {}
    if task:
        if event_type in {'started', 'report', 'completed', 'scrap', 'paused'}:
            state = 'paused' if event_type == 'paused' else 'running'
            allowed = ['running', 'in_progress', 'dispatched'] if state == 'paused' else ['planned', 'ready', 'dispatched', 'paused', 'in_progress']
            db.execute(text('''update t_aps_task_schedule_task set c_task_status=:state,b_frozen=true,
                c_freeze_reason=case when not b_frozen and c_freeze_reason is null then 'MES执行锁' else c_freeze_reason end,
                j_schedule_details=case when b_frozen and c_freeze_reason is null and c_task_status not in ('running','in_progress')
                    then j_schedule_details || jsonb_build_object('independentFreeze',true) else j_schedule_details end,
                n_expected_version=n_expected_version+1,d_update_time=now()
                where c_task_id=:task and c_task_status=any(:allowed)'''), {'task': task['c_task_id'], 'state': state, 'allowed': allowed})
        if event_type in {'report', 'completed'}:
            completion = report_progress(db, task['c_task_id'])
        if plan_report:
            db.execute(text('''insert into t_aud_log_operation_log
                (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status)
                values (:log,:user,'PLAN_QUANTITY_REPORT','task',:task,cast(:data as jsonb),'success')'''),
                {'log': new_id('audit'), 'user': user['sub'], 'task': task['c_task_id'],
                 'data': json.dumps({'eventId': event_id, 'orderId': task['c_order_id'],
                                     'scheduleVersionId': task['c_schedule_version_id'], 'quantity': str(report),
                                     'source': payload.get('source')})})
        if not plan_report or (task['c_first_batch_id'] and payload.get('source') == 'mes-report-openapi'):
            acknowledge_tasks(db, task['c_schedule_version_id'], [task['c_task_id']])
        else:
            refresh_order_execution(db, task['c_schedule_version_id'], [task['c_order_id']])
    return {'eventId': event_id, 'duplicate': False, 'status': 'accepted', **completion}
