"""An incumbent returned on timeout must satisfy the production CP-SAT model."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.scheduling import unified_model
from app.scheduling.planning_models import scenario_policy
from app.scheduling.schedule_seed import WorkingClock, _slot_for_transition
from app.scheduling.snapshot_builder import build_planning_snapshot


def test_calendar_endpoints_at_shift_boundary():
    clock = WorkingClock([(5,15),(25,35)])
    assert clock.slot(0, 10, 5) == (5,25,30)
    assert clock.slot(5, 0, 10) == (5,5,15)
    assert clock.slot(15, 2, 8) == (25,27,35)
    assert clock.slot(32, 2, 8) is None


@pytest.mark.parametrize(('free', 'ready', 'expected'), [
    (5, 31, (14, 31, 34)),   # Regular setup straddles shifts and finishes at the handoff.
    (12, 22, (25, 29, 32)),  # Closed at release; the next opening has a shorter setup.
    (5, 12, (5, 12, 15)),   # Prepare before the order becomes available.
    (5, 35, None),
])
def test_seed_prepares_within_shifts_and_respects_production_release(free, ready, expected):
    clock = WorkingClock([(5, 15), (25, 35)], openings=[25])
    def setup(*args, opening=False):
        return 4 if opening else 7
    assert _slot_for_transition(clock, setup, {}, {}, 'press', free, 3, ready) == expected


def test_verified_seed_uses_gap_before_a_later_released_task(monkeypatch):
    start = datetime(2026, 12, 5, tzinfo=timezone.utc)
    solver = unified_model.UnifiedCPSATSolver(None, start, 1440, max_time_seconds=10, workers=1)
    monkeypatch.setattr(unified_model.ConstraintService, 'calendar_blocks', lambda self, resource: [])
    monkeypatch.setattr(solver.service, 'unavailable_blocks', lambda rid: [])
    monkeypatch.setattr(solver.service, 'transition', lambda before, after, code: (5, None))
    unknown = Mock()
    unknown.solve.return_value = unified_model.cp_model.UNKNOWN
    monkeypatch.setattr(solver, '_new_solver', lambda seconds: unknown)
    resource = {'c_resource_id':'r','c_resource_code':'r','c_workshop_code':'W',
                'j_capability_data':{'processCodes':['P']}}
    tasks = [{'task_id': name, 'order_id': name, 'process_id':'P','quantity':1000,'duration_minutes':30,
              'earliest_start':start+timedelta(minutes=release),'due_time':start+timedelta(minutes=due),
              'metadata':{'process_code':'P','constraints':{'toolingOptional':True}}}
             for name, release, due in [('early-due',240,300), ('late-due',0,500)]]
    snapshot = build_planning_snapshot(tasks=tasks, resources=[resource], rule_version_id='r', data_baseline_id='b')
    result = solver.solve(snapshot, scenario_policy('primary'))
    assert result.status == 'feasible' and len(result.tasks) == 2
    first, second = sorted(result.tasks, key=lambda task: task['start'])
    assert first['task_id'] == 'late-due' and first['end'] < second['setup_start']
    assert second['task_id'] == 'early-due' and second['end'] <= start+timedelta(minutes=300)


@pytest.mark.parametrize('mode', ['primary', 'rolling'])
def test_joint_search_uses_remaining_budget_and_reserves_scarce_capacity(monkeypatch, mode):
    start = datetime(2026, 12, 5, tzinfo=timezone.utc)
    solver = unified_model.UnifiedCPSATSolver(None, start, 1440, max_time_seconds=20, workers=1)
    monkeypatch.setattr(unified_model.ConstraintService, 'calendar_blocks', lambda self, resource: [])
    monkeypatch.setattr(solver.service, 'unavailable_blocks', lambda rid: [])
    search = Mock(parameters=SimpleNamespace(stop_after_first_solution=False))
    search.solve.return_value = unified_model.cp_model.UNKNOWN
    new_solver = Mock(return_value=search)
    monkeypatch.setattr(solver, '_new_solver', new_solver)
    resources = [
        {'c_resource_id': rid, 'c_resource_code': rid, 'c_workshop_code': 'W',
         'j_capability_data': {'processCodes': codes}}
        for rid, codes in [('shared', ['P', 'Q']), ('alternate', ['P'])]
    ]
    tasks = [
        {'task_id': 'flexible', 'order_id': 'a', 'process_id': 'P', 'quantity': 1000,
         'duration_minutes': 25, 'due_time': start + timedelta(minutes=120),
         'metadata': {'process_code': 'P', 'resource_duration_minutes': {'alternate': 32}}},
        {'task_id': 'restricted', 'order_id': 'b', 'process_id': 'Q', 'quantity': 1000,
         'duration_minutes': 40, 'due_time': start + timedelta(minutes=160),
         'metadata': {'process_code': 'Q'}},
    ]
    snapshot = build_planning_snapshot(tasks=tasks, resources=resources, rule_version_id='r', data_baseline_id='b')
    result = solver.solve(snapshot, scenario_policy(mode))
    assert result.status == 'feasible'
    assert result.warnings == []
    new_solver.assert_called_once()
    search.solve.assert_called_once()
    assert new_solver.call_args.args[0] > 12
    assert not search.parameters.stop_after_first_solution
    by_id = {item['task_id']: item for item in result.tasks}
    assert by_id['flexible']['resource_id'] == 'alternate'
    assert by_id['restricted']['resource_id'] == 'shared'
    assert by_id['restricted']['start'] == start


def test_verified_100_task_plan_survives_search_timeout(monkeypatch):
    start = datetime(2026,11,25,tzinfo=timezone.utc)
    solver = unified_model.UnifiedCPSATSolver(None, start, 30*1440, max_time_seconds=25, workers=1)
    monkeypatch.setattr(unified_model.ConstraintService, 'calendar_blocks', lambda self, r:
                        [(d+450,d+1440) for d in range(0,self.horizon,1440)])
    monkeypatch.setattr(solver.service, 'unavailable_blocks', lambda rid: [(86,245)] if rid == 'r0' else [])
    monkeypatch.setattr(solver.service, 'transition', lambda before, after, code:
                        (3 if before.get('product_id') == after.get('product_id') else 8,None))
    unknown = Mock()
    unknown.solve.return_value = unified_model.cp_model.UNKNOWN
    monkeypatch.setattr(solver, '_new_solver', lambda seconds: unknown)
    resources = [{'c_resource_id':f'r{i}','c_resource_code':f'r{i}','c_workshop_code':'W',
                  'j_capability_data':{'processCodes':['P']}} for i in range(2)]
    tasks = []
    for order in range(12):
        for step in range(9 if order < 4 else 8):
            mode = '必须委外' if order == step == 0 else '可委外' if step == 2 else '自制'
            tasks.append({'task_id':f'{order}.{step}', 'order_id':str(order),'process_id':'P',
                          'product_id':str(order%2),'quantity':10,'duration_minutes':20,
                          'earliest_start':start+timedelta(minutes=5),
                          'metadata':{'process_code':'P','sequence':step, 'constraints':{'outsourceRule':
                              {'mode':mode,'leadTimeDays':.1,'capacityPerDay':100,'maxQty':30}}}})
    fixed = [{'task_id':'saved','order_id':'x','resource_id':'r0','start':start-timedelta(hours=1),
              'end':start+timedelta(minutes=30),'tool_instance_ids':['x']}]
    snapshot = build_planning_snapshot(tasks=tasks, resources=resources, formal_occupancy=fixed,
                                       rule_version_id='r', data_baseline_id='b')
    result = solver.solve(snapshot, scenario_policy('primary'))
    assert result.status == 'feasible' and len(result.tasks) == 100
    assert not result.warnings
    assert [t['task_id'] for t in result.tasks if t['processing_mode']=='outsource'] == ['0.0']
    done = {}
    for task in result.tasks:
        order = task['order_id']
        assert task['start'] >= done.get(order,start)
        done[order] = task['end']
        if task['resource_id']:
            assert task['tool_instance_ids'] == []
            minute = (task['setup_start']-start).total_seconds()/60
            end = (task['end']-start).total_seconds()/60
            if task['resource_id']=='r0':
                assert minute >= 30 and (end <= 86 or minute >= 245)
    # A disturbed candidate that violates a hard capacity constraint cannot escape as a timeout fallback.
    original = unified_model.primary_placements
    def broken(**kwargs):
        from dataclasses import replace
        plan = original(**kwargs)
        idx = next(i for i,p in plan.items() if p.resource=='r0')
        plan[idx] = replace(plan[idx],busy=0,start=0,end=1)
        return plan
    monkeypatch.setattr(unified_model, 'primary_placements', broken)
    rejected = solver.solve(snapshot, scenario_policy('primary'))
    assert rejected.status == 'failed' and not rejected.tasks
    assert rejected.conflicts[0]['code'] == 'SOLVER_TIMEOUT'
