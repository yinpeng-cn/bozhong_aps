from app.services.order_quantity import below_minimum_order_quantity
from app.services.dispatch_boundary import DISPATCH_FACT
from app.services.workshop_binding import process_workshops
from datetime import datetime, timezone, timedelta
from math import ceil
import json
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.security import get_current_user, require_permission, get_scope_types
from app.services.ids import new_id
from app.services.customer_grade import current_customer_grade
from app.api.orders import _active_route_code, _material_readiness_for_product
from app.scheduling.constraint_model import ConstraintService
from app.scheduling.outsource_inputs import effective_order_steps, load_order_policies, process_policy, committed_parts, device_bindings, device_changeovers, device_times, outside_allowed, RECEIVED
from app.services.duration import duration_for_quantity
from app.scheduling.snapshot_builder import build_planning_snapshot
from app.scheduling.planning_models import scenario_policy
from app.services.material_status import purchase_readiness
from app.scheduling.unified_model import UnifiedCPSATSolver

router=APIRouter(prefix='/aps/evaluations',tags=['evaluation'])


def _assert_order_scope(db: Session, user: dict, permission_code: str, order_id: str) -> None:
    grants = get_scope_types(db, user['sub'], permission_code, 'write')
    scopes = {str(item.get('c_scope_type') or 'all') for item in grants}
    if scopes & {'all', 'business'}:
        return
    if 'self' in scopes and db.execute(text('''select 1 from t_ord_order_business_owner
        where c_order_id=:order and c_user_id=:user and b_enabled=true limit 1'''), {'order': order_id, 'user': user['sub']}).scalar():
        return
    raise HTTPException(403, detail={'code': 'DATA_SCOPE_DENIED', 'message': '当前用户无权访问该订单'})


def _evaluation_conclusion(*, finish, due, material_status, base_reasons=None):
    """Apply one precedence order to every promise result."""
    reasons = list(base_reasons or [])
    if finish is None:
        reasons.append({'code': 'CAPACITY_UNAVAILABLE', 'message': '当前约束下没有可行完工时间'})
        return 'UNAVAILABLE', None, reasons
    if material_status not in ('READY', 'EXPECTED', '齐套', '已齐套'):
        reasons.append({'code': 'MATERIAL_NOT_READY', 'message': '物料未齐套，预计到料后开始'})
        return 'CONDITIONAL', finish, reasons
    if due is not None and finish > due:
        reasons.append({'code': 'DUE_RISK', 'message': '预计完工超过客户交期'})
        return 'DELAY', finish, reasons
    return 'ON_TIME', finish, reasons

