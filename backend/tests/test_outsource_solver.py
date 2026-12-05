"""Run with pytest backend/tests/test_outsource_solver.py, without a database."""
import sys
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.scheduling import unified_model
from app.scheduling.constraint_model import ConstraintService
from app.scheduling.outsource_capacity import daily_capacity_usage
from app.scheduling.planning_models import scenario_policy
from app.scheduling.snapshot_builder import build_planning_snapshot


START = datetime(2026, 11, 23, tzinfo=timezone.utc)  # 08:00 Shanghai
MACHINE = {'c_resource_id': 'press', 'c_resource_code': 'P', 'c_workshop_code': 'print',
           'j_capability_data': {'processCodes': ['PRINT']}}


def task(task_id, mode, days, *, quantity=100, duration=180, due=120,
         capacity=100, limit=5000, order='order', sequence=1, earliest=0):
    rule = {'mode': mode, 'leadTimeDays': days, 'maxQty': limit,
            'capacityPerDay': capacity, 'capacityKey': 'supplier'}
    return {'task_id': task_id, 'process_id': task_id, 'order_id': order, 'quantity': quantity,
            'duration_minutes': duration, 'due_time': START + timedelta(minutes=due),
            'earliest_start': START + timedelta(minutes=earliest),
            'metadata': {'process_code': 'PRINT', 'sequence': sequence, 'constraints': {'outsourceRule': rule}}}


@pytest.fixture
def solve(monkeypatch):
    # Exercise the actual CP-SAT model with controlled calendar / database facts.
    monkeypatch.setattr(ConstraintService, 'calendar_blocks', lambda self, resource: [])

    def run(*tasks, formal=(), mode='primary', resources=(MACHINE,), urgent_order_ids=(), bindings=None):
        monkeypatch.setattr(unified_model, 'device_bindings', lambda db, codes: bindings or {})
        solver = unified_model.UnifiedCPSATSolver(None, START, 2 * 1440, max_time_seconds=4, workers=1)
        monkeypatch.setattr(solver.service, 'unavailable_blocks', lambda resource: [])
        monkeypatch.setattr(solver.service, 'transition', lambda *args: (0, None))
        tasks = [{**item, 'metadata': {**item['metadata'], 'urgent': item['order_id'] in urgent_order_ids}} for item in tasks]
        snapshot = build_planning_snapshot(data_baseline_id='test', rule_version_id='test',
                                           tasks=tasks, resources=resources, formal_occupancy=formal)
        return solver.solve(snapshot, scenario_policy(mode))
    return run


@pytest.mark.parametrize(('due', 'days', 'choice'), [
    (250, .03, 'inhouse'),  # External would finish earlier, but internal meets the date.
    (120, .03, 'outsource'),
    (120, .5, 'inhouse'),  # Both run late and internal is faster.
])
@pytest.mark.parametrize('scenario', ['primary', 'rolling', 'promise'])
def test_choice_respects_factory_delivery(solve, due, days, choice, scenario):
    result = solve(task('A', '可委外', days, due=due), mode=scenario)
    assert result.status == 'optimal'
    assert result.tasks[0]['processing_mode'] == (choice if scenario == 'promise' else 'inhouse')


def test_contending_orders_use_only_one_external_lot(solve):
    result = solve(task('one', '可委外', .03, duration=100, due=100, order='one'),
                   task('two', '可委外', .03, duration=100, due=100, order='two'), mode='promise')
    assert result.status == 'optimal'
    assert sorted(t['processing_mode'] for t in result.tasks) == ['inhouse', 'outsource']
    assert all(t['end'] <= START + timedelta(minutes=100) for t in result.tasks)


def test_earlier_upstream_finish_without_delivery_gain_stays_inhouse(solve):
    result = solve(task('up', '可委外', .02), task('down', '自制', 0, sequence=2, earliest=1620))
    assert result.status == 'optimal'
    assert result.tasks[0]['processing_mode'] == 'inhouse'


