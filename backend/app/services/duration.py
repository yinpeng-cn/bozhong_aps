"""Canonical standard-duration conversion used by route integrations and UI writes.

The APS scheduling tables store ``n_standard_duration`` as minutes per order
unit.  External contracts may use minutes, hours, or a throughput value in
pieces per hour; conversion is explicit so a caller cannot silently mix units.
"""
from __future__ import annotations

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
