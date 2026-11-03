"""Report tolerance boundaries and HTTP persistence, isolated from business data."""
import os
from decimal import Decimal
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.api import integration, scheduling
from app.db.session import get_db
from app.schemas.api import RollingRequest
from app.security import get_current_user
from app.services.execution_completion import reported_task_is_complete, remaining_to_schedule
from app.scheduling import engine as scheduling_engine


@pytest.mark.parametrize('actual,complete', [('699',False),('699.999999',False),('700',True),('701',True),('1000',True)])
def test_inclusive_decimal_boundary(actual, complete):
    assert reported_task_is_complete(1000,actual,True) is complete
    assert remaining_to_schedule(1000,actual,True)==(0 if complete else float(Decimal(1000)-Decimal(actual)))


def test_no_report_does_not_complete_small_tasks():
    assert not reported_task_is_complete(200,0,False)
    assert remaining_to_schedule(200,0,False)==200
    assert remaining_to_schedule(1000,0,False,completed=True)==0


@pytest.fixture
def report_db():
    url=os.getenv('APS_REPORT_TEST_DATABASE_URL')
    if not url:
        pytest.skip('Set APS_REPORT_TEST_DATABASE_URL for isolated PostgreSQL temporary-table checks')
    engine=create_engine(url,poolclass=NullPool)
    with engine.connect() as connection:
        # No fallback to public: every unqualified business table is temporary.
        connection.exec_driver_sql('set search_path to pg_temp')
        tables={
            't_aps_task_schedule_task': '''c_task_id text primary key,c_schedule_version_id text,
                c_order_id text,c_order_process_id text,c_resource_id text,n_plan_quantity numeric(20,6) check(n_plan_quantity>0),
                d_plan_start_time timestamptz,d_plan_end_time timestamptz,c_task_status text,
                b_frozen boolean default false,c_freeze_reason text,n_expected_version int default 1,
                d_update_time timestamptz,j_schedule_details jsonb''',
            't_mes_actual_execution': '''c_event_id text primary key,c_task_id text,c_order_id text,
                c_order_process_id text,c_event_type text,n_report_quantity numeric(20,6),d_event_time timestamptz,
                c_equipment_status text,j_event_data jsonb,c_idempotency_key text unique''',
            't_aud_log_operation_log': '''c_log_id text primary key,c_operator_id text,c_action_code text,
                c_business_type text,c_business_id text,j_after_data jsonb,c_result_status text''',
            't_aps_version_schedule_version': '''c_schedule_version_id text primary key,c_schedule_version_no text,
                c_rule_version_id text,c_data_baseline_id text,c_schedule_status text,d_adopted_time timestamptz,
                c_schedule_version_type text,c_created_by text,c_algorithm_run_id text''',
            't_ord_base_production_order': '''c_order_id text primary key,c_order_no text,c_product_id text,
                c_route_id text,c_route_code text,d_customer_due_time timestamptz,d_expected_arrival_time timestamptz,n_order_quantity numeric,
                c_order_status text,c_customer_id text,c_customer_grade_snapshot text,b_urgent boolean,
                b_locked boolean,c_material_ready_status text''',
            't_ord_route_order_process': '''c_order_process_id text primary key,c_order_id text,c_process_id text,n_sequence_no int,n_planned_quantity numeric''',
            't_mst_route_process': '''c_process_id text primary key,c_process_name text,c_process_code text,j_process_constraints jsonb,n_standard_duration numeric''',
            't_res_base_resource': '''c_resource_id text,c_resource_code text,c_workshop_code text,
                c_timezone text,j_capability_data jsonb,b_enabled boolean,c_resource_status text''',
            't_aps_run_algorithm_run': '''c_algorithm_run_id text,c_run_type text,c_schedule_version_id text,
                c_data_baseline_id text,c_rule_version_id text,c_algorithm_mode text,c_solver_status text,
                c_created_by text,d_start_time timestamptz''',
        }
        for name,columns in tables.items():
            connection.exec_driver_sql(f'create temporary table {name} ({columns})')
        connection.commit()
        with Session(bind=connection) as db:
            db.execute(text("insert into t_aps_version_schedule_version(c_schedule_version_id,c_schedule_version_no,c_rule_version_id,c_data_baseline_id,c_schedule_status,d_adopted_time,c_schedule_version_type,c_created_by) values ('V','V','RULE','BASE','formal',now(),'primary','TEST')"))
            db.execute(text("insert into t_ord_base_production_order(c_order_id,c_order_no,n_order_quantity) values ('O','MO',1000)"))
            db.execute(text("insert into t_aps_task_schedule_task(c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,n_plan_quantity,d_plan_start_time,d_plan_end_time,c_task_status) values ('T','V','O','P','R',1000,'2020-01-01T08:00:00Z','2020-01-01T09:00:00Z','dispatched')"))
            db.commit()
            yield db
    engine.dispose()