def test_mandatory_external_ignores_machine_and_tool_and_gates_successor(solve):
    upstream = task('up', '必须委外', .5)
    upstream['metadata']['constraints']['toolIds'] = ['unavailable-tool']
    result = solve(upstream, task('down', '自制', 0, sequence=2))
    assert result.status == 'optimal'
    outside, successor = result.tasks
    assert outside['resource_id'] is None and outside['tool_instance_ids'] == []
    assert outside['end'] - outside['start'] == timedelta(hours=12)
    assert successor['process_wait_minutes'] == 0
    assert successor['start'] == outside['end']


def test_urgent_insertion_can_delay_ordinary_work_but_respects_fixed_machine_occupancy(solve):
    fixed = {
        'c_task_id':'dispatched', 'c_order_id':'fixed', 'c_resource_id':'press',
        'c_task_status':'dispatched', 'd_plan_start_time':START + timedelta(minutes=90),
        'd_plan_end_time':START + timedelta(minutes=150),
    }
    ordinary = task('ordinary', '自制', 0, duration=60, due=60, order='ordinary')
    urgent = task('urgent', '自制', 0, duration=60, due=60, order='urgent')

    result = solve(ordinary, urgent, formal=(fixed,), urgent_order_ids={'urgent'})

    assert result.status == 'optimal'
    by_id = {row['task_id']: row for row in result.tasks}
    assert by_id['urgent']['end'] == START + timedelta(minutes=60)
    assert by_id['ordinary']['start'] == fixed['d_plan_end_time']


@pytest.mark.parametrize(('execution_facts', 'wait'), [({}, 0), ({'b_frozen': True}, 180),
                                                     ({'dispatch_status': 'pending'}, 180)])
def test_only_unstarted_plan_pause_releases_machine_time(solve, execution_facts, wait):
    paused = {'c_task_id': 'paused', 'c_order_id': 'prior', 'c_resource_id': 'press',
              'c_task_status': 'paused', 'd_plan_start_time': START,
              'd_plan_end_time': START + timedelta(minutes=180), **execution_facts}
    result = solve(task('new', '自制', 0), formal=(paused,))
    assert result.status == 'optimal'
    assert result.tasks[0]['start'] == START + timedelta(minutes=wait)


def test_zero_day_lots_obey_china_local_daily_capacity(solve):
    result = solve(task('a', '必须委外', 0, order='a'), task('b', '必须委外', 0, order='b'))
    assert result.status == 'optimal'
    times = sorted(t['start'] for t in result.tasks)
    assert times == [START, START + timedelta(hours=16)]
    assert all(t['end'] == t['start'] for t in result.tasks)


def test_future_plan_charges_only_unused_fraction_of_channel(solve):
    formal = {'c_task_id': 'formal', 'c_resource_id': None, 'n_plan_quantity': 140,
              'd_plan_start_time': START - timedelta(days=1), 'd_plan_end_time': START + timedelta(days=1),
              'j_schedule_details': {'outsourceRule': {'capacityKey': 'supplier', 'capacityPerDay': 100}}}
    assert daily_capacity_usage(formal['d_plan_start_time'], 140, formal['j_schedule_details']['outsourceRule']) == {
        date(2026, 11, 22): 1, date(2026, 11, 23): Fraction(2, 5)}
    fits = solve(task('fits', '必须委外', 0, quantity=60), formal=[formal])
    spills = solve(task('spills', '必须委外', 0, quantity=61), formal=[formal])
    assert fits.tasks[0]['start'] == START
    assert spills.tasks[0]['start'] == START + timedelta(hours=16)


def test_parallel_parts_join_before_next_operation(solve):
    result = solve(task('inside_part', '自制', 0, duration=50), task('outside_part', '必须委外', .10),
                   task('successor', '自制', 0, sequence=2))
    inside, outside, successor = result.tasks
    assert inside['start'] == outside['start'] == START
    assert successor['start'] == max(inside['end'], outside['end'])


