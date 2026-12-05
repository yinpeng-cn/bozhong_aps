"""Calculate the planned quantity of an operation from Kingdee imposition data."""
from collections import defaultdict
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from fractions import Fraction
from math import ceil


def _decimal(value):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return result if result.is_finite() else None


def operation_plan_quantity(order_quantity, imposition, process_code, legacy_quantity=None):
    if not isinstance(imposition, dict):
        return (legacy_quantity if legacy_quantity is not None else order_quantity), None
    count_value = imposition.get('count')
    count = _decimal(count_value)
    if count_value in (None, '') or count == 0:
        return order_quantity, None
    layout = str(imposition.get('type') or '')
    products = _decimal(order_quantity)
    if products is None or products <= 0:
        return None, '生产工单产品数无效。'
    if layout == '1' and count == 1 and products == products.to_integral_value():
        return order_quantity, None

    checked = (imposition.get('processFlags') or {}).get(str(process_code or ''))
    if checked is False:
        return order_quantity, None
    if checked is not True:
        return None, '工序缺少金蝶「计算数量」设置，请核对工单 BOM 工序。'
    if count is None or count <= 0:
        return None, '工单拼数无效，请核对金蝶生产工单明细。'

    denominator = Decimal(1)
    if layout == '2':
        values = {_decimal(value) for value in imposition.get('denominators') or []}
        if len(values) != 1 or any(value is None or value <= 0 for value in values):
            return None, '混拼工单的 BOM 纸料缺少有效分母，或存在多个不同分母，请核对以 10 开头的子件。'
        denominator = values.pop()
    elif layout != '1':
        return None, '工单的拼版类型未识别，请核对金蝶生产工单明细。'

    rounded = Decimal(ceil(Fraction(products) * Fraction(denominator) / Fraction(count)))
    if rounded >= 10**12:
        return None, '工序计划量超过系统上限，请核对产品数、拼数和分母。'
    return rounded, None


def apply_rolling_operation_quantities(rows, movable_ids):
    """Recalculate the unstarted share once per operation, preserving execution facts."""
    groups = defaultdict(list)
    for row in rows:
        if isinstance(row.get('imposition'), dict):
            groups[row['c_order_id'], row['c_order_process_id']].append(row)
    for group in groups.values():
        movable = [row for row in group if row['c_task_id'] in movable_ids]
        if not movable:
            continue
        first = movable[0]
        planned, issue = operation_plan_quantity(first['n_order_quantity'], first['imposition'], first['c_process_code'])
        if issue:
            for row in movable:
                row['_plan_quantity_issue'] = issue
            continue
        reserved = sum(max(row['n_plan_quantity'], row.get('actual_quantity') or 0)
                       for row in group if row['c_task_id'] not in movable_ids)
        available = max(Decimal(0), Decimal(str(planned)) - reserved)
        existing_total = sum(row['n_plan_quantity'] for row in movable)
        assigned = Decimal(0)
        for row in movable[:-1]:
            share = (available * row['n_plan_quantity'] / existing_total).quantize(
                Decimal('0.000001'), rounding=ROUND_DOWN) if existing_total else Decimal(0)
            row['_rolling_plan_quantity'] = share
            assigned += share
        movable[-1]['_rolling_plan_quantity'] = available - assigned
        for row in movable:
            row['n_planned_quantity'] = planned
