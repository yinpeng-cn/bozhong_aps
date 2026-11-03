"""Regressions for evening capacity, actual transitions and execution locks."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import pytest
from app.scheduling import unified_model as model_module
from app.scheduling.constraint_model import transition_minutes, resolve_transition_minutes
from app.scheduling.planning_models import scenario_policy
from app.scheduling.snapshot_builder import build_planning_snapshot


@pytest.fixture
def solver(monkeypatch):
    started=datetime(2098,10,30,8,tzinfo=ZoneInfo('Asia/Shanghai'))
    resource={'c_resource_id':'SIM-R','c_resource_code':'SIM-R'}
    class Service:
        def __init__(self,*args): pass
        def resources(self,**kwargs): return [resource]
        def candidate_resources(self,operation,product,resources): return resources
        def calendar_blocks(self,resource): return [(600,1440),(2040,2880)]
        def unavailable_blocks(self,resource): return []
        def bind_no_overlap(self,model,intervals):
            for values in intervals.values(): model.add_no_overlap(values)
    monkeypatch.setattr(model_module,'ConstraintService',Service)
    monkeypatch.setattr(model_module,'load_tool_instances',lambda *a,**k:{})
    monkeypatch.setattr(model_module,'eligible_tool_instances',lambda *a,**k:{})
    monkeypatch.setattr(model_module,'resolve_transition_minutes',lambda db,a,b,r,force=False:(transition_minutes(a,b,force),None))
    return model_module.UnifiedCPSATSolver(None,started,2880,max_time_seconds=3,workers=1)


def task(key,minutes,product='SIM-P',**kwargs):
    return {'task_id':key,'order_id':key,'process_id':'SIM-OP-'+key,'product_id':product,
            'quantity':1,'duration_minutes':minutes,'metadata':{'process_code':'PRINT'},**kwargs}


def solve(solver,tasks):
    snapshot=build_planning_snapshot(data_baseline_id='SIM-B',rule_version_id='SIM-RULE',tasks=tasks)
    result=solver.solve(snapshot,scenario_policy('primary'))
    assert result.status=='optimal',result.conflicts
    return {item['task_id']:item for item in result.tasks}


def test_task_uses_16_to_18_then_resumes_next_morning(solver):
    rows=solve(solver,[task('A',480),task('B',210,predecessor_task_ids=['A'])])
    a,b=rows['A'],rows['B']
    assert a['end']==solver.started+timedelta(hours=8)
    assert b['start']==a['end']
    assert b['end']==solver.started+timedelta(days=1,hours=1,minutes=30)
    assert [(x['end']-x['start']).total_seconds()/60 for x in b['work_segments']]==[120,90]
    assert b['setup_minutes']==0


def test_preparation_is_counted_once_and_only_for_adjacent_changes(solver):
    tasks=[task('A',450,'P1'),task('B',180,'P2',predecessor_task_ids=['A']),task('C',30,'P2',predecessor_task_ids=['B'])]
    for item in tasks: item['metadata']['constraints']={'setupMinutes':30}
    rows=solve(solver,tasks)
    assert rows['A']['setup_start']==solver.started
    assert rows['A']['start']==solver.started+timedelta(minutes=30)
    assert rows['B']['setup_minutes']==30
    assert rows['B']['setup_start']==rows['A']['end']
    assert rows['B']['start']==solver.started+timedelta(hours=8,minutes=30)
    assert rows['B']['end']==solver.started+timedelta(days=1,hours=1,minutes=30)
    assert rows['C']['setup_minutes']==0
    assert rows['C']['start']==rows['B']['end']


def test_setup_can_use_last_minutes_before_close_and_continue_next_day(solver):
    tasks=[task('A',565,'P1'),task('B',60,'P2',predecessor_task_ids=['A'])]
    tasks[1]['metadata']['constraints']={'setupMinutes':60}
    rows=solve(solver,tasks)
    assert rows['B']['setup_start']==solver.started+timedelta(minutes=565)
    assert rows['B']['start']==solver.started+timedelta(days=1,minutes=25)
    assert rows['B']['end']==solver.started+timedelta(days=1,minutes=85)


def test_dispatched_task_that_has_started_is_not_moved(solver):
    old=solver.started-timedelta(hours=1)
    fixed=task('A',120,movable=False,fixed_reason='dispatched',metadata={'process_code':'PRINT','fixed_assignment':{
        'resource_id':'SIM-R','start':old,'end':solver.started+timedelta(hours=1)}})
    rows=solve(solver,[fixed,task('B',60,predecessor_task_ids=['A'])])
    assert rows['A']['start']==old
    assert rows['A']['end']==solver.started+timedelta(hours=1)
    assert rows['B']['start']==rows['A']['end']


def test_machine_maintenance_is_not_consumed_as_production(solver):
    solver.service.unavailable_blocks=lambda _: [(480,540)]
    rows=solve(solver,[task('A',480),task('B',210,predecessor_task_ids=['A'])])
    for row in rows.values():
        assert row['end']<=solver.started+timedelta(minutes=480) or row['setup_start']>=solver.started+timedelta(minutes=540)


def test_unchanged_product_process_and_tool_overrides_generic_matrix():
    class NoLookup:
        def execute(self,*args): pytest.fail('unchanged configuration must not consult a generic matrix')
    a={'product_id':'P','process_code':'PRINT','constraints':{'toolIds':['T'],'setupMinutes':30}}
    assert resolve_transition_minutes(NoLookup(),a,{**a,'order_id':'another'},'R')==(0,None)
