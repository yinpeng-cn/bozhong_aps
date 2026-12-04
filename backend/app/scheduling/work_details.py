"""Persist working-clock facts; never infer processing time from overnight gaps."""
from datetime import datetime
import json
from sqlalchemy import text


def schedule_details(item):
    def stamp(value):
        return value.isoformat() if isinstance(value, datetime) else value
    constraints = item.get('timing_constraints') or {}
    timing = {key: constraints[key] for key in ('ratePerHour', 'processPrepMinutes') if key in constraints}
    return {
        **(item.get('route_snapshot') or {}),
        **({'routeTiming':timing} if timing else {}),
        **({'toolingDisplay': item['tooling_display']} if item.get('tooling_display') else {}),
        **({'processWaitMinutes': item['process_wait_minutes']} if 'process_wait_minutes' in item else {}),
        **({'routeHandoffAt': stamp(item['route_handoff_at'])} if item.get('route_handoff_at') else {}),
        **({'processingMode': 'outsource', 'outsourceRule': item['outsource_rule']}
           if item.get('processing_mode') == 'outsource' else {}),
        'resourceId': item['resource_id'], 'workshopCode':item.get('workshop_code'), 'start': stamp(item['start']), 'end': stamp(item['end']),
        'processingMinutes': item['processing_minutes'], 'setupMinutes': item['setup_minutes'],
        'setupStart': stamp(item['setup_start']), 'toolInstanceIds': item['tool_instance_ids'],
        'workSegments': [{k: stamp(v) for k, v in segment.items()} for segment in item['work_segments']],
    }


def save_schedule_details(db, task_id, item):
    db.execute(text('update t_aps_task_schedule_task set j_schedule_details=cast(:details as jsonb) where c_task_id=:id'),
               {'id': task_id, 'details': json.dumps(schedule_details(item))})


def valid_schedule_details(row):
    details = row.get('j_schedule_details') or {}
    try:
        if (details.get('resourceId') == row['c_resource_id']
                and datetime.fromisoformat(details['start']) == row['d_plan_start_time']
                and datetime.fromisoformat(details['end']) == row['d_plan_end_time']):
            return details
    except (ValueError, TypeError, KeyError):
        pass
    return {}
