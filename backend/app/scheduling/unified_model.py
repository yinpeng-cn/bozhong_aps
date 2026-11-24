"""One CP-SAT model builder shared by primary, rolling and promise planning.

The scenario entry points are responsible for creating a ``PlanningSnapshot``
and a ``ScenarioPolicy``.  This module owns variable creation, resource and
tooling selection, calendars, fixed occupancy, sequence-dependent transitions,
solver status and hard-constraint validation.
"""
from datetime import datetime, timedelta, timezone
from itertools import groupby, product
from math import ceil, floor
from time import monotonic

from .constraint_model import (
    ConstraintService,
    merge_intervals,
    as_constraints,
    eligible_tool_instances,
    load_tool_instances,
    load_tool_process_bindings,
    possible_bound_tool_instances,
    tooling_unavailable_intervals,
    tooling_requirements,
)
from .constraint_validator import validate_plan
from .tooling_outages import saved_tooling_blocks
from .occupancy import fixed_task_facts, timestamp
from .outsource_capacity import SupplierCapacity, assess_outsource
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
        self.base_horizon = self.horizon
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
        facts=fixed_task_facts(row)
        if not facts['resource_id'] or not facts['setup_start'] or not facts['end']:return None
        bs=max(0,floor((facts['setup_start']-started).total_seconds()/60))
        be=min(horizon,ceil((facts['end']-started).total_seconds()/60))
        return facts['resource_id'],bs,be,prefix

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

        operations = {index: self._operation(task) for index, task in enumerate(snapshot.tasks)}
        outsource_rules = {}
        external_lots = {}
        conflicts, warnings = [], []
        order_lead_minutes = {}
        supplier_workdays = {}
        max_horizon = ((datetime.max.date() - self.started.date()).days - 2) * 1440
        for index, task in enumerate(snapshot.tasks):
            operation = operations[index]
            if policy.mode in ('rolling', 'manual_recalculate') and task.movable and not (
                    operation.get('fixed_assignment') or operation.get('fixedAssignment')):
                operation['reprepare_tooling'] = True
            rule = as_constraints(operation['constraints'].get('outsourceRule'))
            outsource_rules[index] = rule
            if not task.movable or operation.get('fixed_assignment') or operation.get('fixedAssignment'):
                continue
            lot, error = assess_outsource(rule, operation, task.remaining_quantity, max_horizon)
            if error:
                code, message = error
                issue = {'code': code, 'taskId': task.task_id, 'processCode': operation.get('process_code'), 'message': message}
                (warnings if rule.get('mode') == '可委外' else conflicts).append(issue)
            elif lot:
                external_lots[index] = lot
                key, minutes, load = lot
                order_lead_minutes[task.order_id] = order_lead_minutes.get(task.order_id, 0) + minutes
                supplier_workdays[key] = supplier_workdays.get(key, 0) + load
        if conflicts:
            return SolverResult(status='infeasible', solver_status='infeasible', conflicts=conflicts, warnings=warnings,
                                input_snapshot_id=snapshot.snapshot_id, rule_version_id=snapshot.rule_version_id)
        self.horizon = self.base_horizon
        if external_lots:
            # Keep the original window for internal work and leave room for
            # external transit, sequential route steps and shared daily quotas.
            extra_days = ceil(2 * max(supplier_workdays.values()))
            planned_horizon = self.horizon + max(order_lead_minutes.values()) + 1440 * extra_days
            self.horizon = min(max_horizon, planned_horizon)
        self.service.horizon = self.horizon
        resources = [dict(row) for row in snapshot.resources] or [dict(row) for row in self.service.resources(require_workshop=True)]
        resources = [row for row in resources if row.get('c_resource_id')]
        resource_ids = [str(row['c_resource_id']) for row in resources]
        resource_info = {str(row['c_resource_id']): row for row in resources}
        def transition_minutes(previous, current, resource_code=None):
            return self.service.transition(previous, current, resource_code)[0]
        model = cp_model.CpModel()
        vendor_capacity = SupplierCapacity(model, self.started, self.horizon)
        external_choices, discretionary_choices = {}, []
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
        tooling = load_tool_instances(self.db, started=self.started)
        tool_bindings = load_tool_process_bindings(self.db)
        tool_requirements = [tooling_requirements(self._operation(task), tool_bindings) for task in snapshot.tasks]
        def bind_instance_device(index, instance, flag):
            allowed = tool_device_options.get(index, {}).get(str(instance), set())
            model.add(flag <= sum(selected for rid,selected in choices[index] if rid in allowed))
        # Union fixed occupancy and outages: overlaps among immutable facts
        # must not make otherwise free capacity after recovery infeasible.
        fixed_resource_blocks={rid:list(self.service.unavailable_blocks(rid)) for rid in resource_ids}
        fixed_tool_blocks={}
        for instance_id in sorted({instance for values in tooling.values() for instance in values}):
            fixed_tool_blocks[str(instance_id)]=tooling_unavailable_intervals(self.db,instance_id,self.started,self.horizon)
        formal_rows=[row for row in snapshot.formal_occupancy if row.get('c_task_status')!='cancelled']
        inherited = [row['c_task_id'] for row in formal_rows if row.get('c_task_id')
                     and row.get('c_task_status') in ('planned','ready','paused')]
        if inherited:
            issues = [{'code':'TOOLING_UNAVAILABLE','taskId':task_id,'message':message}
                      for task_id,message in saved_tooling_blocks(self.db, inherited).items()]
            if issues and policy.persist_result:
                return SolverResult(status='infeasible', solver_status='infeasible', conflicts=issues, warnings=warnings,
                                    input_snapshot_id=snapshot.snapshot_id, rule_version_id=snapshot.rule_version_id)
            warnings.extend(issues)
        for row in formal_rows:
            vendor_capacity.add_formal(row)
        formal_facts=[fixed_task_facts(row) for row in formal_rows]
        for facts in formal_facts:
            details = facts['details']
            returned = details.get('returnedAt') if details.get('processingMode') == 'outsource' else None
            try:
                facts['release'] = timestamp(returned) if returned else facts['end']
            except (TypeError, ValueError):
                facts['release'] = facts['end']
        for row_index,row in enumerate(formal_rows):
            fixed=self._fixed_interval(model,self.started,self.horizon,dict(row),f'formal_{row_index}')
            facts=formal_facts[row_index]
            if fixed:
                rid,bs,be,_=fixed
                if be>bs:
                    formal_operation = {
                        'product_id':row.get('c_product_id'),
                        'process_code':row.get('c_process_code'),
                        'constraints':facts['details'].get('routeConstraints', row.get('j_process_constraints') or row.get('_constraints')),
                    }
                    reserved_tools = facts['tool_instance_ids']
                    if not reserved_tools:
                        required, groups = tooling_requirements(formal_operation)
                        if required or groups:
                            conflicts.append({'code':'FORMAL_TOOLING_FACTS_MISSING','taskId':facts['task_id'],
                                              'message':'正式任务缺少物理工装占用记录，请确认工装并重新排程'})
                            model.add(False)
                        else:
                            reserved_tools = possible_bound_tool_instances(
                                self.db, tooling, tool_bindings, formal_operation, resource_info.get(str(rid)))
                    fixed_resource_blocks.setdefault(str(rid),[]).append((bs,be))
                    for tool in reserved_tools:
                        fixed_tool_blocks.setdefault(str(tool),[]).append((bs,be))
        for rid,blocks in fixed_resource_blocks.items():
            for number,(bs,be) in enumerate(merge_intervals(blocks)):
                intervals_by_resource.setdefault(rid,[]).append(model.new_fixed_size_interval_var(bs,be-bs,f'fixed_resource_{rid}_{number}'))
        for tool,blocks in fixed_tool_blocks.items():
            for number,(bs,be) in enumerate(merge_intervals(blocks)):
                tool_intervals.setdefault(tool,[]).append(model.new_fixed_size_interval_var(bs,be-bs,f'fixed_tool_{tool}_{number}'))

        for index, task in enumerate(snapshot.tasks):
            operation = operations[index]
            duration = max(1, int(task.duration_minutes))
            resource_duration_map = operation.get('resource_duration_minutes') or operation.get('resourceDurationMinutes') or {}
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
            spans[index] = model.new_int_var(0 if index in external_lots else 1, self.horizon - lower, f'unified_span_{index}')
            model.add(spans[index] == ends[index] - busy_starts[index])
            if fixed:
                # Execution facts remain at their original timestamps, even
                # when the task has already started before this solve.
                model.add(starts[index] == fixed_bs)
                model.add(ends[index] == fixed_be)
                model.add(busy_starts[index] == fixed_bs)
                if fixed_be <= fixed_bs:
                    model.add(False)
            rule = outsource_rules[index]
            external = None
            if index in external_lots:
                key, lead_minutes, load = external_lots[index]
                external = model.new_bool_var(f'outsource_{index}')
                external_choices[index] = external
                if rule['mode'] == '可委外':
                    discretionary_choices.append(external)
                model.add(busy_starts[index] == starts[index]).only_enforce_if(external)
                model.add(ends[index] == starts[index] + lead_minutes).only_enforce_if(external)
                vendor_capacity.add_lot(key, load, starts[index], external, index)
            if not fixed and (rule.get('mode') == '必须委外' or operation['constraints'].get('inhouseUnavailable')):
                candidates = []
            else:
                resource_operation = operation
                if rule and operation['constraints'].get('outsourceRequired'):
                    resource_operation = {**operation, 'constraints': {**operation['constraints'], 'outsourceRequired': False}}
                candidates = self.service.candidate_resources(resource_operation, task.product_id, resources)
                # Old explicit resource-only outsourcing requests keep their
                # resource filter. A normal internal route uses plant resources.
                if not fixed and not (not rule and operation['constraints'].get('outsourceRequired')):
                    candidates = [r for r in candidates if not any(
                        as_constraints(r.get('j_capability_data')).get(k) for k in ('outsource', 'isOutsource', 'outsourceCapable'))]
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
                    selected_duration = resource_duration_map.get(str(resource_id), resource_duration_map.get(str(resource_info[resource_id].get('c_resource_code'))))
                    try:
                        selected_duration = max(1, int(selected_duration)) if selected_duration is not None else duration
                    except (TypeError, ValueError):
                        selected_duration = duration
                    model.add(work_end == work_start + selected_duration).only_enforce_if(selected)
                    model.add(work_start == work_setup + setup_size).only_enforce_if(selected)
                    model.add(starts[index] >= busy_starts[index]).only_enforce_if(selected)
            internal_selection = sum(flag for _, flag in choices[index])
            if not choices[index] and external is None:
                conflicts.append({'code': 'RESOURCE_CAPABILITY_MISMATCH', 'taskId': task.task_id, 'processCode': operation.get('process_code'), 'message': '没有具备该工序能力的可用设备'})
                model.add(False)
            else:
                model.add(internal_selection + (external if external is not None else 0) == 1)

            if external is None and candidates and not any(windows_by_resource[rid] for rid in candidates):
                conflicts.append({'code':'WORKSHOP_CALENDAR_UNAVAILABLE','taskId':task.task_id,
                    'workshopCodes':sorted({str(resource_info[rid].get('c_workshop_code') or '') for rid in candidates}),'message':'候选设备所属车间在排程窗口内没有可用工作日历'})

            required, groups = tool_requirements[index]
            # Tool eligibility depends on the device actually selected, not on
            # a process default. Keep one global interval per physical instance.
            operation_tool_instances = {}
            tool_device_options[index] = {}
            if required or groups:
                requested = {tool: tooling[tool] for tool in required.union(*groups) if tool in tooling}
                for rid in candidates:
                    resource = resource_info[rid]
                    scoped = {**operation, 'workshop_code':resource.get('c_workshop_code'),
                              'resource_code':resource.get('c_resource_code') or rid, 'resource_id':rid}
                    for key, instances in eligible_tool_instances(self.db, requested, scoped).items():
                        operation_tool_instances.setdefault(key, set()).update(instances)
                        for instance in instances:
                            tool_device_options[index].setdefault(str(instance), set()).add(rid)
            selection_groups = []
            instance_flags = {}
            for group in [{tool} for tool in sorted(required)] + groups:
                flags = []
                for instance in sorted({i for tool in group for i in operation_tool_instances.get(tool, ())}):
                    if instance not in instance_flags:
                        flag = model.new_bool_var(f'unified_tool_{index}_{instance}')
                        instance_flags[instance] = flag
                        tool_intervals.setdefault(instance, []).append(
                            model.new_optional_interval_var(busy_starts[index], spans[index], ends[index], flag,
                                                            f'unified_tool_interval_{index}_{instance}')
                        )
                        bind_instance_device(index, instance, flag)
                    flags.append((instance, instance_flags[instance]))
                if not flags and external is None:
                    conflicts.append({'code': 'TOOLING_UNAVAILABLE', 'taskId': task.task_id,
                                      'toolIds': sorted(group),
                                      'message': '工序缺少与候选设备及车间匹配的可用工装实例'})
                    model.add(False)
                else:
                    model.add(sum(flag for _, flag in flags) == internal_selection)
                selection_groups.append(flags)
            tool_options[index] = [
                (tuple(dict.fromkeys(instance for instance, _ in selected)), tuple(flag for _, flag in selected))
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

        vendor_capacity.bind()
        self.service.bind_no_overlap(model, intervals_by_resource)
        self.service.bind_no_overlap(model, tool_intervals)

        # Keep process edges across the movable/inherited boundary, including
        # predecessors on another device and successors already frozen in place.
        by_order={}
        for index,task in enumerate(snapshot.tasks):
            sequence=self._operation(task).get('sequence',0)
            by_order.setdefault(task.order_id,[]).append((sequence,index,None))
        for facts in formal_facts:
            if facts['order_id'] and facts['sequence'] is not None and facts['start'] and facts['end']:
                by_order.setdefault(facts['order_id'],[]).append((facts['sequence'],None,facts))
        for chain in by_order.values():
            chain.sort(key=lambda item:(item[0],item[1] is not None))
            groups = [list(items) for _, items in groupby(chain, key=lambda item: item[0])]
            for previous, following in zip(groups, groups[1:]):
                for left, right in product(previous, following):
                    _,li,lf=left;_,ri,rf=right
                    if li is not None and ri is not None:model.add(starts[ri]>=ends[li])
                    elif li is not None:model.add(ends[li]<=floor((rf['start']-self.started).total_seconds()/60))
                    elif ri is not None:model.add(starts[ri]>=ceil((lf['release']-self.started).total_seconds()/60))

        explicit_edges,missing_predecessors=predecessor_edges(snapshot.tasks)
        formal_by_id={f['task_id']:f for f in formal_facts}
        task_indices={t.task_id:i for i,t in enumerate(snapshot.tasks)}
        for missing in missing_predecessors:
            external=formal_by_id.get(missing['predecessorTaskId'])
            if external and external['release']:
                model.add(starts[task_indices[missing['taskId']]]>=ceil((external['release']-self.started).total_seconds()/60))
            else:
                conflicts.append({'code':'PREDECESSOR_TASK_NOT_FOUND',**missing,'message':'任务显式前置任务不存在，禁止忽略依赖关系'})
                model.add(False)
        for left,right in explicit_edges:model.add(starts[right]>=ends[left])

        # Immutable tasks are circuit boundaries too: a new task must use the
        # actual previous product/tooling when calculating its preparation.
        # Coalesce overlapping immutable history into a single boundary so old
        # conflicts do not consume the recovered capacity twice.
        entry_operations = dict(operations)
        node_task_ids = {i:t.task_id for i,t in enumerate(snapshot.tasks)}
        entry_tools = {}
        initial_fixed_indices = set()
        fixed_offsets = {}
        formal_by_resource = {}
        for row,facts in zip(formal_rows,formal_facts):
            if facts['resource_id'] in resource_info and facts['setup_start'] and facts['end']:
                formal_by_resource.setdefault(facts['resource_id'],[]).append((facts,dict(row)))
        for rid,items in formal_by_resource.items():
            groups=[]
            for facts,row in sorted(items,key=lambda item:item[0]['setup_start']):
                if groups and facts['setup_start'] < max(f['end'] for f,_ in groups[-1]):
                    groups[-1].append((facts,row))
                else:groups.append([(facts,row)])
            prior=[g for g in groups if max(f['end'] for f,_ in g)<=self.started]
            future=[g for g in groups if min(f['setup_start'] for f,_ in g)>=self.started+timedelta(minutes=self.horizon)]
            relevant=[g for g in groups if g not in prior and g not in future]
            if prior:relevant.insert(0,prior[-1])
            if future:relevant.append(future[0])
            for group in relevant:
                first,first_row=min(group,key=lambda item:item[0]['setup_start'])
                last,last_row=max(group,key=lambda item:item[0]['end'])
                index=len(operations)
                fixed_offsets[index]=((first['setup_start']-self.started).total_seconds()/60,(last['end']-self.started).total_seconds()/60)
                def operation(row):
                    facts_details = as_constraints(row.get('j_schedule_details'))
                    return {'product_id':row.get('c_product_id'), 'process_code':row.get('c_process_code'),
                            'reprepare_tooling':facts_details.get('toolingReprepared', False),
                            'constraints':{**as_constraints(facts_details.get('routeConstraints', row.get('j_process_constraints') or row.get('_constraints'))),
                                           **(facts_details.get('routeTiming') or {})}}
                operations[index]=operation(last_row)
                entry_operations[index]=operation(first_row)
                node_task_ids[index]=last['task_id']
                entry_tools[index]=[(tuple(first['tool_instance_ids']),tuple())]
                tool_options[index]=[(tuple(last['tool_instance_ids']),tuple())]
                flag=model.new_constant(1)
                choices[index]=[(rid,flag)]
                fixed_indices.add(index)
                if first['setup_start']>=self.started and first_row.get('_original_predecessor_task_id'):initial_fixed_indices.add(index)
                starts[index]=model.new_constant(floor((first['start']-self.started).total_seconds()/60))
                busy_starts[index]=model.new_constant(floor((first['setup_start']-self.started).total_seconds()/60))
                ends[index]=model.new_constant(ceil((last['end']-self.started).total_seconds()/60))
                windows=windows_by_resource[rid]
                work_points[index,rid]=tuple(model.new_constant(working_minute(windows,p)) for p in
                    (floor((first['setup_start']-self.started).total_seconds()/60),
                     floor((first['start']-self.started).total_seconds()/60),
                     ceil((last['end']-self.started).total_seconds()/60)))
                # A fixed successor keeps its saved preparation reservation.
                # Insertion requiring a larger reservation must be rescheduled.
                prep_span=max(1,ceil((first['start']-first['setup_start']).total_seconds()/60))
                prep_service=ConstraintService(self.db,first['setup_start'],prep_span)
                prep_windows=working_windows(prep_service.calendar_blocks(resource_info[rid]),prep_span)
                setup_sizes[index,rid]=model.new_constant(floor(working_minute(prep_windows,
                    (first['start']-first['setup_start']).total_seconds()/60)))

        # A circuit describes the *adjacent* tasks on each machine. Applying
        # a transition to every pair incorrectly charges non-adjacent changes.
        for resource_id in resource_ids:
            assigned = {i: flag for i, options in choices.items() for rid, flag in options if rid == resource_id}
            if not assigned:
                continue
            immutable_order=sorted((i for i in assigned if i in fixed_offsets),key=lambda i:fixed_offsets[i][0])
            immutable_next=dict(zip(immutable_order,immutable_order[1:]))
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
                    operation = operations[index]
                    # Initial preparation uses the maintained target rule.
                    for tools, flags in tool_options[index]:
                        initial = transition_minutes({}, {**operation, 'selectedToolInstances': list(tools)}, resource_code)
                        model.add(setup_sizes[index, resource_id] == initial).only_enforce_if([first, *flags])
                elif index in initial_fixed_indices:
                    initial=transition_minutes({},entry_operations[index],resource_code)
                    model.add(setup_sizes[index,resource_id]>=initial).only_enforce_if(first)
                selected_arcs[None, index, resource_id] = first
            for left in assigned:
                for right in assigned:
                    if left == right:
                        continue
                    # Immutable blocks already have a fixed chronological
                    # order. Skipping one cannot yield a feasible circuit.
                    if left in fixed_offsets and right in fixed_offsets and immutable_next.get(left)!=right:
                        continue
                    if left in fixed_offsets and right not in fixed_offsets and fixed_offsets[left][1]>=self.horizon:
                        continue
                    if right in fixed_offsets and left not in fixed_offsets and fixed_offsets[right][0]<=0:
                        continue
                    arc = model.new_bool_var(f'next_{left}_{right}_{resource_id}')
                    arcs.append((left + 1, right + 1, arc))
                    selected_arcs[left, right, resource_id] = arc
                    model.add(busy_starts[right] >= ends[left]).only_enforce_if(arc)
                    if left in fixed_indices and right in fixed_indices:
                        continue
                    for left_tools, left_flags in tool_options[left]:
                        for right_tools, right_flags in entry_tools.get(right,tool_options[right]):
                            previous = {**operations[left], 'selectedToolInstances': list(left_tools)}
                            current = {**entry_operations[right], 'selectedToolInstances': list(right_tools)}
                            gap = transition_minutes(previous, current, resource_code)
                            conditions = [arc, *left_flags, *right_flags]
                            if right in fixed_indices:
                                model.add(setup_sizes[right, resource_id] >= gap).only_enforce_if(conditions)
                                continue
                            model.add(setup_sizes[right, resource_id] == gap).only_enforce_if(conditions)
                            model.add(work_points[right, resource_id][0] >= work_points[left, resource_id][2]).only_enforce_if(conditions)
                            if gap == 0:
                                model.add(busy_starts[right] == starts[right]).only_enforce_if(conditions)
            model.add_circuit(arcs)

        makespan = model.new_int_var(0, self.horizon, 'unified_makespan')
        model.add_max_equality(makespan, [ends[i] for i in range(len(snapshot.tasks))])
        lateness = []
        order_due_tasks = {}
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
                order_due_tasks.setdefault(task.order_id, []).append(late)
        scheduling_objective = 100000 * makespan + 1000 * sum(lateness) + sum(priority_completion)
        reported_objective = scheduling_objective
        preferences = []
        for i in range(len(snapshot.tasks)):
            preferred = operations[i]['constraints'].get('preferredResource')
            if preferred:
                preferences.extend(flag for rid, flag in choices[i]
                                   if preferred not in (rid, resource_info[rid].get('c_resource_code')))
        if preferences:
            # Use the preferred machine only when the production objective ties.
            scheduling_objective = (len(snapshot.tasks) + 1) * scheduling_objective + sum(preferences)
        model.minimize(scheduling_objective)

        validation_error = model.validate()
        if validation_error:
            conflicts.append({'code': 'MODEL_INVALID', 'message': 'CP-SAT 模型校验失败', 'detail': validation_error})
            return SolverResult(status='model_invalid', solver_status='model_invalid', conflicts=conflicts, input_snapshot_id=snapshot.snapshot_id, rule_version_id=snapshot.rule_version_id)

        if discretionary_choices:
            # Measure delivery at order completion. Counting each individual
            # late operation would outsource upstream work even when it does
            # nothing to improve the customer's delivery date.
            order_lateness = []
            for order_id, late_tasks in order_due_tasks.items():
                order_late = model.new_int_var(0, self.horizon, f'order_late_{order_id}')
                model.add_max_equality(order_late, late_tasks)
                order_lateness.append(order_late)
            solver, result = self._choose_outsourcing(model, sum(order_lateness), discretionary_choices,
                                                       scheduling_objective, warnings)
        else:
            solver = self._new_solver(self.max_time_seconds)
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
                if result == cp_model.UNKNOWN:
                    conflicts.append({'code':'SOLVER_TIMEOUT', 'message':'求解时限内未找到可验证的排程方案'})
                elif external_lots and result == cp_model.INFEASIBLE:
                    conflicts.append({'code':'OUTSOURCE_PLAN_INFEASIBLE', 'message':'设备、外协渠道日承接能力、委外提前期和工序顺序下无可行计划'})
                else:
                    conflicts.append({'code': 'HARD_CONSTRAINT_INFEASIBLE', 'message': '统一 CP-SAT 模型无可行解'})
            return SolverResult(status=status, solver_status=status, objective_value=None, conflicts=conflicts + warnings,
                                input_snapshot_id=snapshot.snapshot_id, rule_version_id=snapshot.rule_version_id)

        solved = []
        for index, task in enumerate(snapshot.tasks):
            operation = operations[index]
            start = self.started + timedelta(minutes=solver.value(starts[index]))
            end = self.started + timedelta(minutes=solver.value(ends[index]))
            if index in external_choices and solver.value(external_choices[index]):
                solved.append({'route_snapshot': operation.get('route_snapshot') or {},
                               'task_id': task.task_id, 'order_id': task.order_id, 'process_id': task.process_id,
                               'processing_mode': 'outsource', 'outsource_rule': outsource_rules[index],
                               'workshop_code': None, 'resource_id': None, 'quantity': task.remaining_quantity,
                               'start': start, 'end': end, 'movable': task.movable, 'work_segments': [],
                               'processing_minutes': external_lots[index][1], 'tool_instance_ids': [],
                               'setup_start': start, 'setup_minutes': 0, 'setup_predecessor_task_id': None})
                continue
            resource_id = next(resource for resource, flag in choices[index] if solver.value(flag))
            selected_tools = []
            for instances, flags in tool_options.get(index, [(tuple(), tuple())]):
                if flags and all(solver.value(flag) for flag in flags):
                    selected_tools.extend(instances)
                    break
            setup_start = self.started + timedelta(minutes=solver.value(busy_starts[index]))
            segments = [{'start': self.started + timedelta(minutes=max(a, solver.value(starts[index]))),
                         'end': self.started + timedelta(minutes=min(b, solver.value(ends[index])))}
                        for a, b in windows_by_resource[resource_id]
                        if min(b, solver.value(ends[index])) > max(a, solver.value(starts[index]))]
            predecessor = next((left for (left, right, rid), arc in selected_arcs.items()
                                if right == index and rid == resource_id and solver.value(arc)), None)
            solved_duration = (operation.get('resource_duration_minutes') or {}).get(str(resource_id), (operation.get('resource_duration_minutes') or {}).get(str(resource_info[resource_id].get('c_resource_code')), task.duration_minutes))
            solved.append({'timing_constraints': operation['constraints'], 'route_snapshot': operation.get('route_snapshot') or {},
                           'reprepare_tooling':bool(operation.get('reprepare_tooling') and selected_tools),
                           'task_id': task.task_id, 'order_id': task.order_id, 'process_id': task.process_id, 'workshop_code': resource_info[resource_id].get('c_workshop_code'), 'resource_id': resource_id,
                           'processing_mode':'inhouse', 'start': start, 'end': end, 'quantity': task.remaining_quantity, 'tool_instance_ids': selected_tools,
                           'movable': task.movable, 'processing_minutes': int(solved_duration or task.duration_minutes), 'work_segments': segments,
                           'setup_start': setup_start, 'setup_minutes': solver.value(setup_sizes[index, resource_id]),
                           'setup_predecessor_task_id': node_task_ids[predecessor] if predecessor is not None else None})

        validation = validate_plan(solved)
        if not validation['valid']:
            conflicts.extend(validation['errors'])
            return SolverResult(status='failed', solver_status='validation_failed', tasks=solved, conflicts=conflicts, input_snapshot_id=snapshot.snapshot_id, rule_version_id=snapshot.rule_version_id)
        elapsed = int((datetime.now(timezone.utc) - started_at).total_seconds() * 1000)
        return SolverResult(status=status, solver_status=status, objective_value=solver.value(reported_objective), tasks=solved,
                            conflicts=conflicts, warnings=warnings, input_snapshot_id=snapshot.snapshot_id,
                            rule_version_id=snapshot.rule_version_id, duration_ms=elapsed)

    def _new_solver(self, seconds):
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = seconds
        solver.parameters.num_search_workers = self.workers
        return solver

    def _choose_outsourcing(self, model, lateness, optional, scheduling_objective, warnings):
        deadline = monotonic() + self.max_time_seconds
        count = sum(optional)
        # First establish whether the factory can meet the due dates with all
        # discretionary work kept in-house. Mandatory external lots stay active.
        model.add_assumptions([flag.Not() for flag in optional])
        model.minimize(lateness)
        baseline = self._new_solver(self.max_time_seconds * .4)
        baseline_status = baseline.solve(model)
        model.clear_assumptions()
        feasible = (cp_model.OPTIMAL, cp_model.FEASIBLE)
        best, status = baseline, baseline_status
        if baseline_status in feasible:
            baseline_late = baseline.value(lateness)
            # A proven positive lower bound already certifies factory lateness,
            # even if the time limit interrupted the search for its exact value.
            proved_late = max(0, ceil(baseline.best_objective_bound - 1e-6))
            if baseline_late == 0 or not proved_late:
                model.add(count == 0)
                model.add(lateness <= baseline_late)
                if baseline_late:
                    warnings.append({'code':'OUTSOURCE_BASELINE_UNPROVEN', 'message':'时限内未能证明厂内无法按期，保留自制安排'})
                model.minimize(scheduling_objective)
                refinement = self._new_solver(max(.001, deadline - monotonic()))
                refined_status = refinement.solve(model)
                if refined_status in feasible:
                    return refinement, refined_status if baseline_late == 0 else cp_model.FEASIBLE
                return best, cp_model.FEASIBLE
            # If outsourcing cannot improve the best internal delivery dates,
            # retain the self-manufacturing baseline.
            better_delivery = model.new_bool_var('requires_delivery_improvement')
            model.add(lateness < proved_late).only_enforce_if(better_delivery)
            model.add_assumption(better_delivery)
        elif baseline_status != cp_model.INFEASIBLE:
            # UNKNOWN is not evidence that a customer order requires outsourcing.
            model.add(count == 0)
            model.minimize(lateness)
            retry = self._new_solver(max(.001, deadline - monotonic()))
            retry_status = retry.solve(model)
            if retry_status in feasible:
                warnings.append({'code':'OUTSOURCE_BASELINE_TIMEOUT', 'message':'厂内交期比较超时，保留已验证的自制方案'})
                return retry, cp_model.FEASIBLE
            return retry, retry_status
        # Each minute saved outranks the number of discretionary lots. At equal
        # delivery dates the plan therefore consumes the fewest external lots.
        delivery_objective = lateness * (len(optional) + 1) + count
        model.minimize(delivery_objective)
        mixed = self._new_solver(max(.001, (deadline - monotonic()) * .7))
        mixed_status = mixed.solve(model)
        model.clear_assumptions()
        if mixed_status in feasible:
            best, status = mixed, mixed_status
            model.add(delivery_objective <= mixed.value(delivery_objective))
        elif baseline_status in feasible:
            model.add(count == 0)
            model.add(lateness <= baseline_late)
            status = cp_model.OPTIMAL if mixed_status == cp_model.INFEASIBLE and baseline_status == cp_model.OPTIMAL else cp_model.FEASIBLE
        else:
            if mixed_status != cp_model.UNKNOWN:
                return mixed, mixed_status
            retry = self._new_solver(max(.001, deadline - monotonic()))
            return retry, retry.solve(model)
        model.minimize(scheduling_objective)
        refinement = self._new_solver(max(.001, deadline - monotonic()))
        refined_status = refinement.solve(model)
        if refined_status in feasible:
            return refinement, cp_model.OPTIMAL if status == refined_status == cp_model.OPTIMAL else cp_model.FEASIBLE
        return best, cp_model.FEASIBLE
