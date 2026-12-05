"""Build an initial primary plan for CP-SAT to check against the full model."""
from bisect import bisect_left, bisect_right, insort_right
from collections import defaultdict
from dataclasses import dataclass
from math import ceil, floor
from time import monotonic


class WorkingClock:
    def __init__(self, windows, openings=()):
        self.windows = windows
        self.openings = frozenset(openings)
        self.ordered_openings = sorted(self.openings)
        self.closings = [end for _, end in windows]
        self.totals = [0]
        for begin, end in windows:
            self.totals.append(self.totals[-1] + end - begin)
        self.opening_work = {}
        for opening in openings:
            index = bisect_right(self.closings, opening)
            self.opening_work[self.totals[index] + opening - windows[index][0]] = opening

    def slot(self, release, setup, duration, opening_setup=None):
        i = bisect_right(self.closings, release)
        if i == len(self.windows):
            return None
        begin = self.windows[i][0]
        busy = max(release, begin)
        if opening_setup is not None and busy in self.openings:
            setup = opening_setup
        work_start = self.totals[i] + busy - begin + setup
        if opening_setup is not None:
            opening = self.opening_work.get(work_start - opening_setup)
            if opening is not None and opening >= release:
                busy = opening
        work_end = work_start + duration
        if work_end > self.totals[-1]:
            return None
        # Start in the next shift if setup exactly finishes at closing time.
        i = bisect_right(self.totals, work_start) - 1
        j = bisect_left(self.totals, work_end) - 1
        start = self.windows[i][0] + work_start - self.totals[i]
        end = self.windows[j][0] + work_end - self.totals[j]
        return busy, start, end


@dataclass(frozen=True)
class Placement:
    resource: str | None
    tools: tuple
    busy: int
    start: int
    end: int


@dataclass(frozen=True)
class MachineBooking:
    busy: int
    end: int
    operation: dict
    slot: Placement | None = None
    duration: int = 0


def _slot_for_transition(clock, transition, prior, target, code, release, duration, production_release=0):
    setup = transition(prior, target, code)
    opening_setup = transition(prior, target, code, opening=True) if setup and clock.openings else setup
    # Material and route handoff constrain production. Preparation consumes
    # working minutes on this machine and can start before that handoff.
    window = bisect_right(clock.closings, production_release)
    if window == len(clock.windows):
        return None
    production_work = clock.totals[window] + max(0, production_release - clock.windows[window][0])
    first_work = max(0, production_work - max(setup, opening_setup))
    window = bisect_right(clock.totals, first_work) - 1
    begin = max(release, clock.windows[window][0] + first_work - clock.totals[window])
    best = clock.slot(begin, setup, duration, opening_setup)
    if best and best[1] < production_release:
        # A shorter opening setup may finish too early. One working minute
        # past opening admits the regular setup.
        best = clock.slot(best[0] + 1, setup, duration, opening_setup)
    if best and best[1] < production_release:
        best = None
    if opening_setup < setup:
        # Waiting for opening can finish earlier than starting a long change
        # just before closing. Check the first opening that can meet release.
        work = max(0, production_work - opening_setup)
        window = bisect_right(clock.totals, work) - 1
        lower = max(release, clock.windows[window][0] + work - clock.totals[window])
        pos = bisect_left(clock.ordered_openings, lower)
        if pos < len(clock.ordered_openings):
            opening = clock.ordered_openings[pos]
            if best is None or opening <= best[1]:
                other = clock.slot(opening, setup, duration, opening_setup)
                if other and other[1] >= production_release and (best is None or other[2] < best[2]):
                    best = other
    return best


