"""Use independently started MES work as a handoff to APS scheduling."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, InvalidOperation
import json
from hashlib import sha256
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import text

from app.security import has_permission
from app.services.duration import duration_for_quantity
from app.services.ids import new_id
from app.services.order_schedule_state import PREVIEWED_ORDER_SQL
from app.services.order_window import order_window_sql
from .configuration_diagnostics import process_target
from .outsource_inputs import device_times, process_policy


INTAKE_ACTION = 'MES_REPORT_SCHEDULE_INTAKE'
MES_ORDER_REPORTS = """
    select i.c_source_key,i.j_report,i.b_conflict,i.b_present,i.c_event_id,i.c_task_id,
        o.c_order_id,o.c_order_no,o.c_product_id,o.c_customer_id,o.c_order_line_no,
        o.b_locked,o.c_order_status,o.b_source_excluded,o.n_order_quantity,
        o.j_route_snapshot->>'erpBusinessStatus' as erp_status,
        count(*) over(partition by i.c_source_key) as line_matches
    from t_int_mes_report_inbox i join t_ord_base_production_order o
      on o.c_erp_source_header=i.j_report->>'manufactureOrderId'
     and o.c_order_no=i.j_report->>'manufactureOrderCode'
     and o.c_product_id=i.j_report->>'itemCode'
     and (nullif(i.j_report->>'saleOrderCode','') is null or o.c_sales_order_no=i.j_report->>'saleOrderCode'
          or (i.j_report->>'saleOrderCode'='现货' and nullif(o.c_sales_order_no,'') is null))