@pytest.mark.parametrize('scenario', ['primary', 'rolling', 'promise'])
def test_wait_uses_successor_binding_and_does_not_delay_first_step(solve, scenario):
    fast = {**MACHINE, 'c_resource_id': 'fast', 'c_resource_code': 'F'}
    bindings = {'PRINT': [
        {'c_resource_id': 'press', 'j_binding_data': {'processWaitHours': 24}},
        {'c_resource_id': 'fast', 'j_binding_data': {'processWaitHours': 1.5}},
    ]}
    upstream = {**task('up', '自制', 0, duration=30), 'resource_candidates': ['press']}
    downstream = task('next', '自制', 0, sequence=2, duration=30)
    last = {**task('last', '自制', 0, sequence=3, duration=30), 'resource_candidates': ['press']}
    result = solve(upstream, downstream, last, resources=(MACHINE, fast), bindings=bindings, mode=scenario)
    assert result.status == 'optimal'
    first, second, third = result.tasks
    assert first['start'] == START
    assert second['resource_id'] == 'fast'
    assert second['process_wait_minutes'] == 90
    assert second['start'] == first['end'] + timedelta(minutes=90)
    assert third['start'] == second['end'] + timedelta(hours=24)


def test_handoff_can_expire_before_the_new_plan_starts(solve):
    downstream = task('next', '自制', 0, sequence=2)
    downstream['metadata']['route_handoff_at'] = START - timedelta(hours=25)
    result = solve(downstream)
    assert result.status == 'optimal'
    assert result.tasks[0]['start'] == START


@pytest.mark.parametrize(('kwargs', 'days', 'code'), [
    ({'limit': 90}, 1, 'OUTSOURCE_LOT_LIMIT'),
    ({'quantity': 201}, 2, 'OUTSOURCE_CAPACITY_INSUFFICIENT'),
    ({'capacity': 0}, 1, 'OUTSOURCE_RULE_INVALID'),
    ({}, -1, 'OUTSOURCE_RULE_INVALID'),
    ({}, '1e999999999', 'OUTSOURCE_RULE_INVALID'),
    ({}, 5_000_000, 'OUTSOURCE_RULE_INVALID'),
])
def test_invalid_external_path_has_a_reason_and_never_reschedules_mandatory_inside(solve, kwargs, days, code):
    required = solve(task('A', '必须委外', days, **kwargs))
    assert required.status == 'infeasible'
    assert not required.tasks and required.conflicts[0]['code'] == code
    optional = solve(task('A', '可委外', days, **kwargs))
    assert optional.tasks[0]['processing_mode'] == 'inhouse'
    assert optional.warnings[0]['code'] == code


@pytest.mark.parametrize('scenario', ['primary', 'rolling', 'promise'])
@pytest.mark.parametrize('mode', ['可委外', '必须委外'])
def test_missing_factory_capacity_requires_authorized_outsourcing(solve, scenario, mode):
    item = task('A', mode, 20, capacity=100)
    item['metadata']['constraints']['inhouseUnavailable'] = True
    result = solve(item, mode=scenario)
    if mode == '可委外' and scenario != 'promise':
        assert result.status == 'infeasible' and not result.tasks
    else:
        assert result.status == 'optimal' and result.tasks[0]['resource_id'] is None
        assert result.tasks[0]['end'] - result.tasks[0]['start'] == timedelta(days=20)


@pytest.mark.parametrize('scenario', ['primary', 'rolling'])
@pytest.mark.parametrize(('due', 'machine', 'batch_minutes'), [(30, 'other', 5), (3, 'press', 7), (1, 'press', 7)])
def test_batch_finish_and_unavoidable_delay(solve, scenario, due, machine, batch_minutes):
    other = {**MACHINE, 'c_resource_id':'other', 'c_resource_code':'O'}
    flexible = task('flex', '可委外', 0, duration=3, due=due, order='flex')
    flexible['metadata']['resource_duration_minutes'] = {'other':5}
    restricted = {**task('only', '自制', 0, duration=4, due=30, order='only'), 'resource_candidates':['press']}
    result = solve(flexible, restricted, mode=scenario, resources=(MACHINE, other))
    assert result.status == 'optimal'
    assert result.tasks[0]['resource_id'] == machine
    assert max(t['end'] for t in result.tasks) == START + timedelta(minutes=batch_minutes)
    if due < 30:
        assert result.tasks[0]['end'] == START + timedelta(minutes=3)


