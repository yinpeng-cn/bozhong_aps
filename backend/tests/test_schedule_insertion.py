from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from httpx import Client, MockTransport, Response
from uuid import uuid4

from sqlalchemy import text

from app.api import scheduling
from app.api.adjustments import adjust_task
from app.api.integration import sync_orders
from app.api.pagination import PublicPage
from app.api.scheduling import adopt, adoption_preview, create_rolling_version, schedule
from app.schemas.api import AdoptRequest, RollingReplanRequest, RollingRequest, ScheduleRunRequest
from app.scheduling import engine
from app.scheduling.constraint_model import resolve_transition_minutes
from app.scheduling.rolling_work import rolling_capability_conflicts
from app.scheduling.solver_result import SolverResult
from app.scheduling.version_validation import validate_version
from app.services import mes_dispatch
from app.services.mes_execution import receive_mes_event


def test_changeover_uses_product_process_and_normalized_dimensions():
    cfg = {'changeMoldMinutes': 30, 'processPrepMinutes': 5}
    product = dict(product_id='P', process_code='bag', constraints=cfg)
    old = {**product, 'specification': '20×30cm'}
    equal = {**product, 'specification': '200*300mm'}
    different = {**product, 'specification': '200*310mm'}
    assert resolve_transition_minutes(None, old, equal)[0] == 0
    assert resolve_transition_minutes(None, old, different)[0] == 35
    assert resolve_transition_minutes(None, product, product)[0] == 5


def test_rolling_capacity_requires_configured_external_work_without_a_machine():
    rule = {'mode':'可委外','leadTimeDays':1,'capacityPerDay':600,'maxQty':600}
    task = {'c_order_id':'old','c_order_no':'old','c_order_process_id':'trim',
            'c_process_code':'1104','c_process_name':'切纸（切边）','_source_task_id':'source',
            '_constraints':{'outsourceRule':rule,'inhouseUnavailable':True},'_remaining':500}
    started = datetime(2026,12,30,tzinfo=timezone.utc)
    issue, = rolling_capability_conflicts(None, [task], [], started)
    assert '请先确认委外' in issue['message']
    rule['mode'] = '必须委外'
    assert rolling_capability_conflicts(None, [task], [], started) == []
    rule['mode'] = '可委外'
    rule['capacityPerDay'] = 400
    issue, = rolling_capability_conflicts(None, [task], [], started)
    assert issue['taskId'] == 'source' and '委外也不可用' in issue['message']


def assert_dispatched_while_running(db, monkeypatch, user, version, running_id, task_id, *, retry=False):
    scheduled, = scheduling.schedule_results(PublicPage(search=task_id), db, user)['tasks']
    assert scheduled['c_task_id'] == task_id and not scheduled.get('mesBlockReason')
    requests = []

    def respond(request):
        requests.append(request)
        rejected = request.method == 'GET' or (retry and len(requests) == 1)
        return Response(200, json={'items':[{'taskId':task_id, 'status':'rejected' if rejected else 'accepted'}]})

    monkeypatch.setattr(mes_dispatch.httpx, 'Client', lambda **kwargs: Client(transport=MockTransport(respond), **kwargs))
    monkeypatch.setattr(mes_dispatch, 'get_settings', lambda: SimpleNamespace(
        mes_base_url='https://mes.example.test', mes_status_url='', mes_api_token='', integration_timeout_seconds=2))
    # Share the test transaction so the reservation can see its uncommitted tasks.
    monkeypatch.setattr(mes_dispatch, '_reservation_engine', lambda bind: bind)

    outcome = mes_dispatch.push_mes({'scheduleVersionId':version, 'taskIds':[task_id]}, db, user)
    if retry:
        assert outcome['status'] == 'COMPENSATION_REQUIRED', outcome
        outcome = mes_dispatch.retry_mes_compensation(outcome['compensationId'], db, user)
        assert [req.method for req in requests] == ['POST', 'GET', 'POST']
        assert json.loads(requests[0].content) == json.loads(requests[-1].content)
    else:
        assert [req.method for req in requests] == ['POST']
    assert outcome['status'] == 'success' and outcome['success'] == 1, outcome
    sent, = json.loads(requests[-1].content)['tasks']
    assert sent['taskId'] == task_id and sent['operation'] == 'dispatch'
    assert sent['resourceId'] == scheduled['c_resource_id']
    assert datetime.fromisoformat(sent['startTime']) == scheduled['d_plan_start_time']
    assert datetime.fromisoformat(sent['endTime']) == scheduled['d_plan_end_time']
    states = dict(db.execute(text("""select c_task_id,c_task_status from t_aps_task_schedule_task
        where c_schedule_version_id=:version and c_task_id=any(:ids)"""),
        {'version':version, 'ids':[running_id, task_id]}).all())
    assert states == {running_id:'running', task_id:'dispatched'}


