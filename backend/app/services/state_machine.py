"""Explicit state transitions for core APS and MES facts."""
TRANSITIONS = {
    'schedule_version': {'candidate': {'formal', 'archived'}, 'formal': {'archived'}, 'archived': set()},
    'task': {'planned': {'dispatched', 'paused'}, 'dispatched': {'running', 'failed'}, 'running': {'completed', 'paused'}, 'paused': {'planned', 'running'}, 'completed': set(), 'failed': {'planned'}},
    'mes_dispatch': {'reserved': {'sent', 'pending', 'failed'}, 'sent': {'success', 'partial', 'pending', 'failed'}, 'pending': {'sent', 'success', 'failed'}, 'partial': {'sent', 'success', 'failed'}, 'failed': {'sent', 'pending'}, 'success': set()},
}


def validate_transition(entity: str, current: str, target: str) -> None:
    allowed = TRANSITIONS.get(entity, {}).get(current, set())
    if target not in allowed:
        raise ValueError(f'TASK_STATE_CONFLICT:{entity}:{current}->{target}')


def transition(entity: str, current: str, target: str) -> str:
    validate_transition(entity, current, target)
    return target
