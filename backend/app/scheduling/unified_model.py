"""One CP-SAT model builder shared by primary, rolling and promise planning.

The scenario entry points are responsible for creating a ``PlanningSnapshot``
and a ``ScenarioPolicy``.  This module owns variable creation, resource and
tooling selection, calendars, fixed occupancy, sequence-dependent transitions,
solver status and hard-constraint validation.
"""
from datetime import datetime, timedelta, timezone
from itertools import product
from math import ceil
import json

from .constraint_model import (
    ConstraintService,
    as_constraints,
    eligible_tool_instances,
    load_tool_instances,
    resolve_transition_minutes,
    tooling_unavailable_intervals,
    tooling_requirements,
)
from .constraint_validator import validate_plan
from .planning_models import PlanningSnapshot, ScenarioPolicy
from .solver_result import SolverResult
from app.services.customer_grade import CUSTOMER_GRADE_WEIGHTS, normalize_customer_grade

try:
    from ortools.sat.python import cp_model
except ModuleNotFoundError:  # pragma: no cover - exercised in deployments without OR-Tools
    cp_model = None


def predecessor_edges(tasks):
    """Return explicit predecessor edges and missing references for a snapshot."""
    by_id = {task.task_id: index for index, task in enumerate(tasks)}
    edges = []
    missing = []
    for index, task in enumerate(tasks):
        for predecessor_id in task.predecessor_task_ids:
            predecessor_index = by_id.get(str(predecessor_id))
            if predecessor_index is None:
                missing.append({'taskId': task.task_id, 'predecessorTaskId': str(predecessor_id)})
            else:
                edges.append((predecessor_index, index))
    return edges, missing


def working_windows(blocks, horizon):
    """Complement of calendar closures; cumulative minutes exclude nights."""
    windows, cursor = [], 0
    for begin, end in sorted(blocks):
        begin, end = max(0, begin), min(horizon, end)
        if begin > cursor:
            windows.append((cursor, begin))
        cursor = max(cursor, end)
    if cursor < horizon:
        windows.append((cursor, horizon))
    return windows


def working_minute(windows, point):
    return sum(max(0, min(point, end) - begin) for begin, end in windows)


def bind_working_point(model, wall, work, windows, selected, name, *, finish=False):
    """Map a wall-clock endpoint to a cumulative working minute, without
    minute-by-minute tables. Start endpoints exclude closing time; finish
    endpoints include it so a task can use the last minute of a shift.
    """
    flags, elapsed = [], 0
    for index, (begin, end) in enumerate(windows):
        flag = model.new_bool_var(f'{name}_{index}')
        flags.append(flag)
        model.add(wall >= begin + int(finish)).only_enforce_if(flag)
        model.add(wall <= end - int(not finish)).only_enforce_if(flag)
        model.add(work == wall - begin + elapsed).only_enforce_if(flag)
        elapsed += end - begin
    model.add(sum(flags) == selected)


