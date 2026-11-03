"""Opt-in PostgreSQL + real CP-SAT checks, in an empty private schema only."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import pytest
from sqlalchemy import text
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_customer_grade_policy import grade_db
from app.api import master, tooling
from app.db.session import get_db
from app.security import get_current_user
from app.services.workshop_binding import process_workshops
from app.scheduling.snapshot_builder import build_planning_snapshot
from app.scheduling.planning_models import scenario_policy
from app.scheduling.unified_model import UnifiedCPSATSolver
from app.scheduling.constraint_model import ConstraintService

START=datetime(2098,1,6,0,0,tzinfo=timezone.utc)  # Shanghai 08:00
ROOT=Path(__file__).parents[2]

@pytest.fixture
def workshop_db(grade_db):
    db=grade_db
    db.execute(text((ROOT/'backend/sql/037_process_workshop_binding.sql').read_text()))
    db.execute(text((ROOT/'backend/sql/038_process_workshop_defaults.sql').read_text()))
    for code,name in [('A1','印刷'),('J','压痕'),('0082','制袋'),('I','待确认')]:
        db.execute(text('insert into t_mst_local_process(c_process_id,c_process_code,c_process_name) values(:code,:code,:name)'),{'code':code,'name':name})
    for shop,code in [('印刷车间','A1'),('机械车间','J'),('制袋车间','0082')]:
        db.execute(text('''insert into t_res_base_resource(c_resource_id,c_resource_code,c_resource_name,c_workshop_code,c_resource_status,j_capability_data)
            values(:id,:id,:id,:shop,'available',cast(:cap as jsonb))'''),{'id':'R-'+code,'shop':shop,'cap':json.dumps({'processCodes':[code]})})
        db.execute(text('''insert into t_res_calendar_work_calendar(c_calendar_id,c_workshop_code,d_calendar_date,j_work_periods,b_working_day)
            values(:id,:shop,:day,cast(:periods as jsonb),true)'''),{'id':code,'shop':shop,'day':START.astimezone(__import__('zoneinfo').ZoneInfo('Asia/Shanghai')).date(),'periods':json.dumps([{'start':'08:00','end':'17:00'}])})
    db.commit()
    return db

@pytest.fixture
def client(workshop_db):
    app=FastAPI();app.include_router(master.router);app.include_router(tooling.router)
    app.dependency_overrides[get_db]=lambda:workshop_db
    app.dependency_overrides[get_current_user]=lambda:{'sub':'workshop-test'}
    for route in app.routes:
        for dep in getattr(getattr(route,'dependant',None),'dependencies',[]):
            if getattr(dep.call,'__name__','')=='dependency':app.dependency_overrides[dep.call]=lambda:{'sub':'workshop-test'}
    with TestClient(app) as c:yield c
    app.dependency_overrides.clear()


def task(code, index=0, constraints=None, order='O'):
    return {'task_id':f'{order}-{index}','order_id':order,'process_id':code,'product_id':'P','quantity':1,'remaining_quantity':1,'duration_minutes':60,
            'metadata':{'process_code':code,'sequence':index+1,'constraints':constraints or {}}}


def solve(db,tasks,mode='primary',mapping=None):
    snapshot=build_planning_snapshot(data_baseline_id='test',rule_version_id='test',tasks=tasks,
        process_workshops=process_workshops(db) if mapping is None else mapping)
    result=UnifiedCPSATSolver(db,START,540,max_time_seconds=3,workers=1).solve(snapshot,scenario_policy(mode))
    return result

@pytest.mark.parametrize('mode',['primary','rolling','promise'])
def test_order_flows_print_mechanical_bag_in_sequence(workshop_db,mode):
    result=solve(workshop_db,[task(c,i) for i,c in enumerate(['A1','J','0082'])],mode)
    assert result.status=='optimal',result.conflicts
    rows=sorted(result.tasks,key=lambda r:r['start'])
    assert [r['workshop_code'] for r in rows]==['印刷车间','机械车间','制袋车间']
    assert [r['resource_id'] for r in rows]==['R-A1','R-J','R-0082']
    assert all(a['end']<=b['start'] for a,b in zip(rows,rows[1:]))

@pytest.mark.parametrize('mode',['primary','rolling','promise'])
def test_process_without_default_can_schedule(workshop_db,mode):
    db=workshop_db
    db.execute(text("""insert into t_res_base_resource(c_resource_id,c_resource_code,c_resource_name,c_workshop_code,c_resource_status,j_capability_data)
        values('R-I','R-I','无默认车间设备','印刷车间','available',cast(:cap as jsonb))"""),{'cap':json.dumps({'processCodes':['I']})})
    result=solve(db,[task('A1'),task('I',1)],mode)
    assert result.status=='optimal',result.conflicts
    assert {r['workshop_code'] for r in result.tasks}=={'印刷车间'}


def test_empty_capability_cannot_fallback(workshop_db):
    db=workshop_db
    db.execute(text("update t_res_base_resource set j_capability_data='{}' where c_resource_id in ('R-A1','R-J')"))
    result=solve(db,[task('A1',constraints={'resourceIds':['R-A1','R-J']})])
    assert result.status=='infeasible'
    assert any(c['code']=='RESOURCE_CAPABILITY_MISMATCH' for c in result.conflicts)


def test_process_default_does_not_constrain_snapshot(workshop_db):
    db=workshop_db
    snapshot=build_planning_snapshot(data_baseline_id='test',rule_version_id='test',tasks=[task('A1')],process_workshops={'A1':'机械车间'})
    assert snapshot.tasks[0].metadata['default_workshop_code']=='机械车间'
    assert 'workshopCode' not in snapshot.tasks[0].metadata.get('constraints',{})
    db.execute(text("update t_mst_process_workshop set c_workshop_code='制袋车间' where c_process_code='A1'"))
    result=UnifiedCPSATSolver(db,START,540,max_time_seconds=3,workers=1).solve(snapshot,scenario_policy('primary'))
    assert result.status=='optimal' and result.tasks[0]['workshop_code']=='印刷车间'


def test_missing_calendar_returns_reason(workshop_db):
    workshop_db.execute(text("delete from t_res_calendar_work_calendar where c_workshop_code='印刷车间'"))
    result=solve(workshop_db,[task('A1')])
    assert result.status=='infeasible'
    assert any(c['code']=='WORKSHOP_CALENDAR_UNAVAILABLE' for c in result.conflicts)


def test_device_api_accepts_independent_workshop_and_process(client):
    base={'resourceCode':'NEW','resourceName':'新增设备','capability':{'process':['印刷']}}
    assert client.post('/aps/resources',json=base).json()['detail']['code']=='WORKSHOP_REQUIRED'
    assert client.post('/aps/resources',json={**base,'workshopCode':'机械车间'}).status_code==200
    row=next(r for r in client.get('/aps/resources').json()['items'] if r['c_resource_code']=='NEW')
    assert row['j_capability_data']['processCodes']==['A1']
    assert client.put('/aps/resources/NEW',json={'workshopCode':'制袋车间'}).status_code==200
    row=next(r for r in client.get('/aps/resources').json()['items'] if r['c_resource_code']=='NEW')
    assert row['j_capability_data']['processCodes']==['A1'] and row['workshopBindingStatus']=='active'
    assert client.post('/aps/resources/NEW/process-bindings',json={'processCode':'J'}).status_code==200
    for _ in range(2):
        r=client.post('/aps/resources/NEW/process-bindings',json={'processCode':'A1'})
        assert r.status_code==200,r.text
        bid=client.get('/aps/resources/NEW/process-bindings').json()['items'][0]['c_binding_id']
        assert client.delete('/aps/resources/process-bindings/'+bid).status_code==200


def test_mapping_edit_and_pending_are_persisted(client):
    assert client.put('/aps/process-workshops/I',json={'workshopCode':'机械车间'}).status_code==200
    row=next(x for x in client.get('/aps/process-workshops').json()['items'] if x['c_process_code']=='I')
    assert row['c_workshop_code']=='机械车间' and row['c_status']=='active'
    assert client.put('/aps/process-workshops/I',json={'workshopCode':None}).json()['status']=='pending'
    assert client.put('/aps/process-workshops/I',json={'workshopCode':'待配置'}).status_code==422


def create_tool(client,**extra):
    payload={'code':'TOOL','name':'测试工装','workshop':'印刷车间','processes':['A1'],'total':1,'available':1,**extra}
    r=client.post('/aps/tooling',json=payload);assert r.status_code==200,r.text
    return r.json()['id']


def test_tool_scope_and_instances_follow_master(client,workshop_db):
    tid=create_tool(client)
    instances=client.get(f'/aps/tooling/{tid}/instances').json()['items']
    assert len(instances)==1 and instances[0]['j_process_codes']==['A1']
    iid=instances[0]['c_tool_instance_id']
    assert client.put('/aps/tooling/instances/'+iid,json={'workshop':'机械车间'}).status_code==422
    assert client.put(f'/aps/tooling/{tid}',json={'workshop':'机械车间','processes':['J']}).status_code==200
    row=client.get(f'/aps/tooling/{tid}/instances').json()['items'][0]
    assert row['c_tool_instance_id']==iid and row['c_workshop_code']=='机械车间' and row['j_process_codes']==['J']
    result=solve(workshop_db,[task('A1',constraints={'toolIds':[tid]})])
    assert result.status=='infeasible' and any(c['code']=='TOOLING_UNAVAILABLE' for c in result.conflicts)

@pytest.mark.parametrize('mode',['primary','rolling','promise'])
def test_shared_single_instance_is_mutually_exclusive_across_workshops(client,workshop_db,mode):
    tid=create_tool(client,workshop='全厂共享',processes=['A1','J'],extra={'allowedWorkshops':['印刷车间','机械车间']})
    result=solve(workshop_db,[task('A1',constraints={'toolIds':[tid]},order='PRINT'),task('J',constraints={'toolIds':[tid]},order='MECH')],mode)
    assert result.status=='optimal',result.conflicts
    a,b=sorted(result.tasks,key=lambda r:r['start'])
    assert a['tool_instance_ids']==b['tool_instance_ids'] and a['tool_instance_ids']
    assert a['end']<=b['setup_start']


def test_shared_scope_must_be_explicit(client):
    r=client.post('/aps/tooling',json={'code':'SH','name':'共享','workshop':'全厂共享','processes':['A1'],'total':1})
    assert r.status_code==422 and r.json()['detail']['code']=='SHARED_WORKSHOP_SCOPE_REQUIRED'


def test_instance_device_restriction_is_enforced(client,workshop_db):
    tid=create_tool(client)
    iid=client.get(f'/aps/tooling/{tid}/instances').json()['items'][0]['c_tool_instance_id']
    assert client.put('/aps/tooling/instances/'+iid,json={'resourceCode':'R-J'}).status_code==422
    # Same workshop but a device with no matching capability also cannot make
    # the instance available on another device during CP-SAT selection.
    workshop_db.execute(text("update t_mst_tooling_instance set c_resource_code='NONEXISTENT' where c_tool_instance_id=:id"),{'id':iid})
    assert solve(workshop_db,[task('A1',constraints={'toolIds':[tid]})]).status=='infeasible'


def test_manual_adjustment_candidates_ignore_process_defaults(workshop_db):
    db=workshop_db
    db.execute(text("update t_res_base_resource set c_workshop_code='机械车间' where c_resource_id='R-A1'"))
    service=ConstraintService(db,START,540)
    assert [r['c_resource_id'] for r in service.candidate_resources({'process_code':'A1','constraints':{}},'P')]==['R-A1']
    assert service.candidate_resources({'process_code':'I','constraints':{}},'P')==[]


def test_master_cannot_leave_pinned_instance_in_wrong_workshop(client):
    tid=create_tool(client)
    iid=client.get(f'/aps/tooling/{tid}/instances').json()['items'][0]['c_tool_instance_id']
    assert client.put('/aps/tooling/instances/'+iid,json={'resourceCode':'R-A1'}).status_code==200
    r=client.put('/aps/tooling/'+tid,json={'workshop':'机械车间','processes':['J']})
    assert r.status_code==422 and r.json()['detail']['code']=='TOOL_INSTANCE_RESOURCE_MISMATCH'


def test_device_scope_and_bindings_update_in_one_transaction(client):
    r=client.put('/aps/resources/R-A1',json={'workshopCode':'机械车间','capability':{'processCodes':['J']}})
    assert r.status_code==200,r.text
    bindings=client.get('/aps/resources/R-A1/process-bindings').json()['items']
    assert [r['c_process_code'] for r in bindings]==['J']
    row=next(r for r in client.get('/aps/resources').json()['items'] if r['c_resource_id']=='R-A1')
    assert row['c_workshop_code']=='机械车间' and row['j_capability_data']['processCodes']==['J']
    assert client.put('/aps/resources/R-A1',json={'workshopCode':'','capability':{'processCodes':['A1']}}).status_code==422
    assert [r['c_process_code'] for r in client.get('/aps/resources/R-A1/process-bindings').json()['items']]==['J']


@pytest.mark.parametrize('mode',['primary','rolling','promise'])
def test_device_moved_to_other_workshop_keeps_capability_and_uses_its_calendar(client,workshop_db,mode):
    r=client.put('/aps/resources/R-A1',json={'workshopCode':'机械车间'})
    assert r.status_code==200,r.text
    workshop_db.execute(text("update t_res_calendar_work_calendar set j_work_periods=cast(:periods as jsonb) where c_workshop_code='机械车间'"),
                        {'periods':json.dumps([{'start':'10:00','end':'14:00'}])})
    result=solve(workshop_db,[task('A1')],mode)
    assert result.status=='optimal',result.conflicts
    assert result.tasks[0]['resource_id']=='R-A1' and result.tasks[0]['workshop_code']=='机械车间'
    assert result.tasks[0]['start']==START+timedelta(minutes=120)
    assert client.get('/aps/resources/R-A1/process-bindings').json()['items'][0]['c_process_code']=='A1'


@pytest.mark.parametrize('mode',['primary','rolling','promise'])
def test_same_process_on_multiple_workshops_can_select_nondefault_device(client,workshop_db,mode):
    assert client.post('/aps/resources',json={'resourceCode':'R-BAG','resourceName':'制袋车间的印刷机','workshopCode':'制袋车间','capability':{'processCodes':['A1']}}).status_code==200
    result=solve(workshop_db,[task('A1',constraints={'resourceIds':['R-BAG']})],mode)
    assert result.status=='optimal',result.conflicts
    assert result.tasks[0]['resource_id']=='R-BAG' and result.tasks[0]['workshop_code']=='制袋车间'


@pytest.mark.parametrize('requirement',[{'toolIds':['PLACEHOLDER']},{'toolGroups':[{'mode':'OR','tools':['PLACEHOLDER']}]}])
def test_tool_selection_follows_actual_device_workshop(client,workshop_db,requirement):
    tid=create_tool(client,workshop='机械车间',processes=['A1'])
    assert client.post('/aps/resources',json={'resourceCode':'R-OTHER','resourceName':'另一车间同能力设备','workshopCode':'机械车间','capability':{'processCodes':['A1']}}).status_code==200
    # The tool is usable only on the mechanical-workshop candidate, even though
    # A1's suggested workshop is printing and R-A1 is also a capable candidate.
    requirement=json.loads(json.dumps(requirement).replace('PLACEHOLDER',tid))
    result=solve(workshop_db,[task('A1',constraints=requirement)])
    assert result.status=='optimal',result.conflicts
    assert result.tasks[0]['resource_id']=='R-OTHER' and result.tasks[0]['workshop_code']=='机械车间'
    assert result.tasks[0]['tool_instance_ids']


def test_custom_workshop_is_user_owned_and_appears_in_choices(client,workshop_db):
    assert client.put('/aps/resources/R-A1',json={'workshopCode':'客户自定车间'}).status_code==200
    assert '客户自定车间' in client.get('/aps/resources').json()['workshops']
    assert client.put('/aps/process-workshops/A1',json={'workshopCode':'客户自定车间'}).status_code==200
    # Missing capacity must still be reported, never fabricate the new shop's calendar.
    result=solve(workshop_db,[task('A1')])
    assert result.status=='infeasible' and any(c['code']=='WORKSHOP_CALENDAR_UNAVAILABLE' for c in result.conflicts)


def test_legacy_snapshot_default_is_not_reinstated(workshop_db):
    row=task('A1');row['metadata'].update(workshop_code='机械车间',workshop_binding_status='active')
    row['metadata']['constraints']['workshopCode']='机械车间'
    result=solve(workshop_db,[row])
    assert result.status=='optimal' and result.tasks[0]['workshop_code']=='印刷车间'


def test_hot_stamping_machine_in_bag_workshop_is_schedulable(client,workshop_db):
    assert client.post('/aps/processes',json={'processCode':'1081','processName':'烫金'}).status_code==200
    assert client.post('/aps/resources',json={'resourceCode':'STAMP','resourceName':'用户放在制袋车间的烫金机','workshopCode':'制袋车间','capability':{'processCodes':['1081']}}).status_code==200
    result=solve(workshop_db,[task('1081')])
    assert result.status=='optimal',result.conflicts
    assert result.tasks[0]['resource_id']=='STAMP' and result.tasks[0]['workshop_code']=='制袋车间'
    assert process_workshops(workshop_db)['1081']=='机械车间'


@pytest.mark.parametrize('workshop',['制袋车间','客户自定车间'])
def test_simulated_defaults_script_preserves_customer_workshop(workshop_db,workshop):
    import importlib.util
    spec=importlib.util.spec_from_file_location('sim_workshop_defaults',ROOT/'backend/tools/apply_sim_workshop_binding.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    db=workshop_db
    db.execute(text("update t_res_base_resource set c_workshop_code=:shop,j_capability_data=cast(:cap as jsonb) where c_resource_id='R-A1'"),
               {'shop':workshop,'cap':json.dumps({'sourceSystem':'APS_SIM','simulated':True,'processCodes':['A1']})})
    module.apply(db,START.date())
    assert db.execute(text("select c_workshop_code from t_res_base_resource where c_resource_id='R-A1'")).scalar_one()==workshop
    again=module.apply(db,START.date())
    assert again['calendar_days_created']==0
    assert db.execute(text("select c_workshop_code from t_res_base_resource where c_resource_id='R-A1'")).scalar_one()==workshop