def primary_placements(*, tasks, operations, choices, resources, windows, openings, tool_options, profile_machines,
                       resource_blocks, tool_blocks, fixed_offsets, edges, releases, deadlines, run_minutes,
                       transition, external_lots, supplier, horizon, stop_at, fixed_handoffs, wait_by_choice,
                       allow_gaps=True, delivery_first=False, family_key=None):
    clocks = {rid: WorkingClock(shifts, openings[rid]) for rid, shifts in windows.items()}
    resource_free = defaultdict(int)
    previous = {}
    bookings = defaultdict(list)
    for i, (begin, end) in sorted(fixed_offsets.items(), key=lambda item: item[1][1]):
        if begin >= horizon:
            continue
        rid = choices[i][0][0]
        operation = {**operations[i], 'selectedToolInstances':list(tool_options[i][0][0])}
        bookings[rid].append(MachineBooking(floor(begin), ceil(end), operation))
        if not allow_gaps or end <= 0:
            resource_free[rid] = max(0, ceil(end))
            previous[rid] = operation
    tool_free = defaultdict(int)
    booked_tools = defaultdict(list)
    # Use whole dispatch days for this initial assignment. The full model
    # shares fractional capacity and can improve it during the search.
    channel_day = {key: max(changes, default=0) for key, changes in supplier.fixed_changes.items()}
    predecessors = defaultdict(set)
    for left, right in edges:
        predecessors[right].add(left)
    placements = {}
    remaining = set(range(len(tasks)))
    families = {i:family_key(operations[i]) for i in remaining} if family_key else {}
    order_work = defaultdict(int)
    if delivery_first:
        for task in tasks:
            order_work[task.order_id] += task.duration_minutes
    while remaining and monotonic() < stop_at:
        ready = [i for i in remaining if predecessors[i] <= placements.keys()]
        if not ready:
            return None
        def handoff(i):
            finishes = [placements[j].end for j in predecessors[i]]
            if i in fixed_handoffs:
                finishes.append(fixed_handoffs[i])
            return max(finishes, default=None)
        def release(i):
            return max(releases[i], handoff(i) or 0)
        def ready_key(i):
            timing = (deadlines[i], release(i)) if delivery_first else (release(i), deadlines[i])
            family = families.get(i)
            repeats = family and any(family_key(previous[rid]) == family for rid, _ in choices[i] if rid in previous)
            return (*timing, order_work.get(tasks[i].order_id, 0), not repeats, operations[i].get('sequence',0), i)
        index = min(ready, key=ready_key)
        earliest = release(index)
        released_by = handoff(index)
        operation = operations[index]
        config = operation['constraints']
        if (config.get('outsourceRule') or {}).get('mode') == '必须委外' and index in external_lots:
            key, lead, load = external_lots[index]
            start = max(earliest, channel_day.get(key,0) * 1440 - supplier.minute_of_day)
            placement = Placement(None, (), start, start, start + lead)
            channel_day[key] = (start + supplier.minute_of_day) // 1440 + ceil(load)
        else:
            best_key = None
            placement = None
            # Account for work that has no other machine and is ready during
            # this reservation. This is a search hint, not an assignment rule.
            exclusive_work = defaultdict(list)
            if len(choices[index]) > 1:
                for other in ready:
                    if len(choices[other]) != 1 or other in external_lots:
                        continue
                    rid = choices[other][0][0]
                    handoff_at = handoff(other)
                    release_at = release(other)
                    if handoff_at is not None:
                        release_at = max(release_at, handoff_at + wait_by_choice[other][rid])
                    exclusive_work[rid].append((release_at, tasks[other].duration_minutes))
            for rid, _ in choices[index]:
                code = resources[rid].get('c_resource_code')
                handoff_release = released_by + wait_by_choice[index][rid] if released_by is not None else earliest
                duration = run_minutes[index][rid]
                for instances, _ in tool_options[index]:
                    if index in profile_machines and rid not in profile_machines[index][instances]:
                        continue
                    target = {**operation,'selectedToolInstances':list(instances)}
                    begin = max(resource_free[rid], max((tool_free[inst] for inst in instances), default=0))
                    blocks = [resource_blocks.get(rid, ())]
                    for inst in instances:
                        blocks.extend((tool_blocks.get(str(inst), ()), booked_tools[inst]))
                    queue = bookings[rid] if allow_gaps else ()
                    while begin < horizon and monotonic() < stop_at:
                        after = bisect_right(queue, begin, key=lambda booking: booking.end)
                        prior = queue[after-1].operation if after else ({} if allow_gaps else previous.get(rid, {}))
                        following = queue[after] if after < len(queue) else None
                        clock = clocks[rid]
                        slot = _slot_for_transition(clock, transition, prior, target, code, begin, duration,
                                                    max(earliest, handoff_release))
                        if slot is None:
                            break
                        busy, start, end = slot
                        if following and end > following.busy:
                            begin = max(busy, following.end)
                            continue
                        blocked_until = max((b for group in blocks for a,b in group if busy < b and end > a), default=busy)
                        if blocked_until > busy:
                            begin = blocked_until
                            continue
                        if following and following.slot:
                            # Insertion changes the next task's setup predecessor.
                            # Keep its reserved processing times and tooling intact.
                            saved = following.slot
                            setup = transition(target, following.operation, code)
                            opening = transition(target, following.operation, code, opening=True) if setup and clock.openings else setup
                            check = clock.slot(saved.busy, setup, following.duration, opening)
                            if check != (saved.busy, saved.start, saved.end):
                                begin = following.end
                                continue
                        same_family = bool(family_key and families[index] == family_key(prior))
                        competing_minutes = sum(minutes for release_at, minutes in exclusive_work[rid]
                                                if release_at < end)
                        displacement = min(end - busy, competing_minutes)
                        key = (end + displacement, not same_family, end,
                               config.get('preferredResource') not in (rid,code), busy, rid, instances)
                        if best_key is None or key < best_key:
                            best_key = key
                            placement = Placement(rid, instances, busy, start, end)
                            booking = MachineBooking(busy, end, target, placement, duration)
                        break
            if placement:
                rid = placement.resource
                if allow_gaps:
                    insort_right(bookings[rid], booking, key=lambda item: item.end)
                    for inst in placement.tools:
                        booked_tools[inst].append((placement.busy, placement.end))
                else:
                    resource_free[rid] = placement.end
                    for inst in placement.tools:
                        tool_free[inst] = placement.end
                if not allow_gaps or rid not in previous or placement.end == bookings[rid][-1].end:
                    previous[rid] = booking.operation
        if placement is None or placement.end > horizon:
            return None
        placements[index] = placement
        remaining.remove(index)
    return placements if not remaining else None