@pytest.mark.parametrize('state', ['planned', 'frozen', 'running', 'overdue_running', 'running_chain',
                                   'erp_completed', 'aps_completed', 'dispatched', 'same_due', 'pending_schedule',
                                   'blocked_joint', 'rolling_scope', 'deadline_risk', 'rolling_capability_changed', 'strict_readiness'])
def test_new_order_reflows_an_unstarted_formal_task_and_keeps_both_due_dates(db, monkeypatch, state):
    protected = state not in ('planned', 'dispatched', 'same_due', 'pending_schedule', 'blocked_joint')
    completed = state in ('erp_completed', 'aps_completed')
    key = 'insert-' + uuid4().hex[:12]
    old, new = key+'-old', key+'-new'
    user = {'sub':'user-admin'}
    start = datetime(2026, 12, 30, 0, tzinfo=timezone.utc)

    class ScheduleClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return start.astimezone(tz) if tz else start.replace(tzinfo=None)

    monkeypatch.setattr(engine, 'datetime', ScheduleClock)
    monkeypatch.setattr(scheduling, 'datetime', ScheduleClock)
    db.execute(text("update t_aps_version_schedule_version set c_schedule_status='archived' where c_schedule_status='formal'"))
    db.execute(text("""insert into t_mst_product_product(c_product_id,c_product_code,c_product_name,c_unit)
        values (:key,:key,:key,'件')"""), {'key':key})
    db.execute(text("""insert into t_mst_route_process_route(c_route_id,c_route_code,c_route_version,c_product_id)
        values (:key,:key,'V1',:key)"""), {'key':key})
    db.execute(text("""insert into t_res_base_resource
        (c_resource_id,c_resource_code,c_resource_name,c_workshop_code,c_timezone,j_capability_data)
        values (:key,:key,:key,'制袋车间','Asia/Shanghai',cast(:data as jsonb))"""),
        {'key':key, 'data':json.dumps({'processCodes':[key]})})
    db.execute(text("""insert into t_mst_route_process
        (c_process_id,c_route_id,c_process_code,c_process_name,n_sequence_no,n_standard_duration,j_process_constraints)
        values (:key,:key,:key,:key,1,120,cast(:data as jsonb))"""),
        {'key':key, 'data':json.dumps({'resourceCandidates':[key], 'resourceListRequired':True, 'toolingOptional':True,
                                     'processPrepMinutes':5})})
    if state == 'running_chain':
        db.execute(text("""insert into t_res_base_resource
            (c_resource_id,c_resource_code,c_resource_name,c_workshop_code,c_timezone,j_capability_data)
            values (:next,:next,:next,'制袋车间','Asia/Shanghai',cast(:data as jsonb))"""),
            {'next':key+'-next', 'data':json.dumps({'processCodes':[key+'-next']})})
        db.execute(text("""insert into t_mst_route_process
            (c_process_id,c_route_id,c_process_code,c_process_name,n_sequence_no,n_standard_duration,j_process_constraints)
            values (:next,:key,:next,:next,2,120,cast(:data as jsonb))"""),
            {'key':key, 'next':key+'-next', 'data':json.dumps({'resourceCandidates':[key+'-next'],
                                                            'resourceListRequired':True, 'toolingOptional':True})})
    for i in range(4):
        db.execute(text("""insert into t_res_calendar_work_calendar
            (c_calendar_id,c_workshop_code,d_calendar_date,j_work_periods,b_working_day,j_exception_data)
            values (:id,'制袋车间',:day,'[{"start":"09:00","end":"17:00"}]',true,'{"type":"special"}')
            on conflict(c_workshop_code,d_calendar_date) do update set j_work_periods=excluded.j_work_periods,
               b_working_day=true,j_exception_data=excluded.j_exception_data"""),
            {'id':key+str(i), 'day':start.date()+timedelta(days=i)})
    dues = {old:datetime(2027,1,10,tzinfo=timezone.utc), new:datetime(2027,1,1,tzinfo=timezone.utc)}
    if state == 'deadline_risk':
        dues[old] = start
    if state == 'same_due':
        dues[old] = dues[new]
    mate = key+'-mate'
    if state in ('rolling_capability_changed', 'strict_readiness'):
        dues[mate] = dues[old]
    for order, due in dues.items():
        db.execute(text("""insert into t_ord_base_production_order
            (c_order_id,c_order_no,c_order_line_no,c_customer_id,c_product_id,n_order_quantity,c_quantity_unit,
             d_customer_due_time,c_material_ready_status,c_order_status,b_locked,c_route_id,c_route_code,c_specification)
            values (:order,:order,'1','',:key,500,'件',:due,'READY','locked',true,:key,:key,'20*30cm')"""),
            {'order':order, 'key':key, 'due':due})

    order_ids = [old, new] if completed else [old]
    if state == 'rolling_capability_changed':
        order_ids.append(mate)
    first = schedule(ScheduleRunRequest(order_ids=order_ids), db, user)
    assert set(first['scheduledOrderIds']) == set(order_ids), first['conflicts']
    formal = first['scheduleVersionId']
    adopt(formal, AdoptRequest(expected_version=1), db, user)
    if state == 'deadline_risk':
        from app.api.risk import risks
        from app.scheduling.risks import persist_deadline_risks
        rolling = create_rolling_version(RollingRequest(schedule_version_id=formal), db, user)
        for version in (formal, rolling['scheduleVersionId']):
            persist_deadline_risks(db, version)
            entry, = [r for r in risks(db=db, user=user)['items'] if r['c_schedule_version_id'] == version]
            assert entry['c_reason_code'] == 'DUE_LATE' and entry['c_order_id'] == old
            assert entry['c_workshop_code'] == '制袋车间'
            end = db.scalar(text('select d_plan_end_time from t_aps_task_schedule_task where c_task_id=:id'),
                            {'id':entry['c_task_id']})
            assert datetime.fromisoformat(entry['j_impact_data']['plannedEnd']) == end > dues[old]
        assert db.scalar(text('select count(*) from t_aps_outsource_task where c_order_id=:id'), {'id':old}) == 0
        return
    if state == 'strict_readiness':
        db.execute(text("update t_ord_base_production_order set c_material_ready_status='SHORTAGE' where c_order_id=:id"),
                   {'id':mate})
        db.commit()
        order_ids = [new, mate]
        with pytest.raises(HTTPException) as rejected, db.begin_nested():
            schedule(ScheduleRunRequest(order_ids=order_ids,require_ready=True), db, user)
        assert rejected.value.detail['code'] == 'SCHEDULE_INPUT_NOT_READY'
        assert rejected.value.detail['orderIds'] == order_ids
        issue, = rejected.value.detail['conflicts']
        assert (issue['orderId'], issue['code']) == (mate, 'MATERIAL_NOT_READY')
        assert db.scalar(text("select c_order_status from t_ord_base_production_order where c_order_id=:id"), {'id':new}) == 'locked'
        result = schedule(ScheduleRunRequest(order_ids=[new],require_ready=True), db, user)
        assert result['scheduledOrderIds'] == [new]
        return
    if state == 'rolling_scope':
        proposal = schedule(ScheduleRunRequest(order_ids=[new]), db, user)
        assert proposal['scheduledOrderIds'] == [new]
        assert proposal['reflowOrderCount'] == 1
        preview = scheduling.replan_rolling(RollingReplanRequest(schedule_version_id=formal, preview=True), db, user)
        assert [group['orderNo'] for group in preview['orderGroups']] == [old]
        result = scheduling.replan_rolling(RollingReplanRequest(schedule_version_id=formal,
            selection_token=preview['selectionToken']), db, user)
        assert result['status'] == 'formal'
        assert {row['c_order_id'] for row in scheduling.tasks(result['scheduleVersionId'], db, user)['items']} == {old}
        return
    if state == 'rolling_capability_changed':
        old_task = db.scalar(text("""update t_aps_task_schedule_task set c_task_status='pending_schedule',
            c_resource_id=null,d_plan_start_time=null,d_plan_end_time=null
            where c_schedule_version_id=:version and c_order_id=:old returning c_task_id"""), {'version':formal,'old':old})
        initial = scheduling.replan_rolling(RollingReplanRequest(schedule_version_id=formal, preview=True), db, user)
        assert initial['readyTaskCount'] == 2
        changed = key+'-changed'
        db.execute(text("""insert into t_mst_route_process_route(c_route_id,c_route_code,c_route_version,c_product_id)
            values (:changed,:changed,'V1',:key)"""), {'key':key,'changed':changed})
        db.execute(text("""insert into t_mst_route_process
            (c_process_id,c_route_id,c_process_code,c_process_name,n_sequence_no,n_standard_duration,j_process_constraints)
            select :changed,:changed,:changed,'切纸（切边）',1,n_standard_duration,j_process_constraints
            from t_mst_route_process where c_process_id=:key"""), {'key':key,'changed':changed})
        db.execute(text("update t_ord_route_order_process set c_process_id=:changed where c_order_id=:old"),
                   {'old':old,'changed':changed})
        db.commit()

        def unexpected_solve(*args, **kwargs):
            pytest.fail('不可排的正式任务进入了求解')

        with monkeypatch.context() as patch_context:
            patch_context.setattr(engine.UnifiedCPSATSolver, 'solve', unexpected_solve)
            preview = scheduling.replan_rolling(RollingReplanRequest(schedule_version_id=formal, preview=True), db, user)
            assert (preview['readyTaskCount'], preview['blockedOrderCount']) == (1, 1)
            issue, = preview['conflicts']
            assert (issue['code'], issue['orderId'], issue['taskId'], issue['processCode']) == (
                'RESOURCE_CAPABILITY_MISMATCH', old, old_task, changed)
            with pytest.raises(HTTPException) as rejected:
                scheduling.replan_rolling(RollingReplanRequest(schedule_version_id=formal,
                    selection_token=initial['selectionToken']), db, user)
            assert rejected.value.detail['code'] == 'ROLLING_INPUT_NOT_READY'
            assert rejected.value.detail['conflicts'] == [issue]
            proposal = schedule(ScheduleRunRequest(order_ids=[new]), db, user)
            assert proposal['pendingOrderIds'] == [new] and proposal['taskCount'] == 0
            assert any(conflict['taskId'] == old_task for conflict in proposal['conflicts'])

        preview = scheduling.replan_rolling(RollingReplanRequest(schedule_version_id=formal, preview=True,
            excluded_order_ids=[old]), db, user)
        assert preview['readyTaskCount'] == 1 and not preview['conflicts']
        result = scheduling.replan_rolling(RollingReplanRequest(schedule_version_id=formal,
            selection_token=preview['selectionToken'], excluded_order_ids=[old]), db, user)
        formal = result['scheduleVersionId']
        carried = {row['c_order_id']:row for row in scheduling.tasks(formal, db, user)['items']}
        assert set(carried) == {old, mate}
        assert carried[old]['c_task_status'] == 'pending_schedule'
        assert not carried[old]['c_resource_id'] and not carried[old]['d_plan_start_time']
        assert carried[mate]['c_task_status'] == 'planned'

        db.execute(text("""update t_res_base_resource set j_capability_data=cast(:capability as jsonb)
            where c_resource_id=:key"""), {'key':key,
                'capability':json.dumps({'processCodes':[key], 'routeProcessAliases':{key:[changed]}})})
        preview = scheduling.replan_rolling(RollingReplanRequest(schedule_version_id=formal, preview=True), db, user)
        assert preview['readyTaskCount'] == 2 and not preview['conflicts']
        db.execute(text("update t_mst_route_process set n_standard_duration=0 where c_process_id=:id"), {'id':changed})
        db.execute(text("""update t_aps_task_schedule_task
            set j_schedule_details=j_schedule_details || jsonb_build_object('routeStandardMinutes',0,'processingMinutes',120)
            where c_schedule_version_id=:v and c_order_id=:old"""), {'v':formal,'old':old})
        preview = scheduling.replan_rolling(RollingReplanRequest(schedule_version_id=formal, preview=True), db, user)
        duration_issue, = preview['conflicts']
        assert (duration_issue['code'], duration_issue['orderId'], duration_issue['resourceId']) == (
            'ROUTE_DURATION_MISSING', old, key)
        db.execute(text("update t_mst_route_process set n_standard_duration=120 where c_process_id=:id"), {'id':changed})
        preview = scheduling.replan_rolling(RollingReplanRequest(schedule_version_id=formal, preview=True), db, user)
        assert preview['readyTaskCount'] == 2 and not preview['conflicts']
        return
    if completed:
        initial = {task['c_order_id']:task for task in scheduling.tasks(formal, db, user)['items']}
        released_start = initial[new]['d_plan_start_time']
        assert released_start < initial[old]['d_plan_start_time']
        if state == 'erp_completed':
            sync_orders({'batchId':key+'-finish', 'items':[{'orderId':new, 'statusOnly':True, 'businessStatus':'5',
                'sourceUpdateTime':datetime.now(timezone.utc).isoformat()}]}, db, user)
        else:
            # Older rows may keep the completed status without the ERP label.
            db.execute(text("update t_ord_base_production_order set c_order_status='completed' where c_order_id=:id"),
                       {'id':new})
            db.commit()

        assert [r['c_order_id'] for r in scheduling.rolling_comparison(formal, db, user)['items']] == [old]
        preview = scheduling.replan_rolling(RollingReplanRequest(schedule_version_id=formal, preview=True), db, user)
        assert (preview['affectedTaskCount'], preview['remainingQuantity']) == (1, 500)
        result = scheduling.replan_rolling(RollingReplanRequest(schedule_version_id=formal,
            selection_token=preview['selectionToken']), db, user)
        assert result['status'] == 'formal' and result['taskCount'] == 1 and result['inheritedTaskCount'] == 0
        order_id, new_start = db.execute(text("""select c_order_id,d_plan_start_time from t_aps_task_schedule_task
            where c_schedule_version_id=:id"""), {'id':result['scheduleVersionId']}).one()
        assert (order_id, new_start) == (old, released_start)
        assert {r['c_order_id'] for r in scheduling.tasks(formal, db, user, history=True)['items']} == {old, new}
        return
    if state == 'running_chain':
        initial = db.execute(text("""select t.* from t_aps_task_schedule_task t
            join t_ord_route_order_process op using(c_order_process_id)
            where c_schedule_version_id=:v order by op.n_sequence_no"""), {'v':formal}).mappings().all()
        active, following = initial
        db.execute(text("""update t_aps_task_schedule_task set c_task_status='running', b_frozen=true
            where c_task_id=:id"""), {'id':active['c_task_id']})
        db.commit()
        start = active['d_plan_start_time'] + timedelta(minutes=5)
        assert start < active['d_plan_end_time']

        manual = adjust_task(following['c_task_id'], {
            'planStartTime':(following['d_plan_start_time'] + timedelta(minutes=30)).isoformat(),
            'planEndTime':(following['d_plan_end_time'] + timedelta(minutes=30)).isoformat(),
        }, db, user)
        assert manual['valid'], manual['conflict']

        roll = create_rolling_version(RollingRequest(schedule_version_id=formal,task_ids=[following['c_task_id']]), db, user)
        proposed = roll['scheduleVersionId']
        locked, successor = db.execute(text("""select t.* from t_aps_task_schedule_task t
            join t_ord_route_order_process op using(c_order_process_id)
            where c_schedule_version_id=:v order by op.n_sequence_no"""), {'v':proposed}).mappings().all()
        for field in ('c_resource_id','d_plan_start_time','d_plan_end_time','n_plan_quantity'):
            assert locked[field] == active[field]
        assert locked['c_task_status'] == 'running'
        assert successor['d_plan_start_time'] >= locked['d_plan_end_time']
        assert adopt(proposed, AdoptRequest(expected_version=1), db, user)['status'] == 'formal'
        assert_dispatched_while_running(db, monkeypatch, user, proposed, locked['c_task_id'], successor['c_task_id'])
        return
    if protected:
        db.execute(text("update t_aps_task_schedule_task set b_frozen=true,c_task_status=:status where c_schedule_version_id=:v"),
                   {'v':formal, 'status':'running' if state in ('running', 'overdue_running') else 'planned'})
        db.commit()
    old_start, old_end = db.execute(text("""select d_plan_start_time,d_plan_end_time from t_aps_task_schedule_task
        where c_schedule_version_id=:v and c_order_id=:oid"""), {'v':formal, 'oid':old}).one()

    if state == 'pending_schedule':
        db.execute(text("""update t_aps_task_schedule_task set c_task_status='pending_schedule',
            c_resource_id=null,d_plan_start_time=null,d_plan_end_time=null where c_schedule_version_id=:v"""), {'v':formal})
        db.commit()

    if state == 'blocked_joint':
        attempts = []

        def refuse_joint_solve(solver, snapshot, policy):
            attempts.append({task.order_id for task in snapshot.tasks})
            return SolverResult('infeasible', conflicts=[{'code':'HARD_CONSTRAINT_INFEASIBLE','message':'联排失败'}])

        monkeypatch.setattr(engine.UnifiedCPSATSolver, 'solve', refuse_joint_solve)
        blocked = schedule(ScheduleRunRequest(order_ids=[new]), db, user)
        assert attempts == [{old, new}]
        assert blocked['taskCount'] == 0 and blocked['pendingOrderIds'] == [new]
        current = db.scalar(text("select c_schedule_version_id from t_aps_version_schedule_version where c_schedule_status='formal'"))
        assert current == formal
        return

    if state == 'dispatched':
        original_id = db.execute(text("""update t_aps_task_schedule_task set c_task_status='dispatched'
            where c_schedule_version_id=:v returning c_task_id"""), {'v':formal}).scalar_one()
        db.execute(text("""insert into t_int_mes_dispatch_task
            (c_schedule_version_id,c_task_id,c_first_batch_id,c_status) values(:v,:id,'first-push','success')"""),
            {'v':formal,'id':original_id})
        db.commit()
        pushes = []

        def accept_revision(request):
            body = json.loads(request.content)
            pushes.append(body)
            return Response(200, json={'items':[{'taskId':original_id,'status':'accepted'}]})

        monkeypatch.setattr(mes_dispatch.httpx, 'Client', lambda **kwargs: Client(transport=MockTransport(accept_revision), **kwargs))
        monkeypatch.setattr(mes_dispatch, 'get_settings', lambda: SimpleNamespace(mes_base_url='https://mes.example.test',
            mes_status_url='', mes_api_token='', integration_timeout_seconds=2))
        monkeypatch.setattr(mes_dispatch, '_reservation_engine', lambda bind: bind)

    if state == 'running':
        # A machine can begin production before the saved plan start.
        start = old_start - timedelta(minutes=5)
    if state == 'overdue_running':
        start = old_end + timedelta(minutes=5)
        waiting = schedule(ScheduleRunRequest(order_ids=[new]), db, user)
        assert not waiting['taskCount'] and waiting['pendingOrderIds'] == [new]
        assert waiting['conflicts'][0]['code'] == 'RESOURCE_WAITING_FOR_COMPLETION'
        unchanged = db.execute(text("""select c_task_status,d_plan_start_time,d_plan_end_time
            from t_aps_task_schedule_task where c_schedule_version_id=:v and c_order_id=:oid"""),
            {'v':formal, 'oid':old}).one()
        assert unchanged == ('running',old_start,old_end)
        db.execute(text("update t_aps_task_schedule_task set c_task_status='completed' where c_schedule_version_id=:v"),
                   {'v':formal})
        db.commit()

    inserted = schedule(ScheduleRunRequest(order_ids=[new]), db, user)
    assert inserted['scheduledOrderIds'] == [new], inserted['conflicts']
    assert inserted['reflowOrderCount'] == (0 if protected else 1)
    if state == 'same_due':
        assert adopt(inserted['scheduleVersionId'], AdoptRequest(expected_version=1), db, user)['status'] == 'formal'
        return
    assert inserted['adjustedOrderCount'] == inserted['adjustedTaskCount'] == (0 if protected else 1)
    proposed = inserted['scheduleVersionId']
    tasks = db.execute(text("""select c_task_id,c_order_id,d_plan_start_time,d_plan_end_time from t_aps_task_schedule_task
        where c_schedule_version_id=:v order by d_plan_start_time"""), {'v':proposed}).mappings().all()
    assert [task['c_order_id'] for task in tasks] == ([old, new] if protected else [new, old])
    assert tasks[0]['d_plan_start_time'] == old_start
    assert all(task['d_plan_end_time'] <= dues[task['c_order_id']] for task in tasks)
    assert adoption_preview(proposed, db, user)['changedTaskCount'] == (0 if protected else 1)
    validation = validate_version(db, proposed)
    assert validation['valid'], validation['errors']
    adoption = adopt(proposed, AdoptRequest(expected_version=1), db, user)
    assert adoption['status'] == 'formal'
    if state == 'dispatched':
        assert adoption['mesRevisionPush']['status'] == 'success', adoption
        body, = pushes
        sent, = body['tasks']
        revised = tasks[1]
        assert sent['taskId'] == original_id and sent['scheduleVersionId'] == proposed
        assert datetime.fromisoformat(sent['startTime']) == revised['d_plan_start_time']
        event = receive_mes_event({'eventType':'started','taskId':original_id,'scheduleVersionId':proposed,
            'batchId':body['batchId'],'eventTime':sent['startTime']}, db, user)
        assert db.scalar(text('select c_task_id from t_mes_actual_execution where c_event_id=:id'),
                         {'id':event['eventId']}) == revised['c_task_id']
    if state == 'running':
        assert tasks[1]['d_plan_start_time'] == tasks[0]['d_plan_end_time']
        running, following = scheduling.tasks(proposed, db, user)['items']
        assert following['n_setup_minutes'] == 0
        assert following['replanPreparation']['sameSequenceMinutes'] == 0
        setup_key = following['replanPreparation']['setupKey']
        assert setup_key and setup_key == running['replanPreparation']['setupKey']
        manual = adjust_task(following['c_task_id'], {
            'planStartTime':running['d_plan_end_time'].isoformat(),
            'planEndTime':following['d_plan_end_time'].isoformat(),
        }, db, user)
        assert manual['valid'], manual['conflict']
        assert_dispatched_while_running(db, monkeypatch, user, proposed, tasks[0]['c_task_id'], tasks[1]['c_task_id'], retry=True)


