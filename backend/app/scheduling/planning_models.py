"""Stable planning contracts shared by primary, rolling and promise scenarios.

The contracts are deliberately solver-agnostic.  Existing model builders can
adopt them incrementally without changing scheduling results.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass(frozen=True)
class PlanningTask:
    task_id: str
    order_id: str
    process_id: str
    product_id: str | None
    quantity: float
    remaining_quantity: float
    duration_minutes: int
    earliest_start: datetime | None = None
    latest_finish: datetime | None = None
    due_time: datetime | None = None
    predecessor_task_ids: tuple[str, ...] = ()
    resource_candidates: tuple[str, ...] = ()
    tooling_requirements: dict[str, Any] = field(default_factory=dict)
    execution_status: str = 'planned'
    movable: bool = True
    fixed_reason: str | None = None
    source_version_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if not self.task_id or not self.order_id or not self.process_id:
            raise ValueError('PLANNING_TASK_ID_REQUIRED')
        if self.quantity < 0 or self.remaining_quantity < 0:
            raise ValueError('PLANNING_TASK_QUANTITY_INVALID')
        if self.duration_minutes <= 0:
            raise ValueError('PLANNING_TASK_DURATION_INVALID')
        if self.remaining_quantity > self.quantity:
            raise ValueError('PLANNING_TASK_REMAINING_EXCEEDS_QUANTITY')
        if self.earliest_start and self.latest_finish and self.earliest_start >= self.latest_finish:
            raise ValueError('PLANNING_TASK_TIME_RANGE_INVALID')
        if not self.movable and not self.fixed_reason:
            raise ValueError('PLANNING_TASK_FIXED_REASON_REQUIRED')
        # 不可移动任务必须携带可执行的固定分配，否则模型无法真正锁定
        # 时间和设备；仅保存固定原因会让任务在求解时被悄悄挪动。
        if not self.movable:
            fixed = self.metadata.get('fixed_assignment') or self.metadata.get('fixedAssignment')
            if not isinstance(fixed, dict) or not fixed.get('start') or not fixed.get('end') or not (
                fixed.get('resource_id') or fixed.get('resourceId')
            ):
                raise ValueError('FIXED_TASK_ASSIGNMENT_REQUIRED')
        if str(self.execution_status).lower() in {'completed', 'complete'} and self.movable:
            raise ValueError('PLANNING_TASK_COMPLETED_MOVABLE')


@dataclass(frozen=True)
class PlanningSnapshot:
    snapshot_id: str
    data_baseline_id: str
    rule_version_id: str
    tasks: tuple[PlanningTask, ...] = ()
    resources: tuple[dict[str, Any], ...] = ()
    tooling_instances: tuple[dict[str, Any], ...] = ()
    calendars: tuple[dict[str, Any], ...] = ()
    shutdowns: tuple[dict[str, Any], ...] = ()
    mes_facts: tuple[dict[str, Any], ...] = ()
    frozen_facts: tuple[dict[str, Any], ...] = ()
    material_facts: tuple[dict[str, Any], ...] = ()
    formal_occupancy: tuple[dict[str, Any], ...] = ()
    snapshot_hash: str = ''
    input_counts: dict[str, int] = field(default_factory=dict)
    source_batch_ids: tuple[str, ...] = ()
    created_by: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def validate_complete(self, *, require_resources: bool = False, allow_empty: bool = False) -> None:
        if not self.snapshot_id or not self.data_baseline_id or not self.rule_version_id:
            raise ValueError('SNAPSHOT_INCOMPLETE')
        if not self.tasks and not allow_empty:
            raise ValueError('SNAPSHOT_TASKS_MISSING')
        if require_resources and not self.resources:
            raise ValueError('SNAPSHOT_RESOURCES_MISSING')
        ids = [task.task_id for task in self.tasks]
        if len(ids) != len(set(ids)):
            raise ValueError('SNAPSHOT_DUPLICATE_TASK')


@dataclass(frozen=True)
class ScenarioPolicy:
    mode: str
    include_formal_occupancy: bool = True
    include_mes_actuals: bool = True
    include_frozen_tasks: bool = True
    include_material_arrival: bool = True
    movable_task_rule: str = 'all_unfixed'
    fixed_task_rule: str = 'frozen_or_started'
    horizon_rule: str = 'default'
    objective_rule: str = 'due_time_customer_priority'
    persist_result: bool = False
    result_type: str = 'evaluation_snapshot'

    def __post_init__(self):
        if self.mode not in {'primary', 'rolling', 'promise', 'improvement', 'manual_recalculate'}:
            raise ValueError(f'PLANNING_SCENARIO_INVALID:{self.mode}')


POLICIES = {
    'primary': ScenarioPolicy('primary', movable_task_rule='locked_pool_tasks', persist_result=True, result_type='candidate_version'),
    'rolling': ScenarioPolicy('rolling', movable_task_rule='unfinished_unfrozen_tasks', persist_result=True, result_type='rolling_candidate_version'),
    'promise': ScenarioPolicy('promise', movable_task_rule='evaluation_tasks', persist_result=False, result_type='evaluation_snapshot'),
    'improvement': ScenarioPolicy('improvement', movable_task_rule='scenario_tasks', persist_result=False, result_type='improvement_snapshot'),
    'manual_recalculate': ScenarioPolicy('manual_recalculate', movable_task_rule='affected_tasks', persist_result=True, result_type='manual_recalculate_version'),
}


def scenario_policy(mode: str) -> ScenarioPolicy:
    try:
        return POLICIES[mode]
    except KeyError as exc:
        raise ValueError(f'PLANNING_SCENARIO_INVALID:{mode}') from exc
