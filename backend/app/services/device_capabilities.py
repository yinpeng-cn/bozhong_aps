"""Public projection of the equipment ledger. Keep display rules aligned with device-management.js."""
from math import isfinite
import re


def supported_size(capability):
    # An explicitly empty new range supersedes a legacy sizeRange.
    limits = capability.get('dimensionRange')
    if not isinstance(limits, dict):
        limits = capability.get('sizeRange')
    limits = limits if isinstance(limits, dict) else {}
    result = {'unit': 'mm'}
    labels = []
    for axis, label in [('length', '长'), ('width', '宽'), ('height', '高')]:
        for bound in ('Min', 'Max'):
            key = axis + bound
            value = limits.get(key)
            if value is None:
                value = limits.get(f'{axis}_{bound.lower()}')
            try:
                number = float(value)
            except (TypeError, ValueError, OverflowError):
                continue
            if isfinite(number) and number > 0:
                result[key] = int(number) if number.is_integer() else number
        low, high = result.get(axis + 'Min'), result.get(axis + 'Max')
        if low is not None and high is not None:
            labels.append(f'{label} {low}–{high}')
        elif low is not None:
            labels.append(f'{label} ≥{low}')
        elif high is not None:
            labels.append(f'{label} ≤{high}')
    result['label'] = '，'.join(labels) if labels else '不限尺寸'
    return result


def _processes(row, catalog, codes_by_name):
    if row['process_bindings']:
        return [{'code': binding['processCode'], 'name': binding['processName'] or binding['processCode'],
                 'priority': binding['priority'] or 0} for binding in row['process_bindings']]

    capability = row['j_capability_data']
    values = capability.get('processCodes')
    stored_codes = isinstance(values, list)
    if not stored_codes:
        values = capability.get('process') or []
        if not isinstance(values, list):
            values = re.split(r'\s*[/、,，]+\s*', str(values))
    priorities = capability.get('processPriorities') or {}
    if not isinstance(priorities, dict):
        priorities = {}
    items = []
    for value in values:
        if value is None or value == '':
            continue
        value = str(value)
        name = catalog.get(value) or value
        code = value if value in catalog else codes_by_name.get(name)
        if stored_codes and name not in codes_by_name:
            code = value
        try:
            priority = int(priorities.get(name) or 0)
        except (TypeError, ValueError):
            priority = 0
        items.append({'code': code, 'name': name, 'priority': priority})
    known = [item for item in items if item['name'] in codes_by_name]
    return known or items


def device_capability_items(rows, catalog):
    codes_by_name = {}
    for code, name in catalog.items():
        if name:
            # A legacy name alone cannot identify one of several synonymous codes.
            codes_by_name[name] = None if name in codes_by_name else code
    items = []
    for row in rows:
        if row['b_enabled'] is False or row['sourceSystem'] == '联试/回放数据':
            continue
        workshop = row['c_workshop_code'] if row['workshopBindingStatus'] == 'active' else '待配置'
        items.append({
            'sequence': row.get('sequence', len(items) + 1),
            'deviceCode': row['c_resource_code'] or row['c_resource_id'],
            'deviceName': row['c_resource_name'],
            'status': {'offline': '关机', 'maintenance': '维修'}.get(row['c_resource_status'], '开机'),
            'workshop': workshop,
            'supportedSize': supported_size(row['j_capability_data']),
            'processes': _processes(row, catalog, codes_by_name),
        })
    return items
