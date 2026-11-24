"""Canonical standard-duration conversion used by route integrations and UI writes.

The APS scheduling tables store ``n_standard_duration`` as minutes per order
unit.  External contracts may use minutes, hours, or a throughput value in
pieces per hour; conversion is explicit so a caller cannot silently mix units.
"""
from __future__ import annotations

import re
from math import ceil, isfinite

CANONICAL_DURATION_UNIT = "minute"


def _number(value: object) -> float:
    try:
        result = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ValueError("标准工时必须是数字") from exc
    if result < 0:
        raise ValueError("标准工时不能为负数")
    return result


def duration_to_minutes(value: object, unit: object = "minute") -> float:
    """Convert an explicit duration value to canonical minutes per unit.

    ``piece/hour`` is a rate and therefore converts as ``60 / rate``.  Zero is
    preserved for source data-quality records; callers that require a usable
    operation must validate it separately.
    """
    number = _number(value)
    raw_unit = str(unit or "minute").strip().lower().replace(" ", "")
    if raw_unit in {"minute", "minutes", "min", "m", "分钟", "分", "minute/order", "分钟/工单"}:
        return number
    if raw_unit in {"hour", "hours", "h", "小时", "时", "hour/order", "小时/工单"}:
        return number * 60.0
    if raw_unit in {"second", "seconds", "s", "秒"}:
        return number / 60.0
    if raw_unit in {
        "piece/hour", "pieces/hour", "pieceperhour", "piecesperhour",
        "件/小时", "件/时", "unit/hour", "units/hour", "rate",
    }:
        if number <= 0:
            return 0.0
        return 60.0 / number
    raise ValueError(f"不支持的标准工时单位：{unit}")


def duration_input_metadata(value: object, unit: object = "minute") -> dict:
    """Return canonical value plus traceable source-unit metadata."""
    minutes = duration_to_minutes(value, unit)
    return {
        "standardDuration": minutes,
        "durationUnit": CANONICAL_DURATION_UNIT,
        "durationSourceUnit": str(unit or CANONICAL_DURATION_UNIT),
    }


def route_step_timing(value):
    """Decode the two fields stored by the route editor, including older formatted rates."""
    if not isinstance(value, dict):
        return {}
    rate_text = str(value.get('rate') or '').strip().replace(',', '').replace('，', '')
    match = re.fullmatch(r'(\d+(?:\.\d+)?)(?:\s*[^\d/\s]*/(?:小时|h))?', rate_text, re.IGNORECASE)
    rate = float(match[1]) if match else 0
    timing = {}
    if isfinite(rate) and rate > 0:
        timing.update(ratePerHour=rate, durationSource='APS_TAKT_RATE')
    prep = value.get('prep')
    if prep not in (None, ''):
        try:
            minutes = float(prep)
        except (TypeError, ValueError):
            minutes = -1
        if isfinite(minutes) and minutes >= 0 and (timing or minutes > 0 or value.get('configured')):
            timing['processPrepMinutes'] = minutes
    return timing


def duration_for_quantity(standard_duration: object, constraints: object,
                          quantity: object, planned_quantity: object | None = None) -> int:
    """Resolve the executable minutes for one operation of one order.

    The route editor stores a throughput such as ``10,000 件/小时`` as
    ``60 / rate`` in the route master so it can still display the canonical
    minute value.  That value is minutes per piece, while the solver needs
    the whole order's processing minutes.  Use the explicit rate metadata
    when present; legacy routes without it retain their historical
    whole-order standard-duration semantics and scale only partial work.
    """
    try:
        qty = max(0.0, float(quantity or 0))
    except (TypeError, ValueError):
        qty = 0.0
    metadata = constraints if isinstance(constraints, dict) else {}
    rate = metadata.get("ratePerHour")
    try:
        rate = float(rate) if rate is not None else 0.0
    except (TypeError, ValueError):
        rate = 0.0
    if rate > 0:
        return max(1, ceil(qty * 60.0 / rate))
    try:
        standard = float(standard_duration or 0)
    except (TypeError, ValueError):
        standard = 0.0
    if standard <= 0:
        return 0
    if planned_quantity is None:
        return max(1, ceil(standard))
    try:
        full = max(1.0, float(planned_quantity or 0))
    except (TypeError, ValueError):
        full = 1.0
    return max(1, ceil(standard * min(1.0, qty / full)))