def test_same_product_process_and_size_stay_together_when_deliveries_fit(monkeypatch):
    from app.scheduling import unified_model
    from app.scheduling.constraint_model import ConstraintService
    from app.scheduling.planning_models import scenario_policy
    from app.scheduling.snapshot_builder import build_planning_snapshot

    started = datetime(2026,12,30,tzinfo=timezone.utc)
    monkeypatch.setattr(unified_model, 'device_bindings', lambda *args: {})
    monkeypatch.setattr(ConstraintService, 'calendar_blocks', lambda self, resource: [])
    monkeypatch.setattr(ConstraintService, 'unavailable_blocks', lambda self, resource: [])
    machine = {'c_resource_id':'machine', 'c_resource_code':'machine', 'c_workshop_code':'制袋车间',
               'j_capability_data':{'processCodes':['bag']}}
    tasks = [
        {'task_id':name, 'order_id':name, 'process_id':'bag', 'product_id':product, 'quantity':500,
         'duration_minutes':20, 'due_time':started + timedelta(minutes=due),
         'metadata':{'specification':spec, 'process_code':'bag', 'sequence':1,
                     'constraints':{'changeMoldMinutes':30, 'processPrepMinutes':5}}}
        for name, product, spec, due in (
            ('A1','A','20×30cm',200), ('B','B','20×30cm',240), ('A2','A','200*300mm',300))
    ]
    snapshot = build_planning_snapshot(tasks=tasks, resources=[machine], rule_version_id='test',
                                       data_baseline_id='test')
    result = unified_model.UnifiedCPSATSolver(None, started, 1440, workers=1, max_time_seconds=3).solve(
        snapshot, scenario_policy('primary'))
    sequence = sorted(result.tasks, key=lambda row:row['start'])
    assert [row['order_id'] for row in sequence] == ['A1', 'A2', 'B']
    assert sequence[1]['start'] == sequence[0]['end'] and sequence[1]['setup_minutes'] == 0
    assert sequence[2]['setup_minutes'] == 35