"""
TERMINAL = ('已完工','完工','已结案','结案','已结算','结算')
INTAKE_APPROVAL = """exists (select 1 from t_aud_log_operation_log a
    where a.c_business_type='production_order' and a.c_business_id=m.c_order_id
      and a.c_action_code=:intake_action and a.c_result_status='success')"""


def _report_quantity(report):
    try:
        qty = Decimal(str(report.get('qty')))
        return qty if qty.is_finite() and qty > 0 else Decimal(0)
    except InvalidOperation:
        return Decimal(0)


def intake_candidates(db, user_id, order_ids=None):
    from app.api.orders import _order_scope_allowed

    if not all(has_permission(db, user_id, permission) for permission in ('SCHEDULE_RUN', 'ORDER_LOCK')):
        return []
    rows = db.execute(text(f"""
        with matched as ({MES_ORDER_REPORTS} where i.b_present and not i.b_conflict and i.c_event_id is null)
        select m.* from matched m join t_ord_base_production_order o using(c_order_id)
        where m.line_matches=1 and (not :selected or m.c_order_id=any(:ids))
          and not m.b_source_excluded and m.n_order_quantity>=500
          and m.c_order_status in ('pending_schedule','locked','scheduling') and {order_window_sql('o')}
          and coalesce(m.erp_status,'')<>all(:terminal) and not ({PREVIEWED_ORDER_SQL})
          and (:selected or not m.b_locked or not ({INTAKE_APPROVAL}))
          and not exists (
              select 1 from v_aps_effective_schedule_task t
              join t_aps_version_schedule_version v using(c_schedule_version_id)
              where t.c_order_id=m.c_order_id and (v.c_schedule_status='formal' or v.d_adopted_time is not null)
          )
        order by m.c_order_no,m.c_product_id,m.c_order_id
    """), {'selected':order_ids is not None,'ids':order_ids or [],'terminal':list(TERMINAL),
            'intake_action':INTAKE_ACTION}).mappings()
    result = {}
    for row in rows:
        if not _report_quantity(row['j_report']):
            continue
        oid = row['c_order_id']
        if oid not in result:
            if not (_order_scope_allowed(db, user_id, row)
                    and _order_scope_allowed(db, user_id, row, permission_code='SCHEDULE_RUN', action='write')
                    and _order_scope_allowed(db, user_id, row, permission_code='ORDER_LOCK', action='write')):
                continue
            result[oid] = {'orderId':oid,'orderNo':row['c_order_no'],'productId':row['c_product_id'],
                           'orderLine':row['c_order_line_no'],'reportCount':0}
        result[oid]['reportCount'] += 1
    return list(result.values())


def confirm_mes_intake(db, user_id, order_ids):
    order_ids = list(dict.fromkeys(order_ids))
    db.execute(text("select pg_advisory_xact_lock_shared(hashtext('aps:erp-order-lines'))"))
    db.execute(text("select 1 from t_ord_base_production_order where c_order_id=any(:ids) order by c_order_id for update"),
               {'ids':order_ids}).all()
    eligible = {item['orderId']:item for item in intake_candidates(db, user_id, order_ids)}
    if set(eligible) != set(order_ids):
        raise HTTPException(409, detail={'code':'MES_INTAKE_CHANGED',
            'message':'报工或订单状态已变化，请重新核对未排产订单'})
    approvals = approved_mes_reports(db, order_ids)
    db.execute(text("""update t_ord_base_production_order set b_locked=true,
        c_order_status=case when c_order_status='pending_schedule' then 'locked' else c_order_status end,
        n_expected_version=n_expected_version+1,d_update_time=now()
        where c_order_id=any(:ids) and not b_locked"""), {'ids':order_ids})
    for oid in order_ids:
        if oid in approvals:
            continue
        db.execute(text("""insert into t_aud_log_operation_log
            (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status)
            values(:log,:user,:action,'production_order',:order,cast(:detail as jsonb),'success')"""),
            {'log':new_id('audit'),'user':user_id,'action':INTAKE_ACTION,'order':oid,
             'detail':json.dumps(eligible[oid], ensure_ascii=False)})
    return {'orderIds':order_ids}


def approved_mes_reports(db, order_ids):
    """The confirmation is order-level; re-read the current raw vouchers on each run."""
    approved = set(db.execute(text("""select distinct c_business_id from t_aud_log_operation_log
        where c_business_type='production_order' and c_business_id=any(:ids)
          and c_action_code=:action and c_result_status='success'"""),
        {'ids':list(order_ids),'action':INTAKE_ACTION}).scalars())
    if not approved:
        return {}
    matched = db.execute(text(f"""with matched as ({MES_ORDER_REPORTS} where i.b_present
        or (i.c_event_id is not null and i.c_task_id is null))
        select * from matched where c_order_id=any(:ids) order by c_source_key"""),
        {'ids':sorted(approved)}).mappings()
    reports = {oid:[] for oid in approved}
    for row in matched:
        if _report_quantity(row['j_report']):
            reports[row['c_order_id']].append({
                'key':row['c_source_key'], 'report':row['j_report'],
                'blocked':row['line_matches']!=1 or row['b_conflict'],
                # A taskless receipt records the very same MES fact. Keep it in
                # the handoff exactly once, including after a full source refresh.
                'booked':bool(row['c_event_id'] and row['c_task_id']),
            })
    return reports


def mes_reports_fingerprint(reports):
    return {oid:sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            for oid,rows in sorted(reports.items())}


def mes_handoff(order, processes, policy, reports, started, diagnostics):
    """Estimate the current MES operation without creating a dispatchable task."""
    quantities = defaultdict(Decimal)
    source_keys = []
    today = started.astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat()
    for item in reports:
        report = item['report']
        if report.get('voucherDate') and report['voucherDate'] > today:
            continue
        if item['blocked']:
            return None, [{'code':'MES_PROGRESS_CONFLICT','message':'MES 报工有冲突或对应多条工单明细，请先核对'}]
        if not item['booked']:
            quantities[report.get('processCode')] += _report_quantity(report)
            source_keys.append(item['key'])
    if not quantities:
        return None, [{'code':'MES_PROGRESS_UNAVAILABLE','message':'找不到可用于排产的 MES 报工，请先核对报工明细'}]
    by_code = defaultdict(list)
    for step in processes:
        by_code[step['c_process_code']].append(step)
    if any(len(by_code[code]) != 1 for code in quantities):
        return None, [{'code':'MES_PROGRESS_ROUTE_MISMATCH','message':'报工工序不能唯一对应当前工艺路线，请先核对',
                        'targets':[process_target({},'structure')]}]
    current = max((by_code[code][0] for code in quantities), key=lambda step:step['n_sequence_no'])
    code, name, number = current['c_process_code'], current['c_process_name'], current['n_sequence_no']
    context = {'processId':current['c_process_id'],'processCode':code,'processName':name}
    if current.get('plan_quantity_issue'):
        return None, [{**context,'code':'OPERATION_QUANTITY_UNRESOLVED','message':current['plan_quantity_issue']}]
    planned = Decimal(str(current['n_planned_quantity'] or order['n_order_quantity']))
    actual = quantities[code]
    remaining = max(Decimal(0), planned-actual)
    progress = {
        **context,'sequence':number,'actualQuantity':float(actual),'remainingQuantity':float(remaining),
        'sourceKeys':source_keys,
        'completedBefore':[step['c_process_name'] for step in processes if step['n_sequence_no']<number],
        'estimatedAt':started.isoformat(),'estimatedFinishAt':started.isoformat(),'remainingMinutes':0,
    }
    if not any(step['n_sequence_no']>number for step in processes):
        return progress, [{**context,'code':'MES_NO_DOWNSTREAM','message':'MES 已报工到末道工序，当前工单没有后续工序可排'}]
    if not remaining:
        return progress, []

    saved = current.get('saved_route') or {}
    standard = saved.get('routeStandardMinutes') or current['n_standard_duration']
    constraints,_ = process_policy(policy, name, code, current.get('j_process_constraints'), saved)
    minutes = duration_for_quantity(standard, constraints, remaining, planned)
    times,_ = device_times(diagnostics.bindings.get(code, []), float(remaining), constraints)
    operation = {'process_code':code,'process_name':name,'specification':order.get('c_specification'),'constraints':constraints}
    resources = diagnostics.capacity.production_candidates(operation, order['c_product_id'], diagnostics.available)
    duration = max((times.get(resource['c_resource_id']) or minutes for resource in resources), default=minutes)
    if not duration:
        issues,_ = diagnostics.process_issues(current, order, constraints, standard)
        return progress, [issue for issue in issues if issue.get('required', True)] or [{
            **context,'code':'ROUTE_DURATION_MISSING','message':'无法估算 MES 在制工序余量，请维护工时或节拍',
            'targets':[process_target(context,'takt')]}]
    # Work is already running in MES; assume it continues from now. APS
    # calendars still constrain every successor placed by the solver.
    progress.update(estimatedFinishAt=(started+timedelta(minutes=duration)).isoformat(),remainingMinutes=duration)
    return progress, []
