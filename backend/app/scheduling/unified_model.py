"""One CP-SAT model builder shared by primary, rolling and promise planning.

The scenario entry points are responsible for creating a ``PlanningSnapshot``
and a ``ScenarioPolicy``.  This module owns variable creation, resource and
tooling selection, calendars, fixed occupancy, sequence-dependent transitions,
solver status and hard-constraint validation.
"""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from itertools import groupby, product
from math import ceil, floor
from time import monotonic

from .constraint_model import (
    ConstraintService, TRANSITION_FIELDS, tooling_keys,
    merge_intervals,
    as_constraints,
    describe_tooling_conflicts,
    eligible_tool_instances, matched_tool_groups, optional_route_tooling,
    load_tool_instances,
    load_tool_process_bindings,
    possible_bound_tool_instances,
    tooling_unavailable_intervals,
    tooling_requirements,
)
from .constraint_validator import validate_plan
from .tooling_outages import editable_inherited_tooling, saved_tooling_blocks
from .occupancy import fixed_task_facts, timestamp
from .outsource_capacity import SupplierCapacity, assess_outsource
from .outsource_inputs import device_bindings, device_changeovers
from .planning_models import PlanningSnapshot, ScenarioPolicy
from .schedule_seed import primary_placements, verify_placements
from .solver_result import SolverResult
from app.services.customer_grade import CUSTOMER_GRADE_WEIGHTS, normalize_customer_grade
from app.services.process_wait import inherited_process_wait_minutes, process_wait_minutes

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
    if len(windows) == 1:
        begin, end = windows[0]
        model.add_linear_constraint(wall, begin + int(finish), end - int(not finish)).only_enforce_if(selected)
        model.add(work == wall - begin).only_enforce_if(selected)
        return
    # A shift repeated every day (or every week) has the same linear map on
    # each occurrence. One integer selects the occurrence without introducing
    # three reified constraints per date for every endpoint of every task.
    groups = []
    index = 0
    while index < len(windows):
        begin, end = windows[index]
        width = end - begin
        stop = index + 1
        stride = windows[stop][0] - begin if stop < len(windows) else 0
        while stop < len(windows):
            left, right = windows[stop]
            if right - left != width or left != begin + (stop - index) * stride:
                break
            stop += 1
        groups.append((begin, width, stride, stop - index))
        index = stop

    flags, elapsed = [], 0
    for group, (begin, width, stride, count) in enumerate(groups):
        flag = selected if len(groups) == 1 else model.new_bool_var(f'{name}_{group}')
        flags.append(flag)
        occurrence = model.new_int_var(0, count - 1, f'{name}_{group}_shift') if count > 1 else 0
        shift_start = begin + stride * occurrence
        model.add(wall >= shift_start + int(finish)).only_enforce_if(flag)
        model.add(wall <= shift_start + width - int(not finish)).only_enforce_if(flag)
        model.add(work == elapsed + wall - begin - (stride - width) * occurrence).only_enforce_if(flag)
        elapsed += count * width
    if len(groups) != 1:
        model.add(sum(flags) == selected)


