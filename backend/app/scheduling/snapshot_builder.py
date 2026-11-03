"""Normalize scenario-specific inputs into :class:`PlanningSnapshot`."""
from hashlib import sha256
import json
from datetime import datetime, timezone
from typing import Any, Iterable

from .planning_models import PlanningSnapshot, PlanningTask
from app.services.customer_grade import normalize_customer_grade


def _stable_id(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str, separators=(',', ':')).encode()
    return 'snap-' + sha256(raw).hexdigest()[:24]


def _datetime(value):
    """Normalize API/database ISO values before they enter the solver contract."""
    if value is None or isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            return value
    return value


def build_planning_snapshot(*, data_baseline_id: str, rule_version_id: str,
                            tasks: Iterable[dict[str, Any]] = (),
                            resources: Iterable[dict[str, Any]] = (),
                            tooling_instances: Iterable[dict[str, Any]] = (),
                            calendars: Iterable[dict[str, Any]] = (),
                            shutdowns: Iterable[dict[str, Any]] = (),
                            mes_facts: Iterable[dict[str, Any]] = (),
                            frozen_facts: Iterable[dict[str, Any]] = (),
                            material_facts: Iterable[dict[str, Any]] = (),
                            formal_occupancy: Iterable[dict[str, Any]] = (),
                            allow_empty: bool = False, process_workshops: dict | None = None) -> PlanningSnapshot:
    raw_tasks = [dict(item) for item in tasks]
    normalized = []
    for item in raw_tasks:
        if process_workshops is not None:
            metadata = dict(item.get('metadata') or {})
            code = str(metadata.get('process_code') or item.get('process_code') or '')
            workshop = process_workshops.get(code)
            # A default is descriptive metadata, never an operation constraint.
            metadata['default_workshop_code'] = workshop
            item['metadata'] = metadata
        def value(*keys, default=None):
            for key in keys:
                if key in item:
                    return item[key]
            return default
        normalized.append(PlanningTask(
            task_id=str(value('task_id', 'taskId', default='')),
            order_id=str(value('order_id', 'orderId', default='')),
            process_id=str(value('process_id', 'processId', default='')),
            product_id=value('product_id', 'productId'),
            quantity=float(value('quantity', 'plan_quantity', default=0) or 0),
            remaining_quantity=float(value('remaining_quantity', 'remainingQuantity', 'quantity', default=0) or 0),
            duration_minutes=int(float(value('duration_minutes', 'duration', default=0) or 0)),
            earliest_start=_datetime(value('earliest_start', 'earliestStart')),
            latest_finish=_datetime(value('latest_finish', 'latestFinish')),
            due_time=_datetime(value('due_time', 'dueTime')),
            predecessor_task_ids=tuple(str(x) for x in (item.get('predecessor_task_ids') or item.get('predecessorTaskIds') or ())),
            resource_candidates=tuple(str(x) for x in (item.get('resource_candidates') or item.get('resourceCandidates') or ())),
            tooling_requirements=item.get('tooling_requirements') or item.get('toolingRequirements') or {},
            execution_status=str(item.get('execution_status') or item.get('executionStatus') or 'planned'),
            movable=bool(item.get('movable', True)),
            fixed_reason=item.get('fixed_reason') or item.get('fixedReason'),
            source_version_id=item.get('source_version_id') or item.get('sourceVersionId'),
            metadata={
                **dict(item.get('metadata') or {}),
                'customer_grade': normalize_customer_grade(item.get('customer_grade') or item.get('customerGrade') or
                    (item.get('metadata') or {}).get('customer_grade') or (item.get('metadata') or {}).get('customerGrade')),
                **({'constraints': item.get('constraints')} if item.get('constraints') is not None else {}),
                **({'fixed_assignment': item.get('fixed_assignment') or item.get('fixedAssignment')}
                   if item.get('fixed_assignment') is not None or item.get('fixedAssignment') is not None else {}),
            },
        ))
    collections = {
        'tasks': [item.__dict__ for item in normalized],
        'resources': list(resources), 'tooling_instances': list(tooling_instances),
        'calendars': list(calendars), 'shutdowns': list(shutdowns), 'mes_facts': list(mes_facts),
        'frozen_facts': list(frozen_facts), 'material_facts': list(material_facts),
        'formal_occupancy': list(formal_occupancy), 'data_baseline_id': data_baseline_id,
        'rule_version_id': rule_version_id,
    }
    snapshot_hash = _stable_id(collections).replace('snap-', '')
    snapshot = PlanningSnapshot(snapshot_id=_stable_id(collections), data_baseline_id=data_baseline_id,
        rule_version_id=rule_version_id, tasks=tuple(normalized),
        resources=tuple(collections['resources']), tooling_instances=tuple(collections['tooling_instances']),
        calendars=tuple(collections['calendars']), shutdowns=tuple(collections['shutdowns']),
        mes_facts=tuple(collections['mes_facts']), frozen_facts=tuple(collections['frozen_facts']),
        material_facts=tuple(collections['material_facts']), formal_occupancy=tuple(collections['formal_occupancy']),
        snapshot_hash=snapshot_hash,
        input_counts={key: len(value) for key, value in collections.items() if isinstance(value, list)})
    snapshot.validate_complete(allow_empty=allow_empty)
    return snapshot