@pytest.mark.parametrize('scenario', ['primary', 'rolling'])
def test_successor_can_be_planned_from_running_tasks_scheduled_finish(monkeypatch, scenario):
    from app.scheduling import unified_model
    from app.scheduling.constraint_model import ConstraintService
    from app.scheduling.outsource_inputs import dispatch_blocks
    from app.scheduling.planning_models import scenario_policy
    from app.scheduling.snapshot_builder import build_planning_snapshot

    start = datetime(2026, 12, 30, tzinfo=timezone.utc)
    expected_finish = start + timedelta(hours=1)
    monkeypatch.setattr(unified_model, 'device_bindings', lambda *args: {})
    monkeypatch.setattr(unified_model, 'process_wait_minutes', lambda *args:30)
    monkeypatch.setattr(ConstraintService, 'calendar_blocks', lambda self, resource: [])
    monkeypatch.setattr(ConstraintService, 'unavailable_blocks', lambda self, resource: [])
    resources = [{'c_resource_id':rid,'c_resource_code':rid,'c_workshop_code':'制袋车间',
                  'j_capability_data':{'processCodes':[process]}}
                 for rid, process in (('first','print'),('next','pack'))]
    running = {'c_task_id':'first-step','c_order_id':'job','c_order_process_id':'print',
               'c_resource_id':'first','d_plan_start_time':start-timedelta(hours=2),
               'd_plan_end_time':expected_finish,'n_sequence_no':1,'c_task_status':'running'}
    following = {'task_id':'next-step','order_id':'job','process_id':'pack','product_id':'paper',
                 'quantity':500,'duration_minutes':20,'metadata':{'process_code':'pack','sequence':2}}
    snapshot = build_planning_snapshot(tasks=[following],resources=resources,formal_occupancy=[running],
                                       data_baseline_id='test',rule_version_id='test')
    plan = unified_model.UnifiedCPSATSolver(None,start,1440,max_time_seconds=2,workers=1).solve(
        snapshot,scenario_policy(scenario))
    scheduled, = plan.tasks
    assert scheduled['task_id'] == 'next-step' and scheduled['resource_id'] == 'next'
    assert scheduled['start'] == expected_finish + timedelta(minutes=30)
    assert running['d_plan_end_time'] == expected_finish and running['c_task_status'] == 'running'
    assert dispatch_blocks(None,[running, {'c_task_id':'next-step','c_order_id':'job','n_sequence_no':2,
                                          'c_resource_id':'next','c_task_status':'planned'}]) == {}