@pytest.mark.parametrize('scenario', ['primary', 'rolling'])
def test_fewer_late_orders_cannot_make_delays_harder_to_recover(solve, scenario):
    # Each order uses the same press for two hours. A first leaves B
    # three hours late. B first leaves each an hour late.
    a = task('A', '自制', 0, duration=120, due=180, order='A')
    b = task('B', '自制', 0, duration=120, due=60, order='B')
    result = solve(b, a, mode=scenario)
    assert result.status == 'optimal'
    finish = {row['order_id']: (row['end'] - START) / timedelta(minutes=1) for row in result.tasks}
    assert finish == {'A': 240, 'B': 120}


@pytest.mark.parametrize('safe_option', [True, False])
def test_delivery_refinement_accepts_only_recoverable_options(safe_option):
    from time import monotonic

    cp = unified_model.cp_model
    model = cp.CpModel()
    plan = model.new_int_var(0, 3 if safe_option else 2, 'plan')
    count = model.new_int_var(1, 3, 'late_orders')
    total = model.new_int_var(80, 100, 'total_delay')
    worst = model.new_int_var(35, 80, 'worst_delay')
    batch = model.new_int_var(100, 120, 'batch_finish')
    scenarios = [
        (0, 3, 80, 35, 100),  # Best reference by total delay, then batch finish.
        (1, 1, 80, 80, 101),  # Fewer late orders at the same total, with one severe delay.
        (2, 2, 90, 35, 101),  # Fewer late orders at the same maximum, with greater total delay.
    ]
    if safe_option:
        scenarios.append((3, 2, 80, 35, 110))
    model.add_allowed_assignments([plan, count, total, worst, batch], scenarios)
    reference = [('total_delay', total, 100), ('batch_finish', batch, 120)]
    refinement = [('late_orders', count, 3), reference[0], ('worst_delay', worst, 80), reference[1]]
    model.minimize(unified_model.delivery_objective(model, reference))

    solver = unified_model.UnifiedCPSATSolver(None, START, 120, workers=1)
    solution, status = solver._solve_delivery(model, None, reference, refinement, monotonic() + 2)
    assert status in (cp.OPTIMAL, cp.FEASIBLE)
    assert solution.value(plan) == (3 if safe_option else 0)


@pytest.mark.parametrize('scenario', ['primary', 'rolling'])
def test_overdue_order_counts_once_across_operations(solve, scenario):
    # A has three serial steps. Scheduling B first makes all three A steps
    # late, but only one order misses delivery. B finishes exactly at its due time.
    route = [task('A' + str(step), '自制', 0, duration=30, due=60, order='A', sequence=step)
             for step in range(1, 4)]
    b = task('B', '自制', 0, duration=60, due=60, order='B')
    result = solve(*route, b, mode=scenario)
    assert result.status == 'optimal'
    tasks = {r['task_id']:r for r in result.tasks}
    assert tasks['B']['end'] == START + timedelta(minutes=60)
    assert [tasks['A' + str(i)]['end'] for i in (1, 2, 3)] == [
        START + timedelta(minutes=end) for end in (90, 120, 150)]


@pytest.mark.parametrize('scenario', ['primary', 'rolling'])
def test_equal_total_delay_protects_order_already_late_the_longest(solve, scenario):
    a = task('A', '自制', 0, duration=60, due=-120, order='A')
    b = task('B', '自制', 0, duration=60, due=-60, order='B')
    result = solve(b, a, mode=scenario, urgent_order_ids={'B'})
    assert result.status == 'optimal'
    assert next(r for r in result.tasks if r['order_id'] == 'A')['start'] == START