def verify_placements(model, cp_model, placements, choices, instance_choices, external, busy_starts, starts,
                      ends, arcs, fixed_offsets, stop_at):
    """Pin only proposed decisions on a copy. An incumbent must pass CP-SAT itself."""
    if not placements or monotonic() >= stop_at:
        return None
    check = model.clone()
    check.clear_hints()
    for i, slot in placements.items():
        for variable, value in ((busy_starts[i],slot.busy), (starts[i],slot.start), (ends[i],slot.end)):
            check.add_hint(variable, value)
        for rid, flag in choices[i]:
            check.add_hint(flag, int(rid == slot.resource))
        for inst, flag in instance_choices[i].items():
            check.add_hint(flag, int(inst in slot.tools))
        if i in external:
            check.add_hint(external[i], int(slot.resource is None))
    if arcs:
        by_machine = defaultdict(list)
        for i, slot in placements.items():
            if slot.resource is not None:
                by_machine[slot.resource].append((slot.busy,slot.end,i))
        for i, (begin,end) in fixed_offsets.items():
            by_machine[choices[i][0][0]].append((begin,end,i))
        selected = set()
        for rid, sequence in by_machine.items():
            previous = None
            for _,_,index in sorted(sequence):
                selected.add((previous,index,rid))
                previous = index
        for edge, flag in arcs.items():
            check.add_hint(flag, int(edge in selected))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.max_time_in_seconds = max(.001, stop_at - monotonic())
    solver.parameters.fix_variables_to_their_hinted_value = True
    solver.parameters.stop_after_first_solution = True
    if solver.solve(check) not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None
    # An exact solution supplies all auxiliary values as well as the proposed
    # schedule. The original model keeps all choices open for improvement.
    solution = solver.response_proto.solution
    model.clear_hints()
    model.proto.solution_hint.vars.extend(range(len(solution)))
    model.proto.solution_hint.values.extend(solution)
    return solver
