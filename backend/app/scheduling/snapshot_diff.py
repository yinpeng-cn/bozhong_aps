"""Diff two normalized planning snapshots for migration audit."""
def diff_snapshots(previous, current):
    old = {task.task_id: task for task in previous.tasks}
    new = {task.task_id: task for task in current.tasks}
    added = sorted(set(new) - set(old)); removed = sorted(set(old) - set(new))
    changed = sorted(task_id for task_id in set(old) & set(new) if old[task_id] != new[task_id])
    old_fixed = {task_id for task_id, task in old.items() if not task.movable}
    new_fixed = {task_id for task_id, task in new.items() if not task.movable}
    return {'taskAdded': added, 'taskRemoved': removed, 'taskChanged': changed,
            'fixedTaskChanged': sorted(old_fixed ^ new_fixed),
            'resourceChanged': previous.resources != current.resources,
            'toolingChanged': previous.tooling_instances != current.tooling_instances,
            'calendarChanged': previous.calendars != current.calendars,
            'mesFactChanged': previous.mes_facts != current.mes_facts}