@pytest.mark.parametrize('scenario', ['primary', 'rolling'])
def test_inherited_parallel_part_already_delays_its_order(solve, scenario):
    other = {**MACHINE, 'c_resource_id':'other', 'c_resource_code':'OTHER'}
    fixed = {'c_task_id':'fixed-A', 'c_order_id':'A', 'c_resource_id':'other',
             'c_task_status':'running', 'd_plan_start_time':START - timedelta(minutes=15),
             'd_plan_end_time':START + timedelta(minutes=180)}
    jobs = [{**task(x, '自制', 0, duration=90, due=90, order=x), 'resource_candidates':['press']}
            for x in ('A', 'B')]
    result = solve(*jobs, formal=[fixed], mode=scenario, resources=(MACHINE, other), urgent_order_ids={'A'})
    assert result.status == 'optimal'
    assert next(r for r in result.tasks if r['order_id'] == 'B')['end'] == START + timedelta(minutes=90)


@pytest.mark.parametrize('scenario', ['primary', 'rolling'])
def test_order_due_on_one_step_covers_the_whole_route(solve, scenario):
    first = task('A1', '自制', 0, duration=30, due=100, order='A')
    last = {**task('A2', '自制', 0, duration=110, order='A', sequence=2), 'due_time':None}
    b = task('B', '自制', 0, duration=90, due=105, order='B')
    result = solve(first, last, b, mode=scenario)
    assert result.status == 'optimal'
    assert next(r for r in result.tasks if r['order_id'] == 'B')['end'] == START + timedelta(minutes=90)


def test_unproven_factory_lateness_keeps_verified_internal_solution(monkeypatch):
    solver = unified_model.UnifiedCPSATSolver(None, START, 40, max_time_seconds=1, workers=1)
    cp = unified_model.cp_model
    model = cp.CpModel()
    external = model.new_bool_var('external')
    late = model.new_int_var(0, 10, 'late')
    model.add(late == 10 * (1 - external))
    interrupted = Mock(best_objective_bound=0)
    interrupted.solve.return_value = cp.FEASIBLE
    interrupted.value.return_value = 10
    real_solver = solver._new_solver(1)
    solvers = iter([interrupted, real_solver])
    monkeypatch.setattr(solver, '_new_solver', lambda seconds: next(solvers))
    warnings = []
    result, status = solver._choose_outsourcing(model, late, [external], late, warnings)
    assert status == cp.FEASIBLE and result.value(external) == 0
    assert warnings[0]['code'] == 'OUTSOURCE_BASELINE_UNPROVEN'


def test_sparse_calendar_gaps_and_previous_night_device_overtime():
    # Both resources use one bulk calendar read; overtime is bound to just one.
    begun = START - timedelta(hours=7)  # 01:00 Shanghai
    db = Mock()
    shifts = [{'c_shift_id': 'base', 'c_scope': 'other-shop', 'd_effective_date': None,
               'j_shifts': [{'start':'08:00', 'end':'18:00'}], 'j_device_overtime': [
                   {'workshop':'print', 'resourceIds':['press'], 'start':'22:00','end':'03:00'}]}]
    calendars = [{'d_calendar_date': date(2026, 11, day), 'b_working_day': True,
                  'j_work_periods':[{'start':'08:00', 'end':'18:00'}]} for day in [22, 23, 25]]

    def execute(query, params=None):
        result = Mock()
        result.mappings.return_value.all.return_value = shifts if 'shift_template' in str(query) else calendars
        return result
    db.execute.side_effect = execute
    service = ConstraintService(db, begun, 1440 * 100000)
    windows = unified_model.working_windows(service.calendar_blocks(MACHINE), service.horizon)
    assert windows[:3] == [(0, 120), (420, 1020), (1260, 1380)]
    assert windows[-1] == (4140, 4260)
    assert service.shift_openings(MACHINE) == (420, 3300)
    other = {**MACHINE, 'c_resource_id': 'other', 'c_resource_code': 'OTHER'}
    assert unified_model.working_windows(service.calendar_blocks(other), service.horizon) == [(420, 1020), (3300, 3900)]
    assert db.execute.call_count == 2



