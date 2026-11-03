"""Grade defaults, persistence and actual CP-SAT priority behavior."""
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.api.integration_sync import sync_customers, full_reset
from app.api.integration import sync_orders
from app.api.master import update_customer_grade
from app.api.orders import list_orders
from app.api.evaluations import evaluate
from app.api.scheduling import _solve_rolling_unified
from app.scheduling import unified_model as model_module
from app.scheduling.engine import run_schedule
from app.scheduling.planning_models import scenario_policy
from app.scheduling.snapshot_builder import build_planning_snapshot
from app.services.customer_grade import current_customer_grade, normalize_customer_grade

ROOT = Path(__file__).parents[2]


@pytest.mark.parametrize('value,expected', [(None,'C'),('','C'),('unknown','C'),(' c ','C'),('s','S'),('A','A'),('B','B')])
def test_grade_has_one_c_baseline(value, expected):
    assert normalize_customer_grade(value) == expected


@pytest.fixture
def solver(monkeypatch):
    class Service:
        def __init__(self,*args): pass
        def resources(self,**kwargs): return [{'c_resource_id':'R','c_resource_code':'R'}]
        def candidate_resources(self,operation,product,resources): return resources
        def calendar_blocks(self,resource): return []
        def unavailable_blocks(self,resource): return []
        def bind_no_overlap(self,model,intervals):
            for values in intervals.values(): model.add_no_overlap(values)
    monkeypatch.setattr(model_module,'ConstraintService',Service)
    monkeypatch.setattr(model_module,'load_tool_instances',lambda *a,**k:{})
    monkeypatch.setattr(model_module,'eligible_tool_instances',lambda *a,**k:{})
    monkeypatch.setattr(model_module,'resolve_transition_minutes',lambda *a,**k:(0,None))
    return model_module.UnifiedCPSATSolver(None,datetime(2098,1,1,tzinfo=timezone.utc),480,max_time_seconds=3,workers=1)


def task(grade, **kwargs):
    return {'task_id':grade,'order_id':grade,'process_id':'PRINT','product_id':'P','quantity':1,'remaining_quantity':1,'duration_minutes':30,'customerGrade':grade,**kwargs}


@pytest.mark.parametrize('mode',['primary','rolling','promise'])
def test_real_solver_prioritizes_customer_grades_in_each_scenario(solver,mode):
    snapshot=build_planning_snapshot(data_baseline_id='B',rule_version_id='R',tasks=[task(grade) for grade in ['C','B','A','S']])
    result=solver.solve(snapshot,scenario_policy(mode))
    assert result.status=='optimal',result.conflicts
    assert [row['order_id'] for row in sorted(result.tasks,key=lambda row:row['start'])]==['S','A','B','C']


def test_all_c_or_missing_grades_have_the_same_objective(solver):
    def solve(grades):
        tasks=[{**task(str(i)),'customerGrade':grade} for i,grade in enumerate(grades)]
        snapshot=build_planning_snapshot(data_baseline_id='B',rule_version_id='R',tasks=tasks)
        assert {row.metadata['customer_grade'] for row in snapshot.tasks}=={'C'}
        result=solver.solve(snapshot,scenario_policy('primary'))
        assert result.status=='optimal'
        return result.objective_value
    assert solve(['C','C'])==solve([None,''])


def test_grade_priority_cannot_override_earliest_start(solver):
    tasks=[task('S',earliest_start=solver.started+timedelta(minutes=60)),task('C')]
    result=solver.solve(build_planning_snapshot(data_baseline_id='B',rule_version_id='R',tasks=tasks),scenario_policy('primary'))
    assert result.status=='optimal'
    rows={row['order_id']:row for row in result.tasks}
    assert rows['C']['start']==solver.started
    assert rows['S']['start']>=solver.started+timedelta(minutes=60)