@pytest.fixture
def client(report_db):
    app=FastAPI()
    app.include_router(integration.router)
    app.include_router(scheduling.router)
    def database():
        try:
            yield report_db
        finally:
            report_db.rollback()
    app.dependency_overrides[get_db]=database
    app.dependency_overrides[get_current_user]=lambda: {'sub':'TEST','role':'admin'}
    with TestClient(app) as client:
        yield client


def report(client, quantity, key='E1', event_type='report'):
    return client.post('/integration/mes/events',json={
        'taskId':'T','eventType':event_type,'reportQuantity':quantity,
        'eventTime':'2026-11-02T08:00:00Z','idempotencyKey':key,
    })


@pytest.mark.parametrize('quantity,complete',[(699,False),(699.999999,False),(700,True),(701,True)])
def test_report_http_and_comparison_keep_real_actual(client, report_db, quantity, complete):
    response=report(client,quantity)
    assert response.status_code==200,response.text
    result=response.json()
    assert result['actualQuantity']==quantity
    assert result['completedByTolerance'] is complete
    task=report_db.execute(text("select * from t_aps_task_schedule_task where c_task_id='T'")).mappings().one()
    assert task['c_task_status']==('completed' if complete else 'dispatched')
    assert task['b_frozen'] is complete
    assert task['n_expected_version']==(2 if complete else 1)
    comparison=client.get('/aps/rolling-comparison')
    assert comparison.status_code==200,comparison.text
    item=comparison.json()['items'][0]
    assert item['actual_quantity']==quantity
    assert item['has_report'] is True
    assert item['rolling_quantity']==pytest.approx(0 if complete else 1000-quantity)


def test_accumulated_reports_and_idempotent_retry(client, report_db):
    assert report(client,300).json()['taskStatus']=='dispatched'
    assert report(client,400,'E2').json()['taskStatus']=='completed'
    assert report(client,400,'E2').json()['duplicate'] is True
    assert report_db.execute(text('select sum(n_report_quantity) from t_mes_actual_execution')).scalar_one()==700
    assert report_db.execute(text("select count(*) from t_aud_log_operation_log where c_action_code='MES_TASK_COMPLETE'")).scalar_one()==1
    assert report(client,1,'E3').status_code==409
    assert report(client,401,'E2').status_code==409


@pytest.mark.parametrize('event_type',['started','scrap','paused'])
def test_other_event_types_do_not_trigger_completion(client, report_db, event_type):
    assert report(client,700,event_type=event_type).status_code==200
    assert report_db.execute(text("select c_task_status from t_aps_task_schedule_task where c_task_id='T'")).scalar_one()=='dispatched'
    item=client.get('/aps/rolling-comparison').json()['items'][0]
    assert item['has_report'] is False
    assert item['c_task_status']=='dispatched'


def test_unreported_small_quantity_is_not_complete(client,report_db):
    report_db.execute(text("update t_aps_task_schedule_task set n_plan_quantity=200"))
    report_db.commit()
    item=client.get('/aps/rolling-comparison').json()['items'][0]
    assert item['has_report'] is False
    assert item['c_task_status']=='dispatched'
    assert item['rolling_quantity']==200