class UnifiedCPSATSolver:
    """Build and solve the same hard-constraint model for every scenario."""

    def __init__(self, db, started: datetime, horizon: int, *, max_time_seconds: float = 60, workers: int = 8):
        self.db = db
        self.started = started
        self.horizon = max(1, int(horizon))
        self.max_time_seconds = max_time_seconds
        self.workers = workers
        self.service = ConstraintService(db, started, self.horizon)

    @staticmethod
    def _operation(task):
        metadata = dict(task.metadata or {})
        constraints = as_constraints(metadata.get('constraints') or metadata.get('_constraints') or task.tooling_requirements)
        # Older snapshots injected the process's default as a hard workshop.
        # Keep those snapshots usable without reinstating the rejected policy.
        if 'workshop_binding_status' in metadata:
            constraints = {k:v for k,v in constraints.items() if k != 'workshopCode'}
            metadata.pop('workshop_code', None)
        metadata['constraints'] = constraints
        metadata.setdefault('product_id', task.product_id)
        metadata.setdefault('process_id', task.process_id)
        metadata.setdefault('duration', task.duration_minutes)
        metadata.setdefault('quantity', task.remaining_quantity)
        metadata.setdefault('order_id', task.order_id)
        metadata.setdefault('task_id', task.task_id)
        metadata.setdefault('sequence', metadata.get('sequence', 0))
        if task.predecessor_task_ids:
            metadata.setdefault('predecessorTaskIds', list(task.predecessor_task_ids))
        if task.resource_candidates:
            metadata.setdefault('resourceCandidates', list(task.resource_candidates))
        return metadata

    @staticmethod
    def _fixed_interval(model, started, horizon, row, prefix):
        resource = row.get('c_resource_id') or row.get('resource_id') or row.get('resourceId')
        start = row.get('d_plan_start_time') or row.get('plan_start_time') or row.get('start')
        end = row.get('d_plan_end_time') or row.get('plan_end_time') or row.get('end')
        if not resource or not start or not end:
            return None
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)
        bs = max(0, int((start - started).total_seconds() / 60))
        be = min(horizon, int((end - started).total_seconds() / 60))
        return resource, bs, be, prefix

    def solve(self, snapshot: PlanningSnapshot, policy: ScenarioPolicy) -> SolverResult:
        started_at = datetime.now(timezone.utc)
        if not snapshot.tasks:
            return SolverResult(
                status='feasible', solver_status='empty', tasks=[],
                input_snapshot_id=snapshot.snapshot_id,
                rule_version_id=snapshot.rule_version_id,
                duration_ms=0,
            )
        if cp_model is None:
            return SolverResult(
                status='solver_unavailable', solver_status='solver_unavailable',
                conflicts=[{'code': 'SOLVER_UNAVAILABLE', 'message': 'OR-Tools CP-SAT 未安装'}],
                input_snapshot_id=snapshot.snapshot_id,
                rule_version_id=snapshot.rule_version_id,
            )

        resources = [dict(row) for row in snapshot.resources] or [dict(row) for row in self.service.resources(require_workshop=True)]
        resources = [row for row in resources if row.get('c_resource_id')]
        resource_ids = [str(row['c_resource_id']) for row in resources]
        resource_info = {str(row['c_resource_id']): row for row in resources}
        model = cp_model.CpModel()
        starts, ends, choices = {}, {}, {}
        busy_starts, spans, work_points, setup_sizes = {}, {}, {}, {}
        windows_by_resource = {resource_id: working_windows(self.service.calendar_blocks(resource_info[resource_id]), self.horizon)
                               for resource_id in resource_ids}
        fixed_indices = set()
        selected_arcs = {}
        intervals_by_resource = {resource_id: [] for resource_id in resource_ids}
        tool_intervals = {}
        tool_options = {}
        tool_device_options = {}
        conflicts = []
        tooling = load_tool_instances(self.db, started=self.started)
        def bind_instance_device(index, instance, flag):
            allowed = tool_device_options.get(index, {}).get(str(instance), set())
            model.add(flag <= sum(selected for rid,selected in choices[index] if rid in allowed))
        # 工装主档上的 APS 临时不可用时段必须绑定到真实实例的 NoOverlap，
        # 否则页面虽然保存成功，求解器仍可能把任务排到不可用时段。
        for instance_id in sorted({instance for values in tooling.values() for instance in values}):
            for bs, be in tooling_unavailable_intervals(self.db, instance_id, self.started, self.horizon):
                tool_intervals.setdefault(str(instance_id), []).append(
                    model.new_fixed_size_interval_var(bs, be - bs, f'unified_tool_unavailable_{instance_id}_{bs}')
                )

        for index, task in enumerate(snapshot.tasks):
            operation = self._operation(task)
            duration = max(1, int(task.duration_minutes))
            # 这是对 PlanningTask 契约的第二道防线：任何绕过快照构建器
            # 直接创建的不可移动任务，也不能在没有固定时间/设备时参与求解。
            if not task.movable:
                fixed_assignment = operation.get('fixed_assignment') or operation.get('fixedAssignment')
                if not isinstance(fixed_assignment, dict) or not fixed_assignment.get('start') or not fixed_assignment.get('end') or not (
                    fixed_assignment.get('resource_id') or fixed_assignment.get('resourceId')
                ):
                    conflicts.append({
                        'code': 'FIXED_TASK_ASSIGNMENT_REQUIRED',
                        'taskId': task.task_id,
                        'message': '不可移动任务必须提供固定开始时间、结束时间和设备',
                    })
                    model.add(False)
            fixed = operation.get('fixed_assignment') or operation.get('fixedAssignment')
            fixed_bs = fixed_be = None
            if fixed:
                def offset(value):
                    if isinstance(value, str):
                        value = datetime.fromisoformat(value.replace('Z', '+00:00'))
                    if value.tzinfo is None:
                        value = value.replace(tzinfo=timezone.utc)
                    return int((value - self.started).total_seconds() / 60)
                fixed_bs, fixed_be = offset(fixed['start']), offset(fixed['end'])
                fixed_indices.add(index)
            lower = min(0, fixed_bs or 0)
            starts[index] = model.new_int_var(lower, self.horizon, f'unified_start_{index}')
            ends[index] = model.new_int_var(lower, self.horizon, f'unified_end_{index}')
            busy_starts[index] = model.new_int_var(lower, self.horizon, f'unified_setup_start_{index}')
            spans[index] = model.new_int_var(1, self.horizon - lower, f'unified_span_{index}')
            model.add(spans[index] == ends[index] - busy_starts[index])
            if fixed:
                # Execution facts remain at their original timestamps, even
                # when the task has already started before this solve.
                model.add(starts[index] == fixed_bs)
                model.add(ends[index] == fixed_be)
                model.add(busy_starts[index] == fixed_bs)
                if fixed_be <= fixed_bs:
                    model.add(False)
            candidates = self.service.candidate_resources(operation, task.product_id, resources)
            candidates = [str(row['c_resource_id']) for row in candidates]
            choices[index] = []
            for resource_id in candidates:
                selected = model.new_bool_var(f'unified_assign_{index}_{resource_id}')
                interval = model.new_optional_interval_var(
                    busy_starts[index], spans[index], ends[index], selected,
                    f'unified_interval_{index}_{resource_id}',
                )
                intervals_by_resource.setdefault(resource_id, []).append(interval)
                choices[index].append((resource_id, selected))
                windows = windows_by_resource[resource_id]
                work_setup = model.new_int_var(0, self.horizon, f'work_setup_{index}_{resource_id}')
                work_start = model.new_int_var(0, self.horizon, f'work_start_{index}_{resource_id}')
                work_end = model.new_int_var(0, self.horizon, f'work_end_{index}_{resource_id}')
                setup_size = model.new_int_var(0, self.horizon, f'setup_size_{index}_{resource_id}')
                work_points[index, resource_id] = (work_setup, work_start, work_end)
                setup_sizes[index, resource_id] = setup_size
                if fixed:
                    for var, point in ((work_setup, fixed_bs), (work_start, fixed_bs), (work_end, fixed_be)):
                        model.add(var == working_minute(windows, point)).only_enforce_if(selected)
                    model.add(setup_size == 0).only_enforce_if(selected)
                else:
                    bind_working_point(model, busy_starts[index], work_setup, windows, selected, f'setup_point_{index}_{resource_id}')
                    bind_working_point(model, starts[index], work_start, windows, selected, f'start_point_{index}_{resource_id}')
                    bind_working_point(model, ends[index], work_end, windows, selected, f'end_point_{index}_{resource_id}', finish=True)
                    model.add(work_end == work_start + duration).only_enforce_if(selected)
                    model.add(work_start == work_setup + setup_size).only_enforce_if(selected)
                    model.add(starts[index] >= busy_starts[index]).only_enforce_if(selected)
            if not choices[index]:
                conflicts.append({'code': 'RESOURCE_CAPABILITY_MISMATCH', 'taskId': task.task_id, 'processCode': operation.get('process_code'), 'message': '没有具备该工序能力的可用设备'})
                model.add(False)
            else:
                model.add(sum(flag for _, flag in choices[index]) == 1)

            if candidates and not any(windows_by_resource[rid] for rid in candidates):
                conflicts.append({'code':'WORKSHOP_CALENDAR_UNAVAILABLE','taskId':task.task_id,
                    'workshopCodes':sorted({str(resource_info[rid].get('c_workshop_code') or '') for rid in candidates}),'message':'候选设备所属车间在排程窗口内没有可用工作日历'})

            required, groups = tooling_requirements(operation)
            # Tool eligibility depends on the device actually selected, not on
            # a process default. Keep one global interval per physical instance.
            operation_tool_instances = {}
            tool_device_options[index] = {}
            if required or groups:
                for rid in candidates:
                    resource = resource_info[rid]
                    scoped = {**operation, 'workshop_code':resource.get('c_workshop_code'),
                              'resource_code':resource.get('c_resource_code') or rid, 'resource_id':rid}
                    for key, instances in eligible_tool_instances(self.db, tooling, scoped).items():
                        operation_tool_instances.setdefault(key, set()).update(instances)
                        for instance in instances:
                            tool_device_options[index].setdefault(str(instance), set()).add(rid)
            selection_groups = []
            for tool in required:
                flags = []
                for instance in operation_tool_instances.get(str(tool), []):
                    flag = model.new_bool_var(f'unified_tool_{index}_{instance}')
                    tool_intervals.setdefault(str(instance), []).append(
                        model.new_optional_interval_var(busy_starts[index], spans[index], ends[index], flag, f'unified_tool_interval_{index}_{instance}')
                    )
                    bind_instance_device(index, instance, flag)
                    flags.append((str(instance), flag))
                if not flags:
                    conflicts.append({'code': 'TOOLING_UNAVAILABLE', 'taskId': task.task_id, 'toolId': str(tool), 'message': '必需工装没有可用实例'})
                    model.add(False)
                else:
                    model.add(sum(flag for _, flag in flags) == 1)
                selection_groups.append(flags)
            for group_index, group in enumerate(groups):
                flags = []
                for tool in group:
                    for instance in operation_tool_instances.get(str(tool), []):
                        flag = model.new_bool_var(f'unified_tool_or_{index}_{group_index}_{instance}')
                        tool_intervals.setdefault(str(instance), []).append(
                            model.new_optional_interval_var(busy_starts[index], spans[index], ends[index], flag, f'unified_tool_or_interval_{index}_{group_index}_{instance}')
                        )
                        bind_instance_device(index, instance, flag)
                        flags.append((str(instance), flag))
                if not flags:
                    conflicts.append({'code': 'TOOLING_UNAVAILABLE', 'taskId': task.task_id, 'message': 'OR 工装组没有可用实例'})
                    model.add(False)
                else:
                    model.add(sum(flag for _, flag in flags) == 1)
                selection_groups.append(flags)
            tool_options[index] = [
                (tuple(instance for instance, _ in selected), tuple(flag for _, flag in selected))
                for selected in product(*selection_groups)
            ] if selection_groups and all(selection_groups) else [(tuple(), tuple())]

            if task.earliest_start:
                earliest = task.earliest_start
                if earliest.tzinfo is None:
                    earliest = earliest.replace(tzinfo=timezone.utc)
                model.add(starts[index] >= max(0, ceil((earliest - self.started).total_seconds() / 60)))
            if task.latest_finish:
                latest = task.latest_finish
                if latest.tzinfo is None:
                    latest = latest.replace(tzinfo=timezone.utc)
                model.add(ends[index] <= min(self.horizon, int((latest - self.started).total_seconds() / 60)))

            if fixed:
                fixed_resource = str(fixed.get('resource_id') or fixed.get('resourceId') or '')
                if fixed_resource not in candidates:
                    conflicts.append({'code': 'FIXED_TASK_RESOURCE_INVALID', 'taskId': task.task_id, 'message': '固定任务设备不具备当前工序能力'})
                    model.add(False)
                else:
                    model.add(sum(flag for resource, flag in choices[index] if resource == fixed_resource) == 1)

        for resource in resources:
            resource_id = str(resource['c_resource_id'])
            # Calendar closures pause production and are already represented
            # by the working clock. Actual downtime still blocks occupancy.
            for bs, be in self.service.unavailable_blocks(resource_id):
                intervals_by_resource[resource_id].append(model.new_fixed_size_interval_var(bs, be - bs, f'unified_unavailable_{resource_id}_{bs}'))

        for row_index, row in enumerate(snapshot.formal_occupancy):
            fixed = self._fixed_interval(model, self.started, self.horizon, dict(row), f'formal_{row_index}')
            if fixed:
                resource_id, bs, be, prefix = fixed
                if resource_id in intervals_by_resource and be > bs:
                    intervals_by_resource[resource_id].append(model.new_fixed_size_interval_var(bs, be - bs, f'unified_{prefix}_{resource_id}_{bs}'))

        self.service.bind_no_overlap(model, intervals_by_resource)
        self.service.bind_no_overlap(model, tool_intervals)

        by_order = {}
        for index, task in enumerate(snapshot.tasks):
            sequence = self._operation(task).get('sequence', 0)
            by_order.setdefault(task.order_id, []).append((sequence, index))
        for chain in by_order.values():
            chain.sort(key=lambda value: (value[0], value[1]))
            for (_, left), (_, right) in zip(chain, chain[1:]):
                model.add(starts[right] >= ends[left])

        explicit_edges, missing_predecessors = predecessor_edges(snapshot.tasks)
        for missing in missing_predecessors:
            conflicts.append({
                'code': 'PREDECESSOR_TASK_NOT_FOUND',
                'taskId': missing['taskId'],
                'predecessorTaskId': missing['predecessorTaskId'],
                'message': '任务显式前置任务不存在，禁止忽略依赖关系',
            })
            model.add(False)
        for predecessor_index, successor_index in explicit_edges:
            model.add(starts[successor_index] >= ends[predecessor_index])

        # A circuit describes the *adjacent* tasks on each machine. Applying
        # a transition to every pair incorrectly charges non-adjacent changes.
        for resource_id in resource_ids:
            assigned = {i: flag for i, options in choices.items() for rid, flag in options if rid == resource_id}
            if not assigned:
                continue
            empty = model.new_bool_var(f'empty_{resource_id}')
            model.add(sum(assigned.values()) == 0).only_enforce_if(empty)
            model.add(sum(assigned.values()) >= 1).only_enforce_if(empty.Not())
            arcs = [(0, 0, empty)]
            resource_code = resource_info[resource_id].get('c_resource_code')
            for index, flag in assigned.items():
                node = index + 1
                first = model.new_bool_var(f'first_{index}_{resource_id}')
                last = model.new_bool_var(f'last_{index}_{resource_id}')
                arcs.extend([(node, node, flag.Not()), (0, node, first), (node, 0, last)])
                if index not in fixed_indices:
                    operation = self._operation(snapshot.tasks[index])
                    # Initial preparation uses the maintained target rule.
                    initial, _ = resolve_transition_minutes(self.db, {}, operation, resource_code, force=True)
                    model.add(setup_sizes[index, resource_id] == initial).only_enforce_if(first)
                selected_arcs[None, index, resource_id] = first
            for left in assigned:
                for right in assigned:
                    if left == right:
                        continue
                    arc = model.new_bool_var(f'next_{left}_{right}_{resource_id}')
                    arcs.append((left + 1, right + 1, arc))
                    selected_arcs[left, right, resource_id] = arc
                    model.add(busy_starts[right] >= ends[left]).only_enforce_if(arc)
                    if right in fixed_indices:
                        continue
                    for left_tools, left_flags in tool_options[left]:
                        for right_tools, right_flags in tool_options[right]:
                            previous = {**self._operation(snapshot.tasks[left]), 'selectedToolInstances': list(left_tools)}
                            current = {**self._operation(snapshot.tasks[right]), 'selectedToolInstances': list(right_tools)}
                            gap, _ = resolve_transition_minutes(self.db, previous, current, resource_code)
                            conditions = [arc, *left_flags, *right_flags]
                            model.add(setup_sizes[right, resource_id] == gap).only_enforce_if(conditions)
                            model.add(work_points[right, resource_id][0] >= work_points[left, resource_id][2]).only_enforce_if(conditions)
                            if gap == 0:
                                model.add(busy_starts[right] == starts[right]).only_enforce_if(conditions)
            model.add_circuit(arcs)

        makespan = model.new_int_var(0, self.horizon, 'unified_makespan')
        model.add_max_equality(makespan, list(ends.values()))
        lateness = []
        priority_completion = []
        for index, task in enumerate(snapshot.tasks):
            operation = self._operation(task)
            grade = normalize_customer_grade(operation.get('customer_grade') or operation.get('customerGrade'))
            grade_weight = CUSTOMER_GRADE_WEIGHTS[grade]
            if operation.get('urgent') or operation.get('isUrgent'):
                grade_weight += 1000
            # 最小化加权完工时间，使急单/高等级客户在同等可行解中优先，
            # 同时保留全局完工时间和交期逾期作为更高层目标。
            priority_completion.append(grade_weight * ends[index])
            if task.due_time:
                due = task.due_time
                if due.tzinfo is None:
                    due = due.replace(tzinfo=timezone.utc)
                due_minute = max(0, int((due - self.started).total_seconds() / 60))
                late = model.new_int_var(0, self.horizon, f'unified_late_{index}')
                model.add(late >= ends[index] - due_minute)
                model.add(late >= 0)
                lateness.append(late)
        model.minimize(100000 * makespan + 1000 * sum(lateness) + sum(priority_completion))

        validation_error = model.validate()
        if validation_error:
            conflicts.append({'code': 'MODEL_INVALID', 'message': 'CP-SAT 模型校验失败', 'detail': validation_error})
            return SolverResult(status='model_invalid', solver_status='model_invalid', conflicts=conflicts, input_snapshot_id=snapshot.snapshot_id, rule_version_id=snapshot.rule_version_id)

        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = self.max_time_seconds
        solver.parameters.num_search_workers = self.workers
        result = solver.solve(model)
        status_map = {
            cp_model.OPTIMAL: 'optimal',
            cp_model.FEASIBLE: 'feasible',
            cp_model.INFEASIBLE: 'infeasible',
            cp_model.MODEL_INVALID: 'model_invalid',
            cp_model.UNKNOWN: 'failed',
        }
        status = status_map.get(result, 'failed')
        if status not in ('optimal', 'feasible'):
            if not conflicts:
                conflicts.append({'code': 'HARD_CONSTRAINT_INFEASIBLE', 'message': '统一 CP-SAT 模型无可行解'})
            return SolverResult(status=status, solver_status=status, objective_value=None, conflicts=conflicts, input_snapshot_id=snapshot.snapshot_id, rule_version_id=snapshot.rule_version_id)

        solved = []
        for index, task in enumerate(snapshot.tasks):
            resource_id = next(resource for resource, flag in choices[index] if solver.value(flag))
            selected_tools = []
            for instances, flags in tool_options.get(index, [(tuple(), tuple())]):
                if flags and all(solver.value(flag) for flag in flags):
                    selected_tools.extend(instances)
                    break
            start = self.started + timedelta(minutes=solver.value(starts[index]))
            end = self.started + timedelta(minutes=solver.value(ends[index]))
            setup_start = self.started + timedelta(minutes=solver.value(busy_starts[index]))
            segments = [{'start': self.started + timedelta(minutes=max(a, solver.value(starts[index]))),
                         'end': self.started + timedelta(minutes=min(b, solver.value(ends[index])))}
                        for a, b in windows_by_resource[resource_id]
                        if min(b, solver.value(ends[index])) > max(a, solver.value(starts[index]))]
            predecessor = next((left for (left, right, rid), arc in selected_arcs.items()
                                if right == index and rid == resource_id and solver.value(arc)), None)
            solved.append({'task_id': task.task_id, 'order_id': task.order_id, 'process_id': task.process_id, 'workshop_code': resource_info[resource_id].get('c_workshop_code'), 'resource_id': resource_id,
                           'start': start, 'end': end, 'quantity': task.remaining_quantity, 'tool_instance_ids': selected_tools,
                           'movable': task.movable, 'processing_minutes': task.duration_minutes, 'work_segments': segments,
                           'setup_start': setup_start, 'setup_minutes': solver.value(setup_sizes[index, resource_id]),
                           'setup_predecessor_task_id': snapshot.tasks[predecessor].task_id if predecessor is not None else None})

        validation = validate_plan(solved)
        if not validation['valid']:
            conflicts.extend(validation['errors'])
            return SolverResult(status='failed', solver_status='validation_failed', tasks=solved, conflicts=conflicts, input_snapshot_id=snapshot.snapshot_id, rule_version_id=snapshot.rule_version_id)
        elapsed = int((datetime.now(timezone.utc) - started_at).total_seconds() * 1000)
        return SolverResult(status=status, solver_status=status, objective_value=solver.objective_value, tasks=solved, conflicts=conflicts, input_snapshot_id=snapshot.snapshot_id, rule_version_id=snapshot.rule_version_id, duration_ms=elapsed)
