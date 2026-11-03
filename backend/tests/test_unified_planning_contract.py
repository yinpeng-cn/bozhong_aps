import pytest
from datetime import datetime, timezone

from app.api.evaluations import _evaluation_conclusion
from app.scheduling.planning_models import scenario_policy
from app.scheduling.snapshot_builder import build_planning_snapshot
from app.scheduling.solver_result import SolverResult
from app.scheduling.constraint_validator import validate_plan
from app.scheduling.snapshot_diff import diff_snapshots
from app.scheduling.unified_model import predecessor_edges, UnifiedCPSATSolver
from app.api.scheduling import rolling_task_selection
from app.services.state_machine import transition


def _task(**overrides):
    value = {
        'task_id': 'T-1', 'order_id': 'O-1', 'process_id': 'P-1',
        'product_id': 'PR-1', 'quantity': 10, 'remaining_quantity': 6,
        'duration_minutes': 30, 'movable': True,
    }
    value.update(overrides)
    return value


def test_same_task_normalizes_to_stable_snapshot():
    first = build_planning_snapshot(data_baseline_id='B-1', rule_version_id='R-1', tasks=[_task()])
    second = build_planning_snapshot(data_baseline_id='B-1', rule_version_id='R-1', tasks=[_task()])
    assert first.snapshot_id == second.snapshot_id
    assert first.tasks[0].remaining_quantity == 6


def test_empty_snapshot_is_explicitly_allowed_for_no_work_runs():
    snapshot = build_planning_snapshot(
        data_baseline_id='B-empty',
        rule_version_id='R-empty',
        tasks=[],
        allow_empty=True,
    )
    assert snapshot.tasks == ()


def test_fixed_task_requires_reason_and_policy_is_explicit():
    with pytest.raises(ValueError, match='FIXED_REASON'):
        build_planning_snapshot(data_baseline_id='B-1', rule_version_id='R-1', tasks=[_task(movable=False)])
    assert scenario_policy('rolling').fixed_task_rule == 'frozen_or_started'
    assert scenario_policy('promise').persist_result is False


def test_immutable_task_requires_executable_fixed_assignment():
    with pytest.raises(ValueError, match='FIXED_TASK_ASSIGNMENT_REQUIRED'):
        build_planning_snapshot(
            data_baseline_id='B-1', rule_version_id='R-1',
            tasks=[_task(movable=False, fixed_reason='MES已执行')],
        )
    snapshot = build_planning_snapshot(
        data_baseline_id='B-1', rule_version_id='R-1',
        tasks=[_task(
            movable=False,
            fixed_reason='MES已执行',
            metadata={'fixed_assignment': {
                'resource_id': 'R-1',
                'start': '2026-10-24T08:00:00+00:00',
                'end': '2026-10-24T08:30:00+00:00',
            }},
        )],
    )
    assert snapshot.tasks[0].metadata['fixed_assignment']['resource_id'] == 'R-1'
    camel_snapshot = build_planning_snapshot(
        data_baseline_id='B-1', rule_version_id='R-1',
        tasks=[_task(
            movable=False,
            fixedReason='MES已执行',
            fixedAssignment={
                'resourceId': 'R-1',
                'start': '2026-10-24T08:00:00+00:00',
                'end': '2026-10-24T08:30:00+00:00',
            },
        )],
    )
    assert camel_snapshot.tasks[0].metadata['fixed_assignment']['resourceId'] == 'R-1'


def test_solver_result_rejects_unknown_status():
    with pytest.raises(ValueError, match='SOLVER_STATUS_INVALID'):
        SolverResult('unknown')


def test_task_contract_rejects_invalid_ids_time_and_completed_movable():
    with pytest.raises(ValueError, match='ID_REQUIRED'):
        build_planning_snapshot(data_baseline_id='B', rule_version_id='R', tasks=[_task(task_id='')])
    with pytest.raises(ValueError, match='TIME_RANGE_INVALID'):
        build_planning_snapshot(data_baseline_id='B', rule_version_id='R', tasks=[_task(earliest_start='2026-01-02', latest_finish='2026-01-01')])
    with pytest.raises(ValueError, match='COMPLETED_MOVABLE'):
        build_planning_snapshot(data_baseline_id='B', rule_version_id='R', tasks=[_task(execution_status='completed')])