def test_explicit_completion_and_task_lock(client,report_db):
    assert report(client,100,event_type='completed').json()['taskStatus']=='completed'
    assert client.get('/aps/rolling-comparison').json()['items'][0]['rolling_quantity']==0
    assert report(client,0,'E2','completed').status_code==409
    integration._validate_mes_execution({'taskId':'T'},report_db,
        datetime(2026,11,2,tzinfo=timezone.utc),'started')
    assert report_db.execute(text("select exists(select 1 from pg_locks where pid=pg_backend_pid() and relation='t_aps_task_schedule_task'::regclass and mode='RowShareLock')")).scalar_one()


def test_legacy_threshold_completion_cannot_enter_rolling_solver(report_db,monkeypatch):
    report_db.execute(text("insert into t_mes_actual_execution(c_event_id,c_task_id,c_event_type,n_report_quantity) values ('OLD','T','report',700)"))
    report_db.commit()
    def solver(db,rows,inherited,started):
        assert rows==[]
        assert inherited[0]['c_task_status']=='completed'
        return []
    monkeypatch.setattr(scheduling,'_solve_rolling_cp_sat',solver)
    result=scheduling.rolling(RollingRequest(schedule_version_id='V'),db=report_db,user={'sub':'TEST'})
    assert result['taskCount']==0
    assert result['inheritedTaskCount']==1
    inherited=report_db.execute(text('select * from t_aps_task_schedule_task where c_schedule_version_id=:id'),{'id':result['scheduleVersionId']}).mappings().one()
    assert inherited['c_task_status']=='completed'
    assert inherited['n_plan_quantity']==1000
    assert inherited['b_frozen']


def test_selected_threshold_completed_task_is_blocked(client,report_db):
    assert report(client,700).status_code==200
    with pytest.raises(HTTPException) as error:
        scheduling.rolling(RollingRequest(schedule_version_id='V',task_ids=['T']),db=report_db,user={'sub':'TEST'})
    assert error.value.detail['code']=='ROLLING_TASK_FROZEN'


def test_remaining_301_is_passed_to_rolling_solver(client,report_db,monkeypatch):
    assert report(client,699).status_code==200
    monkeypatch.setattr(scheduling,'valid_schedule_details',lambda row:{'processingMinutes':60})
    def solver(db,rows,inherited,started):
        assert len(rows)==1
        assert rows[0]['_remaining']==301
        assert inherited==[]
        row=rows[0]
        row['_solved']={'resource_id':'R','start':row['d_plan_start_time'],'end':row['d_plan_end_time'],
            'processing_minutes':19,'setup_minutes':0,'setup_start':row['d_plan_start_time'],
            'tool_instance_ids':[],'work_segments':[]}
        return [(row,'R',row['d_plan_start_time'],row['d_plan_end_time'])]
    monkeypatch.setattr(scheduling,'_solve_rolling_cp_sat',solver)
    result=scheduling.rolling(RollingRequest(schedule_version_id='V',task_ids=['T']),db=report_db,user={'sub':'TEST'})
    task=report_db.execute(text('select * from t_aps_task_schedule_task where c_schedule_version_id=:id'),{'id':result['scheduleVersionId']}).mappings().one()
    assert task['n_plan_quantity']==301
    assert task['c_task_status']=='planned'


@pytest.mark.parametrize('quantity,remaining',[(699,301),(700,0)])
def test_primary_planning_applies_tolerance_and_task_only_event_link(report_db,monkeypatch,quantity,remaining):
    report_db.execute(text("update t_ord_base_production_order set b_locked=true,c_order_status='pending',c_material_ready_status='READY'"))
    report_db.execute(text("insert into t_ord_route_order_process values ('P','O','PROC',1,1000)"))
    report_db.execute(text("insert into t_mst_route_process values ('PROC','工序','PC','{}',60)"))
    report_db.execute(text("insert into t_mes_actual_execution(c_event_id,c_task_id,c_event_type,n_report_quantity) values ('E','T','report',:qty)"),{'qty':quantity})
    monkeypatch.setattr(scheduling_engine,'current_customer_grade',lambda *args:'C')
    monkeypatch.setattr(scheduling_engine,'_run_schedule_unified',lambda db,**kwargs:kwargs)
    result=scheduling_engine.run_schedule(report_db,['O'],'RULE','balanced','TEST')
    assert result['conflicts']==[]
    assert [row['quantity'] for row in result['operations']]==([remaining] if remaining else [])