class MachineTransitions:
    """Share identical transition inputs and certify when a target ignores its predecessor."""
    def __init__(self, service, code, assigned, operations, entries, tools, entry_tools, has_openings):
        self.service = service
        self.code = code
        self.has_openings = has_openings
        self.profiles = [{}]
        keys = {}
        def options(row, choices):
            result = []
            for tool_ids, flags in choices:
                candidate = {**row, 'selectedToolInstances': list(tool_ids)}
                cfg = as_constraints(candidate.get('constraints') or candidate.get('_constraints'))
                product_id = candidate.get('product_id', candidate.get('c_product_id'))
                process = candidate.get('process_code') or candidate.get('c_process_code') or candidate.get('process_name') or candidate.get('c_process_name')
                setup = candidate.get('resource_setup_minutes') or candidate.get('resourceSetupMinutes') or {}
                changeover = candidate.get('resource_changeover_minutes') or {}
                key = (product_id, process, frozenset(tooling_keys(candidate)), bool(candidate.get('reprepare_tooling')),
                       'processPrepMinutes' in cfg, cfg.get('processPrepMinutes'), setup.get(str(code)), changeover.get(str(code)),
                       tuple(cfg.get(k) for k in TRANSITION_FIELDS))
                if key not in keys:
                    keys[key] = len(self.profiles)
                    self.profiles.append(candidate)
                result.append((keys[key], flags))
            return result
        self.exit = {i:options(operations[i],tools[i]) for i in assigned}
        self.entry = {i:options(entries[i],entry_tools[i]) if i in entry_tools else self.exit[i] for i in assigned}
        self.previous = {p for items in self.exit.values() for p,_ in items}
        def gap(before, after):
            left, right = self.profiles[before], self.profiles[after]
            regular = service.transition(left, right, code)[0]
            opening = service.transition(left, right, code, opening=True)[0] if has_openings and regular else regular
            return regular, opening
        self.gap = lru_cache(maxsize=32768)(gap)
        self.independent = lru_cache(maxsize=None)(self._independent)
        self.previous_defaults = {}
        for k in TRANSITION_FIELDS:
            self.previous_defaults[k] = max(0, *(float(as_constraints(self.profiles[p].get('constraints') or
                self.profiles[p].get('_constraints')).get(k) or 0) for p in self.previous))

    def _independent(self, target):
        initial = self.gap(0, target)
        lookup = self.service.transition_lookup
        row = self.profiles[target]
        if lookup is not None and not lookup.has_matrix(self.code):
            cfg = as_constraints(row.get('constraints') or row.get('_constraints'))
            prep = max(0, ceil(float(cfg.get('processPrepMinutes', cfg.get('setupMinutes')) or 0)))
            fallback = {k: max(0, float(cfg[k])) if cfg.get(k) else self.previous_defaults[k]
                        for k in TRANSITION_FIELDS if k != 'setupMinutes'}
            upper = sum(fallback.values())
            opening_upper = sum(fallback[k] for k in ('trialMinutes','cleaningMinutes','lineClearMinutes'))
            process = row.get('process_code') or row.get('c_process_code') or row.get('process_name') or row.get('c_process_name')
            debug = lookup.debug_row(row.get('product_id',row.get('c_product_id')), process, self.code)
            debug_minutes = float(debug.get('n_debug_minutes') or 0) if debug else 0
            change = initial[0] - prep
            at_open = initial[1] if self.has_openings else change
            reinstall = row.get('reprepare_tooling') and tooling_keys(row)
            if (int(debug_minutes) <= at_open == 0 and int(opening_upper) == 0
                    and ((change == 0 and int(upper) == 0) or (reinstall and int(upper) < change))):
                return initial
        # An exact comparison also catches equal applicable matrix rows, tools with
        # zero changeover and small heterogeneous pools. For large uncertified pools
        # leave the original adjacent-machine circuit intact.
        if len(self.previous) <= 64 and all(self.gap(p,target) == initial for p in self.previous):
            return initial
        return None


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

    def _repair_inherited_tooling(self, rows, resources, tooling, tool_bindings, bindings, blocked):
        """Rematch unavailable tools within the machine and time already reserved."""
        def operation(row, tools=(), *, optional=True):
            saved = as_constraints(row.get('j_schedule_details'))
            constraints = {**as_constraints(saved.get('routeConstraints',
                row.get('j_process_constraints') or row.get('_constraints'))), **(saved.get('routeTiming') or {})}
            if optional or saved.get('toolingOptional'):
                constraints['toolingOptional'] = True
            return {'product_id': row.get('c_product_id'), 'process_code': row.get('c_process_code'),
                    'process_name': row.get('c_process_name'), 'selectedToolInstances': list(tools),
                    'reprepare_tooling': saved.get('toolingReprepared', False),
                    'resource_changeover_minutes': device_changeovers(bindings.get(row.get('c_process_code'), ())),
                    'constraints': constraints}

        candidates = []
        facts = {}
        for row in rows:
            fact = fixed_task_facts(row)
            task = fact['task_id']
            facts[id(row)] = fact
            if not row.get('c_task_id') or row.get('c_task_status') not in ('planned', 'ready') or not (
                    fact['resource_id'] and fact['setup_start'] and fact['end']):
                continue
            stored = as_constraints(row.get('j_schedule_details'))
            missing_history = ('routeConstraints' not in stored and not stored.get('toolInstanceIds')
                               and not stored.get('toolingOptional')
                               and any(tooling_requirements(operation(row, optional=False), tool_bindings)))
            if task in blocked or missing_history:
                candidates.append(row)
        editable = editable_inherited_tooling(self.db, candidates)
        if not editable:
            return {}

        reservations, machines = defaultdict(list), defaultdict(list)
        for row in rows:
            task = row.get('c_task_id')
            fact = facts[id(row)]
            if not fact['setup_start'] or not fact['end'] or not fact['resource_id']:
                continue
            machines[fact['resource_id']].append(row)
            if task in editable:
                continue
            tools = fact['tool_instance_ids']
            if not tools and 'routeConstraints' not in (row.get('j_schedule_details') or {}):
                tools = possible_bound_tool_instances(self.db, tooling, tool_bindings, operation(row, optional=False),
                                                      resources.get(fact['resource_id']))
            for tool in tools:
                reservations[tool].append((fact['setup_start'], fact['end']))

        previous, following = {}, {}
        for chain in machines.values():
            chain.sort(key=lambda row: (facts[id(row)]['setup_start'], facts[id(row)]['task_id']))
            for before, after in zip(chain, chain[1:]):
                previous[id(after)] = before
                following[id(before)] = after

        def fits_setup(before, after, proposed, resource):
            current = facts[id(after)]
            if current['end'] <= self.started:
                return True
            prep_start = current['setup_start']
            span = (current['start'] - prep_start).total_seconds() / 60
            service = ConstraintService(self.db, prep_start, max(1, ceil(span)))
            before_op = operation(before, proposed.get(id(before), facts[id(before)]['tool_instance_ids'])) if before else {}
            after_op = operation(after, proposed.get(id(after), current['tool_instance_ids']))
            required, _ = self.service.transition(before_op, after_op, resource.get('c_resource_code'),
                                                  opening=0 in service.shift_openings(resource))
            return required <= working_minute(working_windows(service.calendar_blocks(resource), service.horizon), span)

        repairs = {}
        for row in sorted(candidates, key=lambda row: (facts[id(row)]['setup_start'], row['c_task_id'])):
            task = row['c_task_id']
            if task not in editable:
                continue
            fact = facts[id(row)]
            begin, end = fact['setup_start'], fact['end']
            resource = resources.get(fact['resource_id'])
            selected = set()
            if resource and begin >= self.started:
                op = operation(row, optional=False)
                required, alternatives = tooling_requirements(op, tool_bindings)
                requested = {key: tooling[key] for key in required.union(*alternatives) if key in tooling}
                scoped = {**op, 'resource_id': fact['resource_id'], 'resource_code': resource.get('c_resource_code'),
                          'workshop_code': resource.get('c_workshop_code')}
                eligible = eligible_tool_instances(self.db, requested, scoped)
                span = max(1, ceil((end - begin).total_seconds() / 60))
                saved_tools = set(fact['tool_instance_ids'])
                for group in matched_tool_groups(required, alternatives, eligible):
                    if group & selected:
                        continue
                    for tool in sorted(group, key=lambda tool: (tool not in saved_tools, tool)):
                        if any(begin < finish and end > start for start, finish in reservations[tool]):
                            continue
                        if tooling_unavailable_intervals(self.db, tool, begin, span):
                            continue
                        proposed = {id(row): selected | {tool}}
                        successor = following.get(id(row))
                        if not fits_setup(previous.get(id(row)), row, proposed, resource):
                            continue
                        if successor and successor.get('c_task_id') not in editable and not fits_setup(row, successor, proposed, resource):
                            continue
                        selected.add(tool)
                        reservations[tool].append((begin, end))
                        break
            tools = sorted(selected)
            repairs[task] = {'toolInstanceIds': tools, 'toolingOptional': True}
            fact['tool_instance_ids'] = tools
        return repairs

    def solve(self, snapshot: PlanningSnapshot, policy: ScenarioPolicy) -> SolverResult:
        operations = (self._operation(task) for task in snapshot.tasks)
        if not any(optional_route_tooling(op['constraints']) and any(tooling_requirements(op)) for op in operations):
            return self._solve(snapshot, policy)
        original_limit = self.max_time_seconds
        deadline = monotonic() + original_limit
        try:
            # Keep the current matching behaviour whenever it yields a viable
            # plan. Reserve time to try again without tools that prevent one.
            self.max_time_seconds = original_limit * .8
            result = self._solve(snapshot, policy)
            blockers = {issue['code'] for issue in result.conflicts if issue not in result.warnings}
            if blockers and blockers <= {'HARD_CONSTRAINT_INFEASIBLE','OUTSOURCE_PLAN_INFEASIBLE','SOLVER_TIMEOUT'}:
                self.max_time_seconds = max(.001, deadline - monotonic())
                fallback = self._solve(snapshot, policy, allow_tool_fallback=True)
                if fallback.tasks or result.status == 'failed':
                    return fallback
            return result
        finally:
            self.max_time_seconds = original_limit

    def _solve(self, snapshot: PlanningSnapshot, policy: ScenarioPolicy, *, allow_tool_fallback=False) -> SolverResult:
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
        formal_rows = [row for row in snapshot.formal_occupancy if row.get('c_task_status') != 'cancelled']
        process_codes = {op.get('process_code') for op in operations.values()}
        process_codes.update(row.get('c_process_code') for row in formal_rows)
        bindings = device_bindings(self.db, process_codes - {None})
        waits_by_process = {
            code: {str(row['c_resource_id']): process_wait_minutes(row) for row in rows}
            for code, rows in bindings.items()
        }
        default_wait = process_wait_minutes()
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
        # Allow elapsed handoff time in addition to the caller's working-capacity window.
        first_stage = {}
        for row in formal_rows:
            order, stage = row.get('c_order_id'), row.get('n_sequence_no')
            if order and stage is not None:
                first_stage[order] = min(first_stage.get(order, stage), stage)
        for index, task in enumerate(snapshot.tasks):
            stage = operations[index]['sequence']
            first_stage[task.order_id] = min(first_stage.get(task.order_id, stage), stage)
        wait_by_order_stage = {}
        for index, task in enumerate(snapshot.tasks):
            operation = operations[index]
            if outsource_rules[index].get('mode') == '必须委外':
                continue
            stage = operation['sequence']
            if stage == first_stage[task.order_id] and not (task.predecessor_task_ids or operation.get('route_handoff_at')):
                continue
            stages = wait_by_order_stage.setdefault(task.order_id, {})
            alternatives = waits_by_process.get(operation.get('process_code'), {}).values()
            wait = max(default_wait, max((value for value in alternatives if value <= max_horizon), default=0))
            stages[stage] = max(stages.get(stage, 0), wait)
        max_route_wait = max((sum(stages.values()) for stages in wait_by_order_stage.values()), default=0)
        self.horizon = min(max_horizon, self.base_horizon + max_route_wait)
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
        def transition_minutes(previous, current, resource_code=None, *, opening=False):
            if opening:
                return self.service.transition(previous, current, resource_code, opening=True)[0]
            return self.service.transition(previous, current, resource_code)[0]
        model = cp_model.CpModel()
        vendor_capacity = SupplierCapacity(model, self.started, self.horizon)
        external_choices, discretionary_choices = {}, []
        starts, ends, choices = {}, {}, {}
        busy_starts, spans, work_points, setup_sizes = {}, {}, {}, {}
        windows_by_resource = {resource_id: working_windows(self.service.calendar_blocks(resource_info[resource_id]), self.horizon)
                               for resource_id in resource_ids}
        openings_by_resource = {rid: self.service.shift_openings(resource_info[rid]) for rid in resource_ids}
        calendars = {}
        resource_calendars = {}
        for rid, windows in windows_by_resource.items():
            resource_calendars[rid] = calendars.setdefault(tuple(windows), len(calendars))
        fixed_indices = set()
        selected_arcs = {}
        intervals_by_resource = {resource_id: [] for resource_id in resource_ids}
        tool_intervals = {}
        tool_options = {}
        instance_choices = {}
        profile_machines = {}
        tooling_preferences = []
        seed_edges = []
        seed_releases = [0] * len(snapshot.tasks)
        fixed_handoffs = {}
        wait_by_choice = {}
        seed_deadlines = [self.horizon] * len(snapshot.tasks)
        tooling = load_tool_instances(self.db, started=self.started)
        tool_bindings = load_tool_process_bindings(self.db)
        tool_requirements = [tooling_requirements(self._operation(task), tool_bindings) for task in snapshot.tasks]
        # Union fixed occupancy and outages: overlaps among immutable facts
        # must not make otherwise free capacity after recovery infeasible.
        fixed_resource_blocks={rid:list(self.service.unavailable_blocks(rid)) for rid in resource_ids}
        fixed_tool_blocks={}
        for instance_id in sorted({instance for values in tooling.values() for instance in values}):
            fixed_tool_blocks[str(instance_id)]=tooling_unavailable_intervals(self.db,instance_id,self.started,self.horizon)
        inherited = [row['c_task_id'] for row in formal_rows if row.get('c_task_id') and row.get('c_resource_id')
                     and row.get('c_task_status') in ('planned','ready','paused')
                     and (row['d_plan_end_time'] > self.started or policy.persist_result)]
        blocked = saved_tooling_blocks(self.db, inherited)
        repairs = (self._repair_inherited_tooling(formal_rows, resource_info, tooling, tool_bindings, bindings, blocked)
                   if policy.persist_result else {})
        if repairs:
            formal_rows = [{**row, 'j_schedule_details': {**(row.get('j_schedule_details') or {}), **repairs[row['c_task_id']]}}
                           if row.get('c_task_id') in repairs else row for row in formal_rows]
        warnings.extend({'code':'FORMAL_TOOLING_ASSIGNMENT_PRESERVED','taskId':task,'message':message}
                        for task,message in blocked.items() if task not in repairs)
        for row in formal_rows:
            vendor_capacity.add_formal(row)
        formal_facts=[fixed_task_facts(row) for row in formal_rows]
        for row, facts in zip(formal_rows, formal_facts):
            details = facts['details']
            returned = details.get('returnedAt') if details.get('processingMode') == 'outsource' else None
            try:
                facts['release'] = timestamp(returned or row.get('_actual_completion_at')) or facts['end']
            except (TypeError, ValueError):
                facts['release'] = facts['end']
            facts['process_wait'] = inherited_process_wait_minutes(details, next(
                (binding for binding in bindings.get(row.get('c_process_code'), ())
                 if str(binding['c_resource_id']) == facts['resource_id']), None))
        for row_index,row in enumerate(formal_rows):
            fixed=self._fixed_interval(model,self.started,self.horizon,dict(row),f'formal_{row_index}')
            facts=formal_facts[row_index]
            if fixed:
                rid,bs,be,_=fixed
                if be>bs:
                    stored = as_constraints(row.get('j_schedule_details'))
                    formal_operation = {
                        'product_id':row.get('c_product_id'),
                        'process_code':row.get('c_process_code'),
                        'constraints':stored.get('routeConstraints', row.get('j_process_constraints') or row.get('_constraints')),
                    }
                    reserved_tools = facts['tool_instance_ids']
                    if not reserved_tools and 'routeConstraints' not in stored and not stored.get('toolingOptional'):
                        reserved_tools = possible_bound_tool_instances(
                            self.db, tooling, tool_bindings, formal_operation, resource_info.get(str(rid)))
                    fixed_resource_blocks.setdefault(str(rid),[]).append((bs,be))
                    for tool in reserved_tools:
                        fixed_tool_blocks.setdefault(str(tool),[]).append((bs,be))
        for rid,blocks in fixed_resource_blocks.items():
            for number,(bs,be) in enumerate(merge_intervals(blocks)):
                intervals_by_resource.setdefault(rid,[]).append(model.new_fixed_size_interval_var(bs,be-bs,f'fixed_resource_{rid}_{number}'))
        unavailable_tools = set()
        for tool,blocks in fixed_tool_blocks.items():
            for number,(bs,be) in enumerate(merge_intervals(blocks)):
                if bs <= 0 and be >= self.horizon:
                    unavailable_tools.add(tool)
                tool_intervals.setdefault(tool,[]).append(model.new_fixed_size_interval_var(bs,be-bs,f'fixed_tool_{tool}_{number}'))

        missing_work_calendars = []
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
                candidates = self.service.production_candidates(operation, task.product_id, resources, fixed=bool(fixed))
            candidates = [str(row['c_resource_id']) for row in candidates]
            if not fixed and candidates:
                working_candidates = [rid for rid in candidates if windows_by_resource[rid]]
                if not working_candidates and external is None:
                    missing_work_calendars.append({
                        'code': 'WORKSHOP_CALENDAR_UNAVAILABLE', 'taskId': task.task_id,
                        'orderId': task.order_id, 'processCode': operation.get('process_code'),
                        'workshopCodes': sorted({str(resource_info[rid].get('c_workshop_code') or '') for rid in candidates}),
                        'message': '候选设备所属车间在排程窗口内没有可用工作日历',
                    })
                    continue
                candidates = working_candidates
            choices[index] = []
            clock_groups = {}
            for rid in candidates:
                selected = model.new_bool_var(f'unified_assign_{index}_{rid}')
                interval = model.new_optional_interval_var(busy_starts[index], spans[index], ends[index],
                                                           selected, f'unified_interval_{index}_{rid}')
                intervals_by_resource[rid].append(interval)
                choices[index].append((rid, selected))
                clock_groups.setdefault(resource_calendars[rid], []).append((rid,selected))
            for calendar, group in clock_groups.items():
                if len(group) == 1:
                    active = group[0][1]
                else:
                    active = model.new_bool_var(f'uses_calendar_{index}_{calendar}')
                    model.add(active == sum(selected for _, selected in group))
                windows = windows_by_resource[group[0][0]]
                work_setup, work_start, work_end = (model.new_int_var(0, self.horizon, f'{kind}_{index}_{calendar}')
                                                   for kind in ('work_setup','work_start','work_end'))
                setup_size = model.new_int_var(0, self.horizon, f'setup_size_{index}_{calendar}')
                if fixed:
                    for var, point in ((work_setup, fixed_bs), (work_start, fixed_bs), (work_end, fixed_be)):
                        model.add(var == working_minute(windows, point)).only_enforce_if(active)
                    model.add(setup_size == 0).only_enforce_if(active)
                else:
                    bind_working_point(model, busy_starts[index], work_setup, windows, active, f'setup_point_{index}_{calendar}')
                    bind_working_point(model, starts[index], work_start, windows, active, f'start_point_{index}_{calendar}')
                    bind_working_point(model, ends[index], work_end, windows, active, f'end_point_{index}_{calendar}', finish=True)
                    model.add(work_start == work_setup + setup_size).only_enforce_if(active)
                    model.add(starts[index] >= busy_starts[index]).only_enforce_if(active)
                durations = {}
                for rid, selected in group:
                    work_points[index, rid] = (work_setup, work_start, work_end)
                    setup_sizes[index, rid] = setup_size
                    if not fixed:
                        value = resource_duration_map.get(rid, resource_duration_map.get(str(resource_info[rid].get('c_resource_code'))))
                        try:
                            minutes = max(1, int(value)) if value is not None else duration
                        except (TypeError, ValueError):
                            minutes = duration
                        durations.setdefault(minutes, []).append(selected)
                for minutes, selections in durations.items():
                    if len(selections) == len(group):
                        model.add(work_end == work_start + minutes).only_enforce_if(active)
                    else:
                        for selected in selections:
                            model.add(work_end == work_start + minutes).only_enforce_if(selected)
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
            # Enumerate on the chosen machine: an optional row without matching
            # instances there contributes neither an occupancy nor a changeover.
            instance_choices[index] = {}
            tool_options[index] = [((), ())]
            if required or groups:
                optional = optional_route_tooling(operation['constraints'])
                requested = {key: tooling[key] for key in required.union(*groups) if key in tooling}
                machines_by_profile = {}
                matches_by_machine = {}
                coverage_by_profile = {}
                seen = set()
                for rid in candidates:
                    resource = resource_info[rid]
                    scoped = {**operation, 'workshop_code':resource.get('c_workshop_code'),
                              'resource_code':resource.get('c_resource_code') or rid, 'resource_id':rid}
                    eligible = eligible_tool_instances(self.db, requested, scoped)
                    seen.update(key for key, instances in eligible.items() if instances)
                    matches = matched_tool_groups(required, groups, eligible)
                    if optional:
                        matches = [group - unavailable_tools for group in matches if group - unavailable_tools]
                    matches_by_machine[rid] = len(matches)
                    skip_tools = optional and allow_tool_fallback
                    for selection in product(*(sorted(group) + ([None] if skip_tools else []) for group in matches)):
                        profile = tuple(sorted({item for item in selection if item is not None}))
                        if not optional and any(len(set(profile) & group) > 1 for group in matches):
                            continue
                        machines_by_profile.setdefault(profile, set()).add(rid)
                        if skip_tools:
                            coverage_by_profile[profile, rid] = sum(bool(set(profile) & group) for group in matches)
                if optional and matches_by_machine:
                    best = max(matches_by_machine.values())
                    tooling_preferences.extend((best - matches_by_machine[rid]) * choice
                        for rid, choice in choices[index] if matches_by_machine[rid] < best)

                if not machines_by_profile and external is None and candidates:
                    missing = [(group, any_tool) for group, any_tool in
                               [({key}, False) for key in sorted(required)] + [(g, True) for g in groups]
                               if not seen.intersection(group)]
                    for keys, any_tool in missing or [(required.union(*groups), False)]:
                        issue = {'code':'TOOLING_UNAVAILABLE', 'taskId':task.task_id, 'orderId':task.order_id,
                                 'productId':task.product_id, 'processCode':operation.get('process_code'),
                                 'processName':operation.get('process_name'), 'toolIds': sorted(keys),
                                 'anyTool':any_tool, 'message':'缺少与候选设备及车间匹配的可用工装'}
                        if not missing:
                            issue.update(message='同一候选设备无法同时配齐所需工装',
                                         toolGroups=[[key] for key in sorted(required)] + [sorted(g) for g in groups])
                        conflicts.append(issue)

                if not machines_by_profile:
                    model.add(internal_selection == 0)
                elif set(machines_by_profile) != {()}:
                    flags_by_instance = {}
                    options = []
                    for number, (profile, allowed) in enumerate(machines_by_profile.items()):
                        flag = model.new_bool_var(f'tool_profile_{index}_{number}')
                        options.append((profile, (flag,)))
                        if len(allowed) != len(candidates):
                            model.add(flag <= sum(choice for rid, choice in choices[index] if rid in allowed))
                        if coverage_by_profile:
                            coverage = max(coverage_by_profile[profile, rid] for rid in allowed)
                            missed = max(matches_by_machine.values()) - coverage
                            if missed:
                                tooling_preferences.append(missed * flag)
                        for instance in profile:
                            flags_by_instance.setdefault(instance, []).append(flag)
                    model.add(sum(flags[0] for _, flags in options) == internal_selection)
                    for instance, flags in flags_by_instance.items():
                        active = model.new_bool_var(f'unified_tool_{index}_{instance}')
                        model.add(active == sum(flags))
                        instance_choices[index][instance] = active
                        tool_intervals.setdefault(instance, []).append(model.new_optional_interval_var(
                            busy_starts[index], spans[index], ends[index], active, f'unified_tool_interval_{index}_{instance}'))
                    tool_options[index] = options
                    profile_machines[index] = machines_by_profile

            if task.earliest_start:
                earliest = task.earliest_start
                if earliest.tzinfo is None:
                    earliest = earliest.replace(tzinfo=timezone.utc)
                seed_releases[index] = max(0, ceil((earliest - self.started).total_seconds() / 60))
                model.add(starts[index] >= seed_releases[index])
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

        # A movable in-house task needs at least one working minute. Building
        # machine sequencing circuits cannot recover a calendar with no open interval.
        describe_tooling_conflicts(self.db, conflicts)
        if missing_work_calendars:
            return SolverResult(status='infeasible', solver_status='infeasible',
                                conflicts=missing_work_calendars + conflicts + warnings, warnings=warnings,
                                input_snapshot_id=snapshot.snapshot_id, rule_version_id=snapshot.rule_version_id)
        vendor_capacity.bind()
        self.service.bind_no_overlap(model, intervals_by_resource)
        self.service.bind_no_overlap(model, tool_intervals)

        # Each route edge constrains production start. Machine preparation may
        # overlap the elapsed handoff, while external successors use plain precedence.
        for index, options in choices.items():
            process_waits = waits_by_process.get(operations[index].get('process_code'), {})
            wait_by_choice[index] = {rid: process_waits.get(rid, default_wait) for rid, _ in options}
        # Waits larger than the entire representable date range are infeasible
        # on every edge; bound the coefficient before passing it to CP-SAT.
        max_wait = (datetime.max.date() - datetime.min.date()).days * 1440 + 1440
        wait_expr = {
            index: sum(min(max_wait, wait_by_choice[index][rid]) * flag for rid, flag in options)
            for index, options in choices.items()
        }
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
                    if li is not None and ri is not None:
                        seed_edges.append((li,ri))
                    elif li is not None:
                        wait = 0 if li in fixed_indices else rf['process_wait']
                        deadline = floor((rf['start']-self.started).total_seconds()/60) - min(max_wait, wait)
                        model.add(ends[li] <= deadline)
                    elif ri is not None:
                        released = ceil((lf['release']-self.started).total_seconds()/60)
                        fixed_handoffs[ri] = max(fixed_handoffs.get(ri, released), released)

        explicit_edges,missing_predecessors=predecessor_edges(snapshot.tasks)
        formal_by_id={f['task_id']:f for f in formal_facts}
        task_indices={t.task_id:i for i,t in enumerate(snapshot.tasks)}
        for missing in missing_predecessors:
            external=formal_by_id.get(missing['predecessorTaskId'])
            if external and external['release']:
                ri = task_indices[missing['taskId']]
                released = ceil((external['release']-self.started).total_seconds()/60)
                fixed_handoffs[ri] = max(fixed_handoffs.get(ri, released), released)
            else:
                conflicts.append({'code':'PREDECESSOR_TASK_NOT_FOUND',**missing,'message':'任务显式前置任务不存在，禁止忽略依赖关系'})
                model.add(False)
        for index, operation in operations.items():
            handoff = timestamp(operation.get('route_handoff_at'))
            if handoff:
                released = ceil((handoff - self.started).total_seconds() / 60)
                fixed_handoffs[index] = max(fixed_handoffs.get(index, released), released)
        for left, right in set(seed_edges + explicit_edges):
            wait = 0 if left in fixed_indices and right in fixed_indices else wait_expr[right]
            model.add(starts[right] >= ends[left] + wait)
        for index, released in fixed_handoffs.items():
            wait = 0 if index in fixed_indices else wait_expr[index]
            model.add(starts[index] >= released + wait)

        # Immutable tasks are circuit boundaries too: a new task must use the
        # actual previous product/tooling when calculating its preparation.
        # Coalesce overlapping immutable history into a single boundary so old
        # conflicts do not consume the recovered capacity twice.
        entry_operations = dict(operations)
        node_task_ids = {i:t.task_id for i,t in enumerate(snapshot.tasks)}
        entry_tools = {}
        initial_fixed_indices = set()
        fixed_offsets = {}
        fixed_preparation = {}
        fixed_openings = set()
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
                    process_bindings = bindings.get(row.get('c_process_code'), ())
                    return {'product_id':row.get('c_product_id'), 'process_code':row.get('c_process_code'),
                            'reprepare_tooling':facts_details.get('toolingReprepared', False),
                            'resource_changeover_minutes': device_changeovers(process_bindings),
                            'constraints':{**as_constraints(facts_details.get('routeConstraints', row.get('j_process_constraints') or row.get('_constraints'))),
                                           **(facts_details.get('routeTiming') or {}),
                                           **({'toolingOptional': True} if facts_details.get('toolingOptional') else {})}}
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
                if 0 in prep_service.shift_openings(resource_info[rid]):
                    fixed_openings.add(index)
                fixed_preparation[index] = floor(working_minute(prep_windows,
                    (first['start']-first['setup_start']).total_seconds()/60))
                setup_sizes[index,rid]=model.new_constant(fixed_preparation[index])

        if any(choices.values()):
            tool_keys = {key for collection in (tool_options, entry_tools)
                         for options in collection.values() for tools, _ in options for key in tools}
            self.service.prepare_transitions(tool_keys)
        # A circuit describes the *adjacent* tasks on each machine. Applying
        # a transition to every pair incorrectly charges non-adjacent changes.
        chronological_assignments = {}
        opening_flags = {}
        for resource_id in resource_ids:
            assigned = {i: flag for i, options in choices.items() for rid, flag in options if rid == resource_id}
            if not assigned:
                continue
            resource_code = resource_info[resource_id].get('c_resource_code')
            openings = openings_by_resource[resource_id]
            opening_work = tuple(working_minute(windows_by_resource[resource_id], opening) for opening in openings)
            transitions = MachineTransitions(self.service, resource_code, assigned, operations, entry_operations,
                                             tool_options, entry_tools, bool(openings or fixed_openings.intersection(assigned)))

            def bind_gap(index, gaps, conditions):
                regular, opening = gaps
                size = setup_sizes[index, resource_id]
                if index in fixed_indices:
                    required = opening if index in fixed_openings else regular
                    model.add(size >= required).only_enforce_if(conditions)
                elif not openings or regular == opening:
                    model.add(size == regular).only_enforce_if(conditions)
                else:
                    _, work_start, _ = work_points[index, resource_id]
                    key = (index, resource_calendars[resource_id], opening_work, opening)
                    at_opening = opening_flags.get(key)
                    if at_opening is None:
                        at_opening = model.new_bool_var(f'at_opening_{index}_{resource_id}')
                        # If the production point can use opening preparation,
                        # reserve it at opening rather than charging work on the prior shift.
                        domain = cp_model.Domain.from_values([point + opening for point in opening_work])
                        model.add_linear_expression_in_domain(work_start, domain).only_enforce_if(at_opening)
                        model.add_linear_expression_in_domain(work_start, domain.complement()).only_enforce_if(at_opening.Not())
                        opening_flags[key] = at_opening
                    model.add(size == regular + (opening - regular) * at_opening).only_enforce_if(conditions)
            independent = set()
            for index, selected in assigned.items():
                if index in fixed_offsets and fixed_offsets[index][1] <= 0:
                    # This immutable boundary can only precede new work.
                    independent.add(index)
                    continue
                target_options = [(transitions.independent(profile),flags) for profile,flags in transitions.entry[index]]
                if any(gap is None for gap,_ in target_options):
                    continue
                if index in fixed_indices:
                    required = max(gap[index in fixed_openings] for gap,_ in target_options)
                    if index in initial_fixed_indices:
                        required = max(required, transition_minutes({}, entry_operations[index], resource_code,
                                                                    opening=index in fixed_openings))
                    if fixed_preparation.get(index,0) >= required:
                        independent.add(index)
                else:
                    for gap,flags in target_options:
                        bind_gap(index, gap, [selected,*flags])
                    independent.add(index)
            if len(independent) == len(assigned):
                # NoOverlap already orders the positive-length machine intervals.
                # No predecessor-specific gap remains. Recover the adjacent selected
                # predecessor from their chronological order after solving.
                chronological_assignments[resource_id] = assigned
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
                if index not in independent and index not in fixed_indices:
                    for profile, flags in transitions.entry[index]:
                        initial = transitions.gap(0, profile)
                        bind_gap(index, initial, [first, *flags])
                elif index not in independent and index in initial_fixed_indices:
                    for profile, flags in transitions.entry[index]:
                        bind_gap(index, transitions.gap(0, profile), [first, *flags])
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
                    if right in independent or (left in fixed_indices and right in fixed_indices):
                        continue
                    for right_profile, right_flags in transitions.entry[right]:
                        constant = transitions.independent(right_profile)
                        by_left = ([(constant, ())] if constant is not None else
                                   [(transitions.gap(left_profile,right_profile), left_flags)
                                    for left_profile,left_flags in transitions.exit[left]])
                        if all(gap == by_left[0][0] for gap,_ in by_left):
                            by_left = [(by_left[0][0], ())]
                        for gap, left_flags in by_left:
                            bind_gap(right, gap, [arc, *left_flags, *right_flags])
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
                seed_deadlines[index] = due_minute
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
        if tooling_preferences:
            # Include tooling coverage as a soft machine preference without
            # forcing a task onto a machine that cannot meet its other constraints.
            scheduling_objective += (10000 if allow_tool_fallback else 1) * sum(tooling_preferences)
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
        deadline = monotonic() + self.max_time_seconds
        seed_solver = None
        if (policy.mode == 'primary' and len(snapshot.tasks) >= 24 and not conflicts
                and fixed_indices == set(fixed_offsets)):
            seed_deadline = monotonic() + min(8, self.max_time_seconds * .2)
            placements = primary_placements(tasks=snapshot.tasks, operations=operations, choices=choices,
                resources=resource_info, windows=windows_by_resource, openings=openings_by_resource, tool_options=tool_options,
                profile_machines=profile_machines, resource_blocks=fixed_resource_blocks, tool_blocks=fixed_tool_blocks,
                fixed_offsets=fixed_offsets, edges=seed_edges + explicit_edges, releases=seed_releases,
                deadlines=seed_deadlines, transition=transition_minutes, external_lots=external_lots,
                supplier=vendor_capacity, horizon=self.horizon, stop_at=seed_deadline,
                fixed_handoffs=fixed_handoffs, wait_by_choice=wait_by_choice)
            seed_solver = verify_placements(model, cp_model, placements, choices, instance_choices, external_choices,
                busy_starts, starts, ends, selected_arcs, fixed_offsets, seed_deadline)
        remaining = max(.001, deadline - monotonic())
        if discretionary_choices:
            solver, result = self._choose_outsourcing(model, sum(order_lateness), discretionary_choices,
                                                       scheduling_objective, warnings, remaining)
        else:
            solver = self._new_solver(remaining)
            result = solver.solve(model)
        if seed_solver is not None:
            if result == cp_model.UNKNOWN:
                solver, result = seed_solver, cp_model.FEASIBLE
                warnings.append({'code':'SOLVER_VERIFIED_INCUMBENT', 'message':'优化达到时限，采用已通过完整约束验证的可行排程'})
            elif (not discretionary_choices and result == cp_model.FEASIBLE
                    and seed_solver.value(scheduling_objective) < solver.value(scheduling_objective)):
                solver = seed_solver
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

        predecessor_by_assignment = {(right,rid):left for (left,right,rid),arc in selected_arcs.items()
                                     if left is not None and solver.value(arc)}
        for rid, assigned in chronological_assignments.items():
            sequence = sorted((i for i,selected in assigned.items() if solver.value(selected)),
                              key=lambda i: (solver.value(busy_starts[i]),solver.value(ends[i]),i))
            for before,after in zip(sequence,sequence[1:]):
                predecessor_by_assignment[after,rid] = before
        solved = []
        for index, task in enumerate(snapshot.tasks):
            operation = operations[index]
            start = self.started + timedelta(minutes=solver.value(starts[index]))
            end = self.started + timedelta(minutes=solver.value(ends[index]))
            if index in external_choices and solver.value(external_choices[index]):
                solved.append({'route_snapshot': operation.get('route_snapshot') or {},
                               'route_handoff_at': operation.get('route_handoff_at'),
                               'task_id': task.task_id, 'order_id': task.order_id, 'process_id': task.process_id,
                               'processing_mode': 'outsource', 'outsource_rule': outsource_rules[index],
                               'workshop_code': None, 'resource_id': None, 'quantity': task.remaining_quantity,
                               'start': start, 'end': end, 'movable': task.movable, 'work_segments': [],
                               'processing_minutes': external_lots[index][1], 'tool_instance_ids': [],
                               'setup_start': start, 'setup_minutes': 0, 'setup_predecessor_task_id': None})
                continue
            resource_id = next(resource for resource, flag in choices[index] if solver.value(flag))
            selected_tools = sorted(instance for instance, flag in instance_choices[index].items() if solver.value(flag))
            setup_start = self.started + timedelta(minutes=solver.value(busy_starts[index]))
            segments = [{'start': self.started + timedelta(minutes=max(a, solver.value(starts[index]))),
                         'end': self.started + timedelta(minutes=min(b, solver.value(ends[index])))}
                        for a, b in windows_by_resource[resource_id]
                        if min(b, solver.value(ends[index])) > max(a, solver.value(starts[index]))]
            predecessor = predecessor_by_assignment.get((index,resource_id))
            solved_duration = (operation.get('resource_duration_minutes') or {}).get(str(resource_id), (operation.get('resource_duration_minutes') or {}).get(str(resource_info[resource_id].get('c_resource_code')), task.duration_minutes))
            solved.append({'timing_constraints': operation['constraints'], 'route_snapshot': operation.get('route_snapshot') or {},
                           'route_handoff_at': operation.get('route_handoff_at'),
                           'process_wait_minutes': wait_by_choice[index][resource_id],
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
                            rule_version_id=snapshot.rule_version_id, duration_ms=elapsed, inherited_tooling=repairs)

    def _new_solver(self, seconds):
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = seconds
        solver.parameters.num_search_workers = self.workers
        return solver

    def _choose_outsourcing(self, model, lateness, optional, scheduling_objective, warnings, seconds=None):
        seconds = self.max_time_seconds if seconds is None else seconds
        deadline = monotonic() + seconds
        count = sum(optional)
        # First establish whether the factory can meet the due dates with all
        # discretionary work kept in-house. Mandatory external lots stay active.
        model.add_assumptions([flag.Not() for flag in optional])
        model.minimize(lateness)
        baseline = self._new_solver(seconds * .4)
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