@pytest.fixture
def grade_db():
    """Explicit opt-in: clone table definitions into a unique, empty schema.

    search_path contains ONLY the private schema, so a missing test table can
    never fall through to an existing business table. No source rows are copied.
    """
    url=os.getenv('APS_GRADE_TEST_DATABASE_URL')
    if not url: pytest.skip('Set APS_GRADE_TEST_DATABASE_URL to opt into isolated PostgreSQL checks')
    admin=create_engine(url)
    schema='aps_grade_test_'+uuid4().hex[:12]
    quote=admin.dialect.identifier_preparer.quote
    isolated=None
    try:
        with admin.begin() as conn:
            source=conn.execute(text('select current_schema()')).scalar_one()
            tables=conn.execute(text("select tablename from pg_tables where schemaname=:schema and tablename like 't_%'"),{'schema':source}).scalars().all()
            assert tables and schema.startswith('aps_grade_test_')
            # LIKE must not carry a serial default pointing into business data.
            serial_defaults=conn.execute(text("select count(*) from information_schema.columns where table_schema=:schema and table_name like 't_%' and column_default like '%nextval%'"),{'schema':source}).scalar_one()
            assert serial_defaults==0,'Serial defaults require private sequence remapping before this fixture can run'
            conn.exec_driver_sql(f'create schema {quote(schema)}')
            for table in tables:
                conn.exec_driver_sql(f'create table {quote(schema)}.{quote(table)} (like {quote(source)}.{quote(table)} including all)')
        isolated=create_engine(url,connect_args={'options':f'-csearch_path={schema}'})
        with Session(isolated) as db:
            assert db.execute(text('select current_schema()')).scalar_one()==schema
            db.execute(text((ROOT/'backend/sql/035_customer_grade_defaults.sql').read_text()))
            db.execute(text((ROOT/'backend/sql/036_order_erp_plan_times.sql').read_text()))
            db.execute(text((ROOT/'backend/sql/037_process_workshop_binding.sql').read_text()))
            db.commit()
            yield db
    finally:
        if isolated: isolated.dispose()
        with admin.begin() as conn:
            conn.exec_driver_sql(f'drop schema if exists {quote(schema)} cascade')
        admin.dispose()


def test_migration_defaults_and_backfill_preserve_existing_grades(grade_db):
    db=grade_db
    db.execute(text("insert into t_mst_customer_customer(c_customer_id,c_customer_code,c_customer_name,c_customer_grade) values('EMPTY','EMPTY','空等级',null),('SPACE','SPACE','空白等级','  '),('VIP','VIP','人工等级','A')"))
    db.execute(text((ROOT/'backend/sql/035_customer_grade_defaults.sql').read_text()))
    db.execute(text("insert into t_mst_customer_customer(c_customer_id,c_customer_code,c_customer_name) values('DEFAULT','DEFAULT','默认等级')"))
    grades=dict(db.execute(text('select c_customer_id,c_customer_grade from t_mst_customer_customer')).all())
    assert grades=={'EMPTY':'C','SPACE':'C','VIP':'A','DEFAULT':'C'}
    assert db.execute(text("select count(*) from t_mst_customer_customer where c_customer_id in ('EMPTY','SPACE') and d_grade_effective_time is not null")).scalar_one()==2