def _finite_capacity_trial(db, process_rows, earliest, product_id=None, *, specification=None, customer_grade='C', urgent=False, due=None, quantity=1):
    """Run the promise scenario through the shared CP-SAT model service."""
    if not process_rows:
        return None, None, [{'code': 'ROUTE_MISSING', 'message': '改善方案缺少工艺路线'}]
    service = ConstraintService(db, earliest, 10080)
    resources = [dict(row) for row in service.resources(require_workshop=True)]
    formal_occupancy = db.execute(text(f"""select t.*,op.n_sequence_no,o.c_product_id,o.c_specification,
        p.c_process_code,p.c_process_name,p.j_process_constraints,dispatch.c_status as dispatch_status
        from v_aps_effective_schedule_task t
        join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
        left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
        left join t_ord_base_production_order o on o.c_order_id=t.c_order_id
        left join t_mst_route_process p on p.c_process_id=op.c_process_id
        left join lateral ({DISPATCH_FACT}) dispatch on t.c_task_status='paused'
        where v.c_schedule_status='formal' and ((t.j_schedule_details->>'processingMode'='outsource' and
              (t.d_plan_end_time at time zone 'Asia/Shanghai')::date >= (cast(:start as timestamptz) at time zone 'Asia/Shanghai')::date)
            or t.d_plan_end_time>:start or t.c_task_id in (select distinct on (ft.c_resource_id) ft.c_task_id from v_aps_effective_schedule_task ft join t_aps_version_schedule_version fv on fv.c_schedule_version_id=ft.c_schedule_version_id where fv.c_schedule_status='formal' and ft.d_plan_end_time<=:start
                and ft.c_task_status <> 'cancelled' and (ft.c_task_status <> 'paused' or ft.b_frozen)
                order by ft.c_resource_id,ft.d_plan_end_time desc)) """),
        {'start': earliest, 'until': earliest + timedelta(minutes=10080)}).mappings().all()
    tasks = []
    bindings = device_bindings(db, {row.get('c_process_code') for row in process_rows})
    for index, row in enumerate(process_rows):
        constraints = row.get('j_process_constraints') or row.get('constraints') or {}
        if isinstance(constraints, str):
            try:
                constraints = json.loads(constraints)
            except json.JSONDecodeError:
                constraints = {}
        part_qty = float(row.get('partQuantity', quantity))
        process_bindings = bindings.get(row.get('c_process_code'), [])
        durations, setups = device_times(process_bindings, part_qty, constraints)
        duration = duration_for_quantity(row.get('n_standard_duration'), constraints, part_qty, quantity)
        if not duration and durations:
            constraints = {**constraints, 'taktResources':list(durations)}
        if not duration and not durations:
            if not outside_allowed(constraints):
                return None, None, [{'code':'ROUTE_DURATION_MISSING','message':f"工序 {row.get('c_process_name') or row.get('c_process_code')} 缺少标准工时"}]
            constraints = {**constraints, 'inhouseUnavailable': True}
        tasks.append({
            'task_id': f'eval-{index}',
            'order_id': 'evaluation',
            'process_id': str(row.get('c_process_code') or index),
            'product_id': product_id,
            'quantity': part_qty,
            'remaining_quantity': part_qty,
            'due_time': due,
            'earliest_start': row.get('releaseAt'),
            'duration_minutes': max(1, duration or min(durations.values(),default=1)),
            'metadata': {
                'process_code': row.get('c_process_code'),
                'process_name': row.get('c_process_name'),
                'route_handoff_at': row.get('routeHandoffAt'),
                'specification': specification,
                'constraints': constraints, 'resource_duration_minutes': durations,
                'resource_setup_minutes': setups,
                'resource_changeover_minutes': device_changeovers(process_bindings),
                'customer_grade': customer_grade,
                'urgent': bool(urgent),
                'sequence': row.get('n_sequence_no') or index + 1,
            },
        })
    snapshot = build_planning_snapshot(
        process_workshops=process_workshops(db),
        data_baseline_id='promise-runtime',
        rule_version_id='promise-runtime',
        tasks=tasks,
        resources=resources,
        formal_occupancy=formal_occupancy,
    )
    result = UnifiedCPSATSolver(db, earliest, 10080, max_time_seconds=10, workers=4).solve(snapshot, scenario_policy('promise'))
    if result.status not in ('optimal', 'feasible', 'timeout_with_solution'):
        return None, None, result.conflicts or [{'code': 'CAPACITY_INFEASIBLE', 'message': '当前正式计划占用下无可行设备时间窗'}]
    finish = max((item['end'] for item in result.tasks), default=None)
    external = [{'processCode': row['process_id'], 'quantity':row['quantity'],
                 'start':row['start'].isoformat(),'expectedReturn':row['end'].isoformat()}
                for row in result.tasks if row.get('processing_mode')=='outsource']
    return earliest, finish, [{'outsourceOperations':external, 'code': 'CP_SAT_TRIAL', 'message': '已通过统一 CP-SAT 模型执行工序链、设备互斥、工装和正式版本占用试排', 'solverStatus': result.status, 'snapshotId': result.input_snapshot_id}]

