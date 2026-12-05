"""Deterministic order material gate calculation shared by imports and APIs."""

from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal


def calculate_material_status(bom_items, details):
    """Return ``UNKNOWN``, ``SHORTAGE`` or ``READY`` from BOM and readiness facts.

    A ``substituteGroup`` is an OR group: one valid, sufficient alternative
    satisfies the group. Items without a group are mandatory AND items.
    """
    rows = {str(row.get('materialId') or row.get('c_material_id')): row for row in details}
    groups = defaultdict(list)
    mandatory = []
    for item in bom_items or []:
        material = item.get('materialId') or item.get('c_material_id')
        if not material:
            return 'UNKNOWN'
        group = item.get('substituteGroup') or item.get('substitute_group')
        (groups[str(group)].append(item) if group else mandatory.append(item))
    if not bom_items:
        return 'UNKNOWN'
    unknown = False
    shortage = False

    def valid(row, item):
        if not row:
            return False
        try:
            required = float(row.get('requiredQuantity', row.get('n_required_quantity')) or 0)
            available = float(row.get('availableQuantity', row.get('n_available_quantity')))
        except (TypeError, ValueError):
            return False
        state = str(row.get('materialReadyStatus', row.get('c_material_ready_status')) or 'UNKNOWN').upper()
        return required > 0 and available >= 0 and state not in ('UNKNOWN', 'UNVERIFIED', '待核验') and available >= required

    def shortage_row(row, item):
        try:
            required = float(row.get('requiredQuantity', row.get('n_required_quantity')) or 0)
            available = float(row.get('availableQuantity', row.get('n_available_quantity')) or 0)
            state = str(row.get('materialReadyStatus', row.get('c_material_ready_status')) or 'UNKNOWN').upper()
            return required > 0 and available < required and state not in ('UNKNOWN', 'UNVERIFIED', '待核验')
        except (TypeError, ValueError):
            return False

    for item in mandatory:
        row = rows.get(str(item.get('materialId') or item.get('c_material_id')))
        if not row:
            unknown = True
        elif valid(row, item):
            continue
        elif shortage_row(row, item):
            shortage = True
        else:
            unknown = True
    for alternatives in groups.values():
        candidates = [rows.get(str(item.get('materialId') or item.get('c_material_id'))) for item in alternatives]
        if any(valid(row, item) for row, item in zip(candidates, alternatives)):
            continue
        if any(row is None or str(row.get('materialReadyStatus', row.get('c_material_ready_status')) or 'UNKNOWN').upper() in ('UNKNOWN', 'UNVERIFIED', '待核验') for row in candidates):
            unknown = True
        elif any(shortage_row(row, item) for row, item in zip(candidates, alternatives)):
            shortage = True
        else:
            unknown = True
    if unknown:
        return 'UNKNOWN'
    if shortage:
        return 'SHORTAGE'
    return 'READY'


def purchase_readiness(materials, *, quantity_ratio=1, as_of=None):
    """Summarize order-specific receipts and find the first fully covered instant."""

    def quantity(value):
        result = Decimal(str(value))
        if not result.is_finite() or result < 0:
            raise ValueError('物料数量必须是非负有限数')
        return result

    as_of = as_of or datetime.now(timezone.utc)
    items = []
    coverage_times = []
    uncovered = False
    for material in materials:
        code = material['materialCode']
        required = quantity(material['requiredQuantity']) * quantity(quantity_ratio)
        if not code or required <= 0:
            raise ValueError('用料清单需要物料编码和正需求数量')
        available = expected = overdue = Decimal(0)
        pending = defaultdict(Decimal)
        purchases = material['purchases']
        dates = set()
        for purchase in purchases:
            received = quantity(purchase['availableQuantity'])
            requested = quantity(purchase['expectedQuantity'])
            available += received
            expected += requested
            if purchase.get('arrivalTime'):
                when = datetime.fromisoformat(purchase['arrivalTime'])
                if when.utcoffset() is None:
                    raise ValueError('到货日期缺少时区')
                dates.add(when)
                outstanding = max(0, requested - received)
                if when <= as_of:
                    overdue += outstanding
                else:
                    pending[when] += outstanding
        shortage = max(0, required - available)
        covered_at = None
        if shortage:
            remaining = shortage
            for when, amount in sorted(pending.items()):
                remaining -= amount
                if remaining <= 0:
                    covered_at = when
                    coverage_times.append(when)
                    break
            if covered_at is None:
                uncovered = True
        items.append({**material, 'requiredQuantity':float(required), 'availableQuantity':float(available),
                      'expectedQuantity':float(expected) if purchases else None, 'shortage':float(shortage),
                      'overdueQuantity':float(min(shortage, overdue)),
                      'arrivalTimes':[d.isoformat() for d in sorted(dates)],
                      'coveredAt':covered_at.isoformat() if covered_at else None})
    status = 'UNKNOWN' if not items else 'SHORTAGE' if any(x['shortage'] for x in items) else 'READY'
    eta = max(coverage_times).isoformat() if coverage_times and not uncovered else None
    if eta:
        status = 'EXPECTED'
    return {'source':'K3_PUR_REQUISITION', 'status':status, 'items':items, 'expectedArrivalTime':eta}


def material_allows_schedule(order):
    status = order.get('c_material_ready_status')
    return status in ('READY', '齐套', '已齐套') or (status == 'EXPECTED' and bool(order.get('d_expected_arrival_time')))


def purchase_material_gate_sql(order_alias="o"):
    """Read effective status and arrival without changing a planning snapshot."""
    return f"""cross join lateral (
        select case when {order_alias}.c_material_ready_status='EXPECTED'
                         and {order_alias}.j_purchase_materials is not null
                    then aps_future_purchase_eta({order_alias}.j_purchase_materials, statement_timestamp())
                    else {order_alias}.d_expected_arrival_time end as d_expected_arrival_time
    ) purchase_eta cross join lateral (
        select case when {order_alias}.c_material_ready_status='EXPECTED'
                         and purchase_eta.d_expected_arrival_time is null then 'SHORTAGE'
                    else {order_alias}.c_material_ready_status end as c_material_ready_status,
               purchase_eta.d_expected_arrival_time
    ) material_gate"""
