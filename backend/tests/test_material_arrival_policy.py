"""Forced material release requires a durable, solver-enforced arrival time."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import json
import subprocess

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api import orders, scheduling, evaluations
from app.db.session import get_db
from app.security import get_current_user
from app.scheduling.engine import run_schedule
from test_customer_grade_policy import grade_db
from test_working_clock import solver, task, solve

ROOT=Path(__file__).parents[2]
USER={'sub':'arrival-test'}
SH=ZoneInfo('Asia/Shanghai')


@pytest.fixture
def arrival_db(grade_db):
    db=grade_db
    db.execute(text("insert into t_mst_customer_customer(c_customer_id,c_customer_code,c_customer_name) values('C','C','客户')"))
    db.execute(text("insert into t_mst_product_product(c_product_id,c_product_code,c_product_name,c_unit,j_bom_data) values('P','P','产品','件',cast(:bom as jsonb))"),{'bom':json.dumps({'items':[{'materialId':'M','requiredQuantity':1}]})})
    db.execute(text("insert into t_mst_material_inventory(c_material_id,c_material_code,c_material_name,n_available_quantity) values('M','M','缺料',0)"))
    db.execute(text("insert into t_mst_route_process_route(c_route_id,c_route_code,c_route_version,c_product_id,c_route_status) values('RT','RT','1','P','active')"))
    db.execute(text("insert into t_mst_route_process(c_process_id,c_route_id,c_process_code,c_process_name,n_sequence_no,b_required,n_standard_duration,j_process_constraints) values('PR','RT','PRINT','印刷',1,true,30,'{}')"))
    db.execute(text("insert into t_mst_process_workshop(c_process_code,c_workshop_code,c_status) values('PRINT','印刷车间','active')"))
    db.execute(text("insert into t_ord_base_production_order(c_order_id,c_order_no,c_customer_id,c_product_id,n_order_quantity,c_quantity_unit,d_customer_due_time,c_material_ready_status,c_route_id,c_route_code) values('O','O','C','P',1000,'件',now()+interval '40 days','SHORTAGE','RT','RT')"))
    db.execute(text("insert into t_res_base_resource(c_resource_id,c_resource_code,c_resource_name,c_workshop_code,c_timezone,c_resource_type,c_resource_status,j_capability_data) values('R','R','设备','印刷车间','Asia/Shanghai','machine','available','{\"processCodes\":[\"PRINT\"]}')"))
    for offset in range(40):
        day=datetime.now(SH).date()+timedelta(days=offset)
        db.execute(text("insert into t_res_calendar_work_calendar(c_calendar_id,c_workshop_code,d_calendar_date,j_work_periods,b_working_day) values(:id,'印刷车间',:day,'[{\"start\":\"08:00\",\"end\":\"18:00\"}]',true)"),{'id':str(day),'day':day})
    db.commit()
    return db


@pytest.fixture
def client(arrival_db):
    app=FastAPI();app.include_router(orders.router)
    app.dependency_overrides[get_db]=lambda:arrival_db
    app.dependency_overrides[get_current_user]=lambda:USER
    # Override only this isolated app's permission dependency; no business DB.
    endpoint=next(route for route in app.routes if getattr(route,'path','')=='/aps/orders/{order_id}/material-exception')
    permission=next(dep.call for dep in endpoint.dependant.dependencies if dep.name=='user')
    app.dependency_overrides[permission]=lambda:USER
    with TestClient(app) as result:yield result


@pytest.mark.parametrize('arrival,code',[(None,'MATERIAL_EXPECTED_ARRIVAL_REQUIRED'),('','MATERIAL_EXPECTED_ARRIVAL_REQUIRED'),('bad','MATERIAL_EXPECTED_ARRIVAL_INVALID'),('2098-01-02','MATERIAL_EXPECTED_ARRIVAL_INVALID'),('2098-01-02T10:30','MATERIAL_EXPECTED_ARRIVAL_INVALID'),('2098-02-31T10:30:00+08:00','MATERIAL_EXPECTED_ARRIVAL_INVALID')])
def test_http_requires_valid_zoned_arrival_without_updating_order(client,arrival_db,arrival,code):
    response=client.post('/aps/orders/O/material-exception',json={'enabled':True,'reason':'现场确认','expectedArrivalTime':arrival,'lockAfterException':True})
    assert response.status_code==422
    assert response.json()['detail']['code']==code
    row=arrival_db.execute(text("select b_locked,c_material_ready_status,d_expected_arrival_time from t_ord_base_production_order where c_order_id='O'")).mappings().one()
    assert not row['b_locked'] and row['c_material_ready_status']=='SHORTAGE' and row['d_expected_arrival_time'] is None


def test_http_saves_audits_reads_and_cancels_release(client,arrival_db):
    db=arrival_db;arrival='2098-01-02T10:30:35+08:00'
    response=client.post('/aps/orders/O/material-exception',json={'enabled':True,'reason':'确认明早到料','expectedArrivalTime':arrival,'lockAfterException':True})
    assert response.status_code==200,response.text
    row=db.execute(text("select * from t_ord_base_production_order where c_order_id='O'")).mappings().one()
    assert row['b_locked'] and row['c_order_status']=='locked' and row['c_material_ready_status']=='READY'
    assert row['d_expected_arrival_time']==datetime.fromisoformat(arrival)
    audit=db.execute(text("select j_after_data from t_aud_log_operation_log where c_action_code='MATERIAL_EXCEPTION'")).scalar_one()
    assert audit['expectedArrivalTime']==arrival and audit['reason']=='确认明早到料'
    # BOM still lacks stock. Opening details must preserve the manual release.
    detail=client.get('/aps/orders/O/material-readiness').json()
    assert detail['status']=='READY' and detail['items'][0]['shortage']>0
    assert datetime.fromisoformat(detail['expectedArrivalTime'])==datetime.fromisoformat(arrival)
    listing=client.get('/aps/orders',params={'include_readiness':False}).json()
    assert datetime.fromisoformat(listing['items'][0]['d_expected_arrival_time'])==datetime.fromisoformat(arrival)
    response=client.post('/aps/orders/O/material-exception',json={'enabled':False})
    assert response.status_code==200
    assert response.json()['expectedArrivalTime'] is None
    assert db.execute(text("select d_expected_arrival_time from t_ord_base_production_order where c_order_id='O'")).scalar_one() is None


@pytest.mark.parametrize('day_offset,arrival_hour,arrival_minute,arrival_second',[(1,10,30,35),(1,19,0,0),(18,10,0,0)])
def test_real_primary_rolling_and_promise_never_start_before_arrival(arrival_db,day_offset,arrival_hour,arrival_minute,arrival_second):
    db=arrival_db
    arrival=(datetime.now(SH)+timedelta(days=day_offset)).replace(hour=arrival_hour,minute=arrival_minute,second=arrival_second,microsecond=0)
    orders.material_exception('O',{'enabled':True,'reason':'确认到料','expectedArrivalTime':arrival.isoformat(),'lockAfterException':True},db=db,user=USER)
    result=run_schedule(db,['O'],'arrival-rule','quick',USER['sub'])
    assert result['solverStatus'] in ('optimal','feasible'),result
    scheduled=db.execute(text('select * from t_aps_task_schedule_task where c_schedule_version_id=:version'),{'version':result['scheduleVersionId']}).mappings().one()
    assert scheduled['d_plan_start_time']>=arrival
    assert 8<=scheduled['d_plan_start_time'].astimezone(SH).hour<18
    # Run the actual rolling API so its order join must propagate the date.
    db.execute(text("update t_aps_version_schedule_version set c_schedule_status='formal',d_adopted_time=now() where c_schedule_version_id=:id"),{'id':result['scheduleVersionId']});db.commit()
    from app.schemas.api import RollingRequest
    body=RollingRequest(schedule_version_id=result['scheduleVersionId'])
    rolled=scheduling.rolling(body,db=db,user=USER)
    rolling_start=db.execute(text('select min(d_plan_start_time) from t_aps_task_schedule_task where c_schedule_version_id=:id'),{'id':rolled['scheduleVersionId']}).scalar_one()
    assert rolling_start>=arrival
    promise=evaluations.evaluate('O',db=db,user=USER)
    evaluation_start=db.execute(text('select d_earliest_start_time from t_aps_eval_promise_evaluation where c_evaluation_id=:id'),{'id':promise['evaluationId']}).scalar_one()
    assert evaluation_start>=arrival and promise['estimatedFinishTime']>=arrival


@pytest.mark.parametrize('mode',['primary','rolling','promise'])
def test_subminute_arrival_rounds_up_in_shared_solver(solver,mode):
    from app.scheduling.snapshot_builder import build_planning_snapshot
    from app.scheduling.planning_models import scenario_policy
    arrival=solver.started+timedelta(minutes=120,seconds=35)
    snapshot=build_planning_snapshot(data_baseline_id='B',rule_version_id='R',tasks=[task('O',30,earliest_start=arrival)])
    result=solver.solve(snapshot,scenario_policy(mode))
    assert result.status=='optimal'
    assert result.tasks[0]['start']>=arrival
    assert result.tasks[0]['start']==solver.started+timedelta(minutes=121)


def test_force_material_form_requires_arrival_and_submits_shanghai_time():
    script=r'''
const fs=require('fs');const src=fs.readFileSync('js/app.js','utf8');
const helpers=src.slice(src.indexOf('function materialArrivalInputValue'),src.indexOf('async function openMaterialDetail'));
const open=src.slice(src.indexOf('async function openMaterialDetail'),src.indexOf('\nfunction openOrder'));
(async()=>{
  let drawer='',posted=[],refreshed=0,closed=0;const errors=[];
  const elements={'#forceArrivalTime':{value:'',focus(){}},'#forceReason':{value:'现场确认',focus(){}},'.force-material':{}};
  const window={BZApi:{request:async(path,opts)=>{if(opts){posted.push(JSON.parse(opts.body));return {}}return {status:'SHORTAGE',items:[]}}},BZBackendHydration:{refresh:async()=>{refreshed++}}};
  const $=key=>elements[key];const toast=x=>errors.push(x);const poolFindOrder=()=>Object.assign([],{9:'SHORTAGE'});const openDrawer=(id,html)=>{drawer=html};const close=()=>{closed++};
  const run=new Function('window','$','toast','poolFindOrder','openDrawer','close',helpers+open+';return openMaterialDetail;')(window,$,toast,poolFindOrder,openDrawer,close);
  await run('O');
  if(!drawer.includes('type="datetime-local"')||!drawer.includes('required'))throw Error('missing required picker');
  await elements['.force-material'].onclick();if(posted.length)throw Error('empty arrival was submitted');
  if(!errors.includes('请填写预计到料时间'))throw Error('missing validation');
  elements['#forceArrivalTime'].value='2098-01-02T10:30';await elements['.force-material'].onclick();
  if(posted[0].expectedArrivalTime!=='2098-01-02T02:30:00.000Z'||!posted[0].lockAfterException||!refreshed||!closed)throw Error('wrong submitted arrival or lock behavior');
  console.log('arrival form contract passed');
})().catch(e=>{console.error(e);process.exitCode=1});
'''
    result=subprocess.run(['node','-e',script],cwd=ROOT,capture_output=True,text=True,check=True)
    assert 'arrival form contract passed' in result.stdout