@router.post('/{order_id}/run')
def evaluate(order_id: str, db: Session=Depends(get_db), user=Depends(require_permission('EVALUATION_USE'))):
    _assert_order_scope(db, user, 'EVALUATION_USE', order_id)
    order=db.execute(text('select * from t_ord_base_production_order where c_order_id=:id'),{'id':order_id}).mappings().first()
    if not order: raise HTTPException(404,detail={'code':'ORDER_NOT_FOUND','message':'订单不存在'})
    if below_minimum_order_quantity(order['n_order_quantity']):
        raise HTTPException(422,detail={'code':'ORDER_QUANTITY_BELOW_MINIMUM','message':'订单数量小于500，不参与排程评估'})
    order=dict(order)
    order['c_customer_grade_snapshot']=current_customer_grade(db,order.get('c_customer_id'),order.get('c_customer_grade_snapshot'))
    evaluation_id=new_id('eval'); now=datetime.now(timezone.utc)
    route_code=order.get('c_route_code') or _active_route_code(order['c_product_id'], db)
    if order['j_purchase_materials'] is not None:
        readiness = purchase_readiness(order['j_purchase_materials'])
        if not order['b_material_exception_active']:
            order['c_material_ready_status'] = readiness['status']
            arrival = readiness['expectedArrivalTime']
            order['d_expected_arrival_time'] = datetime.fromisoformat(arrival) if arrival else None
    else:
        readiness = _material_readiness_for_product(order['c_product_id'], float(order['n_order_quantity'] or 0), db, route_code)
    policy = load_order_policies(db, [order_id]).get(order_id) or {}
    process_rows = effective_order_steps(db, order_id, policy)
    if not process_rows:
        raise HTTPException(422, detail={'code':'ROUTE_DURATION_MISSING','message':'工艺路线或标准节拍不完整，无法进行承诺评估'})
    quantity = float(order['n_order_quantity'])
    trial_processes = []
    release_at = None
    route_handoff_at = None
    for sequence,row in enumerate(process_rows,1):
        saved = row.get('saved_route') or {}
        constraints, fact = process_policy(policy, row['c_process_name'], row['c_process_code'], row['j_process_constraints'], saved)
        for qty,part_constraints in committed_parts(quantity,constraints,fact):
            trial_processes.append({**row,'n_standard_duration':saved.get('routeStandardMinutes', row['n_standard_duration']),
                                    'j_process_constraints':part_constraints,'partQuantity':qty,
                                    'n_sequence_no':sequence,'releaseAt':release_at,'routeHandoffAt':route_handoff_at})
        route_handoff_at = None
        if fact and fact['status'] in RECEIVED and fact['returnedAt']:
            route_handoff_at = fact['returnedAt']
            release_at = max(release_at,fact['returnedAt']) if release_at else fact['returnedAt']
    process_rows = trial_processes
    minutes=sum(float(row['n_standard_duration'] or 0) for row in process_rows)
    baseline_end=db.execute(text("select max(d_plan_end_time) from v_aps_effective_schedule_task t join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id where v.c_schedule_status='formal'")).scalar()
    start=now  # The solver reserves each formal resource independently.
    manual_arrival=order.get('d_expected_arrival_time')
    if manual_arrival:
        start=max(start, manual_arrival if manual_arrival.tzinfo else manual_arrival.replace(tzinfo=timezone.utc))
    elif readiness.get('arrivalDate'):
        try: start=max(start, datetime.fromisoformat(str(readiness['arrivalDate'])+'T08:00:00+00:00'))
        except ValueError: pass
    trial_start,trial_finish,trial_reasons=_finite_capacity_trial(db, process_rows, start, order['c_product_id'], specification=order.get('c_specification'), customer_grade=order['c_customer_grade_snapshot'], urgent=order.get('b_urgent',False), due=order['d_customer_due_time'], quantity=quantity)
    finish=trial_finish
    status='valid'
    active_rule=db.execute(text("select c_rule_version_id from t_cfg_rule_schedule_rule_version where c_rule_status='published' order by d_published_time desc nulls last limit 1")).scalar()
    rule_version=active_rule or 'rule-default'
    reasons=[{'code':'ROUTE_DURATION','message':f'按数据库工艺路线标准节拍计算 {minutes:g} 分钟'}, *trial_reasons]
    conclusion, finish, reasons = _evaluation_conclusion(
        finish=finish,
        due=order['d_customer_due_time'],
        material_status=order['c_material_ready_status'],
        base_reasons=reasons,
    )
    if conclusion == 'CONDITIONAL':
        reasons[-1].update({'arrivalDate':manual_arrival or readiness.get('arrivalDate'),'details':readiness.get('items',[])})
    input_snapshot={**dict(order), 'outsourceRulesIncluded':True, 'routeVariant':policy.get('variant'), 'effectiveRouteId':policy.get('effectiveRoute'), 'routeCode':route_code, 'processes':[dict(x) for x in process_rows], 'materialReadiness':{**readiness,'arrivalDate':manual_arrival or readiness.get('arrivalDate')}, 'baselineEnd':baseline_end}
    db.execute(text("insert into t_aps_eval_promise_evaluation (c_evaluation_id,c_order_id,c_created_by,c_evaluation_status,c_conclusion_code,c_rule_version_id,c_data_baseline_id,d_earliest_start_time,d_estimated_finish_time,n_delay_days,j_reason_summary,j_input_snapshot) values (:id,:order,:created_by,:status,:conclusion,:rule,:base,:start,:finish,:delay,cast(:reasons as jsonb),cast(:snapshot as jsonb))"),{'id':evaluation_id,'order':order_id,'created_by':user['sub'],'status':status,'conclusion':conclusion,'rule':rule_version,'base':new_id('baseline'),'start':start,'finish':finish,'delay':max(0,(finish-order['d_customer_due_time']).total_seconds()/86400) if finish and order['d_customer_due_time'] else 0,'reasons':json.dumps({'items':reasons}, ensure_ascii=False, default=str),'snapshot':json.dumps(input_snapshot, ensure_ascii=False, default=str)})
    db.commit(); return {'evaluationId':evaluation_id,'orderId':order_id,'conclusion':conclusion,'estimatedFinishTime':finish,'reasons':reasons}