def test_import_grade_edit_order_list_solver_and_full_reset_preservation(grade_db, monkeypatch):
    db=grade_db;user={'sub':'grade-test'}
    def sync_customer(cid, stamp, **extra):
        return sync_customers({'batchId':uuid4().hex,'items':[{'customerId':cid,'customerName':cid,'sourceUpdateTime':stamp,**extra}]},db=db,user=user)
    # Source tiers do not silently assign importance; new ERP customers start C.
    for cid in ['HIGH','BASE']:
        assert sync_customer(cid,'2098-01-01T00:00:00Z',customerGrade='S')['created']==1
        assert current_customer_grade(db,cid)=='C'
    update_customer_grade('HIGH',{'grade':'S'},db=db,user=user)
    effective=db.execute(text("select d_grade_effective_time from t_mst_customer_customer where c_customer_id='HIGH'")).scalar_one()
    sync_customer('HIGH','2098-01-02T00:00:00Z',customerGrade='C')
    assert current_customer_grade(db,'HIGH')=='S'
    assert db.execute(text("select d_grade_effective_time from t_mst_customer_customer where c_customer_id='HIGH'")).scalar_one()==effective
    assert sync_customer('HIGH','2097-01-01T00:00:00Z')['ignored']==1
    db.execute(text("insert into t_mst_product_product(c_product_id,c_product_code,c_product_name,c_unit) values('P','P','产品','件')"))
    db.execute(text("insert into t_mst_route_process_route(c_route_id,c_route_code,c_route_version,c_product_id,c_route_status) values('RT','RT','1','P','active')"))
    db.execute(text("insert into t_mst_route_process(c_process_id,c_route_id,c_process_code,c_process_name,n_sequence_no,b_required,n_standard_duration,j_process_constraints) values('PR','RT','PRINT','印刷',1,true,30,'{}')"))
    db.execute(text("insert into t_mst_process_workshop(c_process_code,c_workshop_code,c_status) values('PRINT','印刷车间','active')"))
    due=datetime.now(timezone.utc)+timedelta(days=3)
    for cid in ['BASE','HIGH']:
        response=sync_orders({'batchId':uuid4().hex,'items':[{'orderId':cid,'customerId':cid,'productId':'P','orderQuantity':1000,'quantityUnit':'件','customerDueTime':due.isoformat(),'sourceUpdateTime':'2098-01-01T00:00:00Z','materialReadyStatus':'READY','customerGrade':'C'}]},db=db,user=user)
        assert response['created']==1
    # A previously captured C grade must not hide the customer's current S grade.
    db.execute(text("update t_ord_base_production_order set c_customer_grade_snapshot='C',b_locked=true"));db.commit()
    listing=list_orders(page=1,page_size=20,include_readiness=False,db=db,user=user)
    assert {row['c_order_id']:row['c_customer_grade_snapshot'] for row in listing['items']}=={'HIGH':'S','BASE':'C'}
    db.execute(text("insert into t_res_base_resource(c_resource_id,c_resource_code,c_resource_name,c_workshop_code,c_resource_type,c_resource_status,j_capability_data) values('R','R','测试设备','印刷车间','machine','available','{\"processCodes\":[\"PRINT\"]}')"))
    for offset in range(16):
        day=datetime.now(timezone.utc).astimezone().date()+timedelta(days=offset)
        db.execute(text("insert into t_res_calendar_work_calendar(c_calendar_id,c_workshop_code,d_calendar_date,j_work_periods,b_working_day) values(:id,'印刷车间',:day,'[{\"start\":\"00:00\",\"end\":\"23:58\"}]',true)"),{'id':str(day),'day':day})
    db.commit()
    captured=[]
    real_solve=model_module.UnifiedCPSATSolver.solve
    def capture_solve(self, snapshot, policy):
        captured.append(snapshot)
        return real_solve(self, snapshot, policy)
    monkeypatch.setattr(model_module.UnifiedCPSATSolver,'solve',capture_solve)
    evaluation=evaluate('HIGH',db=db,user=user)
    assert evaluation['estimatedFinishTime'] is not None,evaluation
    assert {task.metadata['customer_grade'] for task in captured[-1].tasks}=={'S'}
    scheduled=run_schedule(db,['BASE','HIGH'],'grade-rule','quick','grade-test')
    assert scheduled['solverStatus'] in ('optimal','feasible'),scheduled
    times=db.execute(text('select c_order_id,d_plan_start_time from t_aps_task_schedule_task where c_schedule_version_id=:id'),{'id':scheduled['scheduleVersionId']}).mappings().all()
    starts={row['c_order_id']:row['d_plan_start_time'] for row in times}
    assert starts['HIGH']<starts['BASE']
    rolling_rows=[{'c_task_id':cid,'c_order_id':cid,'c_customer_id':cid,'c_customer_grade_snapshot':'C','c_order_process_id':cid+'-PR','c_product_id':'P','c_process_code':'PRINT','_duration':timedelta(minutes=30),'_remaining':1} for cid in ['BASE','HIGH']]
    rolling=_solve_rolling_unified(db,rolling_rows,[],datetime.now(timezone.utc).replace(second=0,microsecond=0))
    assert {row[0]['c_order_id']:row[2] for row in rolling}['HIGH']<{row[0]['c_order_id']:row[2] for row in rolling}['BASE']
    # Full sync must keep the APS grade even while replacing ERP orders.
    full_reset({'replaceAll':True,'confirmation':'K3CLOUD_FULL_REPLACE','batchId':uuid4().hex},db=db,user=user)
    assert current_customer_grade(db,'HIGH')=='S'
    sync_customer('HIGH','2098-01-03T00:00:00Z')
    assert current_customer_grade(db,'HIGH')=='S'
