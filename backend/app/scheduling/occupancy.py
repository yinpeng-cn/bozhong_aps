"""Normalize persisted production, preparation and physical-tool occupancy."""
from datetime import datetime, timezone

from .work_details import valid_schedule_details


def timestamp(value):
    if value is None:return None
    if not isinstance(value,datetime):value=datetime.fromisoformat(str(value).replace('Z','+00:00'))
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def fixed_task_facts(row):
    row=dict(row)
    details=valid_schedule_details(row) if 'c_resource_id' in row else {}
    start=timestamp(row.get('d_plan_start_time') or row.get('plan_start_time') or row.get('start'))
    end=timestamp(row.get('d_plan_end_time') or row.get('plan_end_time') or row.get('end'))
    setup=timestamp(details.get('setupStart') or row.get('setup_start') or start)
    stored = row.get('j_schedule_details') or {}
    tools = (stored.get('toolInstanceIds') if stored.get('toolingOptional') else
             details.get('toolInstanceIds') or row.get('tool_instance_ids')) or []
    return {'task_id':str(row.get('c_task_id') or row.get('task_id') or ''),
        'order_id':str(row.get('c_order_id') or row.get('order_id') or ''),
        'process_id':row.get('c_order_process_id') or row.get('process_id'),
        'sequence':row.get('n_sequence_no',row.get('sequence')),
        'resource_id':row.get('c_resource_id') or row.get('resource_id') or row.get('resourceId'),
        'start':start,'end':end,'setup_start':min(start,setup) if start and setup else start,
        'tool_instance_ids':list(tools),
        'details':details}