@router.get('')
def list_evaluations(db: Session=Depends(get_db), user=Depends(require_permission('EVALUATION_VIEW', action='read'))):
    grants = get_scope_types(db, user['sub'], 'EVALUATION_VIEW', 'read')
    scopes = {str(item.get('c_scope_type') or 'all') for item in grants}
    if 'self' in scopes and not (scopes & {'all', 'business'}):
        rows = db.execute(text('select * from t_aps_eval_promise_evaluation where c_created_by=:user order by d_create_time desc'), {'user': user['sub']}).mappings().all()
    elif scopes & {'all', 'business'}:
        rows=db.execute(text('select * from t_aps_eval_promise_evaluation order by d_create_time desc')).mappings().all()
    else:
        rows=[]
    return {'items':[dict(x) for x in rows]}

@router.post('/{evaluation_id}/archive')
def archive_evaluation(evaluation_id: str, payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('EVALUATION_PARAM_MANAGE'))):
    row=db.execute(text('select c_evaluation_id,c_order_id from t_aps_eval_promise_evaluation where c_evaluation_id=:id'), {'id':evaluation_id}).mappings().first()
    if not row: raise HTTPException(404, detail={'code':'EVALUATION_NOT_FOUND','message':'评估记录不存在'})
    _assert_order_scope(db, user, 'EVALUATION_PARAM_MANAGE', row['c_order_id'])
    db.execute(text('update t_aps_eval_promise_evaluation set c_archive_status=:status,c_linked_order=:linked,c_close_reason=:reason,d_update_time=now() where c_evaluation_id=:id'), {'id':evaluation_id,'status':payload.get('status'),'linked':payload.get('linkedOrder'),'reason':payload.get('closeReason')})
    db.commit(); return {'evaluationId':evaluation_id,'status':'archived'}

