"""Deterministic result validation shared by all planning scenarios."""
from collections import defaultdict
from typing import Any, Iterable

from app.services.error_codes import RESOURCE_OVERLAP, TOOLING_OVERLAP, FROZEN_TASK_MOVED


def validate_plan(tasks: Iterable[dict[str, Any]], *, calendars=None, unavailable=None,
                  predecessors=None, frozen=None) -> dict[str, Any]:
    errors = []
    rows = [dict(row) for row in tasks]
    by_resource = defaultdict(list)
    by_tool = defaultdict(list)
    for row in rows:
        start = row['start'] if 'start' in row else row.get('plan_start_time')
        end = row['end'] if 'end' in row else row.get('plan_end_time')
        external = row.get('processing_mode') == 'outsource' or (row.get('details') or {}).get('processingMode') == 'outsource'
        if start is None or end is None or end < start or (end == start and not external):
            errors.append({'code': 'TASK_TIME_INVALID', 'taskIds': [row.get('task_id')], 'message': '任务时间范围无效'})
            continue
        busy_start=row.get('setup_start') or start
        resource = row.get('resource_id') or row.get('resourceId')
        if resource:
            by_resource[str(resource)].append((busy_start, end, row))
        tools = row.get('tool_instance_ids') or row.get('toolInstances') or []
        for tool in tools:
            by_tool[str(tool)].append((busy_start, end, row))
        if row.get('movable') is False and row.get('planned_start') is not None and start != row['planned_start']:
            errors.append({'code': FROZEN_TASK_MOVED, 'taskIds': [row.get('task_id')], 'message': '固定任务发生移动'})
    for resource, intervals in by_resource.items():
        intervals.sort(key=lambda value: value[0])
        left=intervals[0]
        for right in intervals[1:]:
            if right[0] < left[1]:
                errors.append({'code': RESOURCE_OVERLAP, 'taskIds': [left[2].get('task_id'), right[2].get('task_id')], 'resourceId': resource, 'message': '设备时间冲突'})
            if right[1]>left[1]:left=right
    for tool, intervals in by_tool.items():
        intervals.sort(key=lambda value: value[0])
        left=intervals[0]
        for right in intervals[1:]:
            if right[0] < left[1]:
                errors.append({'code': TOOLING_OVERLAP, 'taskIds': [left[2].get('task_id'), right[2].get('task_id')], 'toolInstanceId': tool, 'message': '工装实例时间冲突'})
            if right[1]>left[1]:left=right
    return {'valid': not errors, 'errors': errors}
