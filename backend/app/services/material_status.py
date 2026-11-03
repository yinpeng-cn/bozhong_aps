"""Deterministic order material gate calculation shared by imports and APIs."""

from collections import defaultdict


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