@router.post('/{evaluation_id}/scenarios')
def evaluate_scenarios(evaluation_id: str, payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('EVALUATION_USE'))):
    """基于原始评估快照试算改善方案，并为每个方案保留独立结果快照。"""
    source=db.execute(text('select * from t_aps_eval_promise_evaluation where c_evaluation_id=:id'), {'id':evaluation_id}).mappings().first()
    if not source: raise HTTPException(404, detail={'code':'EVALUATION_NOT_FOUND','message':'评估记录不存在'})
    _assert_order_scope(db, user, 'EVALUATION_USE', source['c_order_id'])
    options=payload.get('scenarios') or [{'code':'WAIT_MATERIAL','label':'等待到料'}, {'code':'OVERTIME','label':'增加加班'}, {'code':'OUTSOURCE','label':'委外生产'}]
    snapshot=source['j_input_snapshot'] if isinstance(source['j_input_snapshot'],dict) else {}
    due=snapshot.get('d_customer_due_time') or snapshot.get('customerDueTime')
    material = snapshot.get('materialReadiness') or {}
    scenario_material_status = snapshot.get('c_material_ready_status') if material.get('source') == 'K3_PUR_REQUISITION' else 'READY'
    results=[]
    for option in options:
        code=str(option.get('code') or option.get('scenarioCode') or 'CUSTOM').upper()
        raw_processes=snapshot.get('processes') or []
        # Scenario evaluation must never invent capacity by multiplying the
        # standard duration.  Overtime and outsourcing are feasible only when
        # corresponding database resources/calendars exist; otherwise the
        # common finite-capacity model returns unavailable.
        trial_rows = [dict(row) for row in raw_processes]
        if not snapshot.get('outsourceRulesIncluded') and not any(outside_allowed(row.get('j_process_constraints') or {}) for row in trial_rows):
            # Evaluations created before outsourcing was stored in snapshots.
            policy = load_order_policies(db, [source['c_order_id']]).get(source['c_order_id'])
            for row in trial_rows:
                constraints, _ = process_policy(policy, row.get('c_process_name'), row.get('c_process_code'), row.get('j_process_constraints'))
                row['j_process_constraints'] = constraints
        earliest=source['d_earliest_start_time'] or datetime.now(timezone.utc)
        if code=='WAIT_MATERIAL':
            arrival=material.get('arrivalDate')
            if arrival:
                try:
                    value = str(arrival)
                    if len(value) == 10:
                        value += 'T08:00:00+00:00'
                    parsed = datetime.fromisoformat(value)
                    if parsed.tzinfo is not None:
                        earliest = max(earliest, parsed)
                except ValueError: pass
        _,trial_finish,trial_reasons=_finite_capacity_trial(db,trial_rows,earliest,snapshot.get('c_product_id'),specification=snapshot.get('c_specification'),customer_grade=current_customer_grade(db,snapshot.get('c_customer_id'),snapshot.get('c_customer_grade_snapshot')),urgent=snapshot.get('b_urgent',False), due=due, quantity=float(snapshot.get('n_order_quantity') or 1)) if trial_rows else (None,None,[{'code':'ROUTE_MISSING','message':'改善方案缺少工艺路线'}])
        if code == 'OUTSOURCE' and not any(outside_allowed(row.get('j_process_constraints') or {}) for row in trial_rows):
            trial_finish = None
            trial_reasons = [{'code':'OUTSOURCE_ROUTE_UNAVAILABLE','message':'当前工艺没有已配置的委外路径'}]
        finish=trial_finish
        due_time = None
        if due:
            try:
                due_time = datetime.fromisoformat(str(due).replace('Z','+00:00'))
            except ValueError:
                due_time = None
        conclusion, finish, trial_reasons = _evaluation_conclusion(
            finish=finish,
            due=due_time,
            material_status=scenario_material_status,
            base_reasons=trial_reasons,
        )
        new_eval=new_id('eval')
        db.execute(text("insert into t_aps_eval_promise_evaluation (c_evaluation_id,c_order_id,c_created_by,c_evaluation_status,c_conclusion_code,c_rule_version_id,c_data_baseline_id,d_earliest_start_time,d_estimated_finish_time,n_delay_days,j_reason_summary,j_input_snapshot) values (:id,:order,:created_by,'valid',:conclusion,:rule,:base,:start,:finish,0,cast(:reason as jsonb),cast(:snapshot as jsonb))"), {'id':new_eval,'order':source['c_order_id'],'created_by':user['sub'],'conclusion':conclusion,'rule':source['c_rule_version_id'],'base':new_id('baseline'),'start':earliest,'finish':finish,'reason':json.dumps({'scenarioCode':code,'label':option.get('label'),'parentEvaluationId':evaluation_id,'trialReasons':trial_reasons},ensure_ascii=False),'snapshot':json.dumps({'parentEvaluationId':evaluation_id,'scenario':option,'source':snapshot},ensure_ascii=False,default=str)})
        results.append({'evaluationId':new_eval,'scenarioCode':code,'estimatedFinishTime':finish,'conclusion':conclusion})
    db.commit(); return {'parentEvaluationId':evaluation_id,'items':results}
