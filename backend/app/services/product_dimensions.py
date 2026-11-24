"""Read product dimensions in millimeters for order entry and equipment matching."""

import re
from decimal import Decimal
from math import isfinite


DIMENSION_AXES = ('length', 'width', 'height')
_PART = r'([+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?)\s*(mm|cm|毫米|厘米)?'
_SEPARATOR = r'(?:\s*[x×*＊,，]\s*|\s+)'
_SPECIFICATION = re.compile(rf'{_PART}{_SEPARATOR}{_PART}(?:{_SEPARATOR}{_PART})?', re.I)


def parse_product_dimensions(value, *, allow_labels=False):
    """Return L/W/H with zero for unspecified dimensions, or None if unrecognized."""
    try:
        if isinstance(value, dict):
            dimensions = tuple(float(value.get(axis, value.get(f'{axis}Value')) or 0) for axis in DIMENSION_AXES)
        else:
            specification = str(value or '').strip()
            match = _SPECIFICATION.search(specification) if allow_labels else _SPECIFICATION.fullmatch(specification)
            if not match or re.search(r'\d', specification[:match.start()] + specification[match.end():]):
                return None
            parts = [(number, unit) for number, unit in zip(match.groups()[::2], match.groups()[1::2]) if number is not None]
            common_unit = parts[-1][1] if not any(unit for _, unit in parts[:-1]) else None
            dimensions = tuple(
                float(Decimal(number).scaleb(1)) if (unit or common_unit or '').lower() in ('cm', '厘米') else float(number)
                for number, unit in parts
            )
    except (ArithmeticError, TypeError, ValueError):
        return None
    if not all(isfinite(number) and number >= 0 for number in dimensions):
        return None
    return dimensions if len(dimensions) == 3 else (*dimensions, 0.0)