def test_constraint_validator_reports_resource_and_tooling_overlap():
    result = validate_plan([
        {'task_id': 'T1', 'start': 0, 'end': 10, 'resource_id': 'R1', 'tool_instance_ids': ['I1']},
        {'task_id': 'T2', 'start': 5, 'end': 15, 'resource_id': 'R1', 'tool_instance_ids': ['I1']},
    ])
    assert not result['valid']
    assert {item['code'] for item in result['errors']} == {'RESOURCE_OVERLAP', 'TOOLING_OVERLAP'}


def test_snapshot_diff_and_state_machine_are_deterministic():
    before = build_planning_snapshot(data_baseline_id='B', rule_version_id='R', tasks=[_task()])
    after = build_planning_snapshot(data_baseline_id='B', rule_version_id='R', tasks=[_task(remaining_quantity=5)])
    assert diff_snapshots(before, after)['taskChanged'] == ['T-1']
    assert transition('task', 'planned', 'dispatched') == 'dispatched'
    with pytest.raises(ValueError, match='TASK_STATE_CONFLICT'):
        transition('task', 'completed', 'planned')


def test_explicit_predecessor_contract_is_bound_and_missing_dependencies_are_reported():
    first = build_planning_snapshot(
        data_baseline_id='B', rule_version_id='R',
        tasks=[_task(task_id='T-1'), _task(task_id='T-2', predecessor_task_ids=('T-1',))],
    )
    edges, missing = predecessor_edges(first.tasks)
    assert edges == [(0, 1)] and missing == []
    second = build_planning_snapshot(
        data_baseline_id='B', rule_version_id='R',
        tasks=[_task(task_id='T-2', predecessor_task_ids=('MISSING',))],
    )
    edges, missing = predecessor_edges(second.tasks)
    assert edges == [] and missing == [{'taskId': 'T-2', 'predecessorTaskId': 'MISSING'}]
    assert 'predecessorTaskIds' in UnifiedCPSATSolver._operation(first.tasks[1])


def test_rolling_selection_inherits_protected_tasks_from_selected_order():
    rows = [
        {'c_task_id': 'T-1', 'c_order_id': 'O-1', 'c_task_status': 'planned', 'b_frozen': False},
        {'c_task_id': 'T-2', 'c_order_id': 'O-1', 'c_task_status': 'running', 'b_frozen': False},
        {'c_task_id': 'T-3', 'c_order_id': 'O-1', 'c_task_status': 'planned', 'b_frozen': True},
        {'c_task_id': 'T-4', 'c_order_id': 'O-2', 'c_task_status': 'planned', 'b_frozen': False},
    ]
    selected, orders, missing, blocked = rolling_task_selection(rows, ['T-1'])
    assert selected == {'T-1'} and orders == {'O-1'} and missing == [] and blocked == []
    selected, _, missing, blocked = rolling_task_selection(rows, None)
    assert selected == {'T-1', 'T-4'} and missing == [] and blocked == []
    _, _, missing, _ = rolling_task_selection(rows, ['MISSING'])
    assert missing == ['MISSING']


def test_unavailable_capacity_has_priority_over_material_and_due():
    due = datetime(2026, 10, 24, 12, tzinfo=timezone.utc)
    conclusion, finish, reasons = _evaluation_conclusion(
        finish=None,
        due=due,
        material_status='SHORTAGE',
        base_reasons=[],
    )
    assert conclusion == 'UNAVAILABLE'
    assert finish is None
    assert any(item['code'] == 'CAPACITY_UNAVAILABLE' for item in reasons)


def test_evaluation_conclusion_handles_due_and_material_after_solution():
    finish = datetime(2026, 10, 24, 13, tzinfo=timezone.utc)
    due = datetime(2026, 10, 24, 12, tzinfo=timezone.utc)
    conclusion, result_finish, reasons = _evaluation_conclusion(
        finish=finish,
        due=due,
        material_status='READY',
        base_reasons=[],
    )
    assert conclusion == 'DELAY'
    assert result_finish == finish
    assert any(item['code'] == 'DUE_RISK' for item in reasons)
