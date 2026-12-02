"""Build an initial primary plan for CP-SAT to check against the full model."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass
from math import ceil
from time import monotonic


class WorkingClock:
    def __init__(self, windows, openings=()):
        self.windows = windows
        self.openings = frozenset(openings)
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
            busy = self.opening_work.get(work_start - opening_setup, busy)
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


def primary_placements(*, tasks, operations, choices, resources, windows, openings, tool_options, profile_machines,
                       resource_blocks, tool_blocks, fixed_offsets, edges, releases, deadlines,
                       transition, external_lots, supplier, horizon, stop_at, fixed_handoffs, wait_by_choice):
    clocks = {rid: WorkingClock(shifts, openings[rid]) for rid, shifts in windows.items()}
    resource_free = defaultdict(int)
    previous = {}
    for i, (begin, end) in sorted(fixed_offsets.items(), key=lambda item: item[1][1]):
        if begin < horizon:
            rid = choices[i][0][0]
            resource_free[rid] = max(0, ceil(end))
            previous[rid] = {**operations[i], 'selectedToolInstances':list(tool_options[i][0][0])}
    tool_free = defaultdict(int)
    # Use whole dispatch days for this initial assignment. The full model
    # shares fractional capacity and can improve it during the search.
    channel_day = {key: max(changes, default=0) for key, changes in supplier.fixed_changes.items()}
    predecessors = defaultdict(set)
    for left, right in edges:
        predecessors[right].add(left)
    placements = {}
    remaining = set(range(len(tasks)))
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
        index = min(ready, key=lambda i: (release(i), deadlines[i], operations[i].get('sequence',0), i))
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
            times = operation.get('resource_duration_minutes') or operation.get('resourceDurationMinutes') or {}
            for rid, _ in choices[index]:
                code = resources[rid].get('c_resource_code')
                handoff_release = released_by + wait_by_choice[index][rid] if released_by is not None else earliest
                try:
                    duration = max(1, int(times.get(rid, times.get(str(code), tasks[index].duration_minutes))))
                except (TypeError, ValueError):
                    duration = max(1, int(tasks[index].duration_minutes))
                for instances, _ in tool_options[index]:
                    if index in profile_machines and rid not in profile_machines[index][instances]:
                        continue
                    prior = previous.get(rid, {})
                    target = {**operation,'selectedToolInstances':list(instances)}
                    setup = transition(prior, target, code)
                    at_opening = transition(prior, target, code, opening=True) if setup and openings[rid] else setup
                    # A conservative seed starts setup after the lag. CP-SAT
                    # can improve it by preparing during the wait.
                    begin = max(earliest, handoff_release, resource_free[rid], *(tool_free[inst] for inst in instances))
                    blocks = [resource_blocks.get(rid, ()), *(tool_blocks.get(str(inst), ()) for inst in instances)]
                    while (slot := clocks[rid].slot(begin, setup, duration, at_opening)):
                        busy, start, end = slot
                        blocked_until = max((b for group in blocks for a,b in group if busy < b and end > a), default=busy)
                        if blocked_until > busy:
                            begin = blocked_until
                            continue
                        key = (end, config.get('preferredResource') not in (rid,code), busy, rid, instances)
                        if best_key is None or key < best_key:
                            best_key = key
                            placement = Placement(rid, instances, busy, start, end)
                        break
            if placement:
                rid = placement.resource
                resource_free[rid] = placement.end
                previous[rid] = {**operation,'selectedToolInstances':list(placement.tools)}
                for inst in placement.tools:
                    tool_free[inst] = placement.end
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
