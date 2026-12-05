"""Keep reported work and its unreported remainder distinct across plan versions."""
from datetime import timedelta
from decimal import Decimal, ROUND_CEILING

from app.services.execution_completion import remaining_to_schedule
from .occupancy import timestamp
from .work_details import valid_schedule_details


def inherited_details(row):
    details = dict(row.get('j_schedule_details') or {})
    details['executionSourceTaskIds'] = list(dict.fromkeys([*details.get('executionSourceTaskIds', []), row['c_task_id']]))
    return details


def can_split_reported(row):
    # A cumulative report alone never ends work on the original booking.
    if not row.get('explicit_completion'):
        return False
    if row.get('dispatch_status') not in (None, 'success'):
        return False
    state = row.get('c_task_status')
    if state not in ('dispatched','running','in_progress'):
        return False
    if row.get('b_frozen'):
        reason = row.get('c_freeze_reason')
        # Older MES writes froze running tasks without a reason. The report
        # is required in both formats; a separate manual freeze is preserved.
        if (row.get('j_schedule_details') or {}).get('independentFreeze') or (
                reason != 'MES执行锁' and (reason or state == 'dispatched')):
            return False
    actual = row.get('actual_quantity') or 0
    return bool(row.get('report_event_count') and actual > 0 and
                remaining_to_schedule(row['n_plan_quantity'], actual, True) > 0)


def split_tag(source, part):
    return {'sourceVersionId':source['c_schedule_version_id'], 'sourceTaskId':source['c_task_id'], 'part':part}


def reported_prefix(source):
    """Preserve setup, device and tools, reserving the reported share of working minutes.

    Only a quantity was reported. The prefix is a portion of the old planned
    work segments, not an invented MES execution timestamp. For legacy rows
    without segments, keep the whole original reservation conservatively.
    """
    details = inherited_details(source)
    details['rollingSplit'] = split_tag(source, 'reported')
    actual = Decimal(str(source['actual_quantity']))
    end = source['d_plan_end_time']
    saved = valid_schedule_details(source)
    segments = saved.get('workSegments') or []
    try:
        intervals = [(timestamp(s['start']), timestamp(s['end'])) for s in segments]
        boundaries = (source['d_plan_start_time'], *(a for _,a in intervals))
        valid = all(prev <= a < b <= end for prev,(a,b) in zip(boundaries,intervals))
    except (ValueError, TypeError, KeyError):
        intervals, valid = [], False
    if intervals and valid:
        minutes = sum((b-a).total_seconds() for a,b in intervals)/60
        count = int((Decimal(str(minutes))*actual / Decimal(str(source['n_plan_quantity']))).to_integral_value(rounding=ROUND_CEILING))
        remaining = timedelta(minutes=max(1, count))
        prefix = []
        for begin, stop in intervals:
            end = min(stop, begin + remaining)
            prefix.append({'start':begin.isoformat(), 'end':end.isoformat()})
            remaining -= end - begin
            if remaining <= timedelta():
                break
        details.update(end=end.isoformat(), workSegments=prefix, processingMinutes=count)
    return {**source, 'n_plan_quantity':actual, 'd_plan_end_time':end, 'c_task_status':'completed',
            '_actual_completion_at':source.get('last_production_report_at'),
            'c_freeze_reason':'已报工数量滚动结转', 'b_frozen':True, 'j_schedule_details':details}