def test_calendar_inherits_effective_templates_until_a_dated_exception():
    def template(scope, effective, start, end):
        return {'c_scope': scope, 'd_effective_date': effective,
                'j_shifts': [{'start': start, 'end': end}]}

    templates = [template('全厂', None, '08:00', '18:00'),
                 template('print', date(2026, 11, 24), '09:00', '13:00'),
                 template('print', date(2027, 1, 1), '06:00', '08:00')]
    def row(day, working, kind, start='10:00', end='13:00'):
        return {'d_calendar_date': date(2026, 11, day), 'b_working_day': working,
                'j_work_periods': [{'start': start, 'end': end}], 'j_exception_data': {'type': kind}}

    rows = [row(24, True, 'normal'), row(25, False, 'holiday'), row(26, True, 'special', '16:00', '20:00')]
    def execute(query, params=None):
        result = Mock()
        if 'shift_template' in str(query):
            assert 'b_active=true' in str(query)
            values = templates
        else:
            values = rows if params['shop'] == 'print' else []
        result.mappings.return_value.all.return_value = values
        return result

    db = Mock()
    db.execute.side_effect = execute
    service = ConstraintService(db, START, 5 * 1440)
    windows = unified_model.working_windows(service.calendar_blocks(MACHINE), service.horizon)
    assert windows == [(0, 600), (1500, 1740), (4800, 5040), (5820, 6060)]
    assert service.shift_openings(MACHINE) == (0, 1500, 4800, 5820)
    unknown = {**MACHINE, 'c_workshop_code': '待配置'}
    assert service.calendar_blocks(unknown) == [(0, service.horizon)]


@pytest.mark.parametrize('returned_after', [30, 210])
@pytest.mark.parametrize('explicit_edge', [False, True])
@pytest.mark.parametrize(('binding_data', 'wait_minutes'), [({}, 0), ({'processWaitHours': 1.5}, 90)])
def test_formal_external_return_sets_successor_release(solve, returned_after, explicit_edge, binding_data, wait_minutes):
    plan_start = START - timedelta(minutes=60)
    plan_end = START + timedelta(minutes=120)
    actual = START + timedelta(minutes=returned_after)
    formal = {'c_task_id': 'prior', 'c_resource_id': None, 'c_order_id': 'order',
              'n_sequence_no': None if explicit_edge else 1,
              'd_plan_start_time': plan_start, 'd_plan_end_time': plan_end,
              'j_schedule_details': {'processingMode': 'outsource', 'start': plan_start.isoformat(),
                                     'end': plan_end.isoformat(), 'returnedAt': actual.isoformat()}}
    downstream = task('next', '自制', 0, sequence=2)
    if explicit_edge:
        downstream['predecessor_task_ids'] = ['prior']
    bindings = {'PRINT': [{'c_resource_id': 'press', 'j_binding_data': binding_data}]}
    result = solve(downstream, formal=[formal], bindings=bindings)
    assert result.status == 'optimal'
    assert result.tasks[0]['start'] == actual + timedelta(minutes=wait_minutes)


@pytest.mark.parametrize('finish', [False, True])
def test_repeated_and_exception_shift_mapping(finish):
    # Different initial lengths, repeated daily shifts, a rest day and a changed shift.
    windows = [(0, 2), (4, 8), (14, 18), (24, 28), (44, 48), (55, 57)]
    cp = unified_model.cp_model
    model = cp.CpModel()
    wall = model.new_int_var(0, 57, 'wall')
    work = model.new_int_var(0, 57, 'work')
    active = model.new_bool_var('active')
    unified_model.bind_working_point(model, wall, work, windows, active, 'test_clock', finish=finish)
    model.add(active == 1)
    expected = {(point, unified_model.working_minute(windows, point)) for a,b in windows
                for point in range(a+int(finish), b+int(finish))}
    result = set()
    class Pairs(cp.CpSolverSolutionCallback):
        def on_solution_callback(self):
            result.add((self.value(wall), self.value(work)))
    solver = cp.CpSolver()
    solver.parameters.enumerate_all_solutions = True
    solver.parameters.num_search_workers = 1
    solver.solve(model, Pairs())
    assert result == expected
