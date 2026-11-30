"""Device-process handoff delay, measured in elapsed minutes."""
from decimal import Decimal
from math import ceil, isfinite


DEFAULT_PROCESS_WAIT_HOURS = 24


def normalize_process_wait_hours(value):
    if isinstance(value, bool):
        raise ValueError('Process wait must be a number')
    hours = float(value)
    if not isfinite(hours) or hours < 0:
        raise ValueError('Process wait must be finite and nonnegative')
    return hours


def process_wait_hours(binding_data):
    try:
        return normalize_process_wait_hours((binding_data or {}).get('processWaitHours'))
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_PROCESS_WAIT_HOURS


def process_wait_minutes(binding=None):
    hours = process_wait_hours((binding or {}).get('j_binding_data'))
    return ceil(Decimal(str(hours)) * 60)


def inherited_process_wait_minutes(details, binding=None):
    if details.get('processingMode') == 'outsource':
        return 0
    return details.get('processWaitMinutes', process_wait_minutes(binding))
