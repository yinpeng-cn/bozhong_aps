"""Turn a scheduling prerequisite into a link to the configuration that controls it."""
from datetime import datetime, timezone

from sqlalchemy import text

from .constraint_model import ConstraintService, as_constraints, resource_capability_matches
from .outsource_inputs import device_bindings, device_times
from app.services.duration import duration_for_quantity
from app.services.workshop_binding import valid_workshop


def process_target(process, tab):
    return {'kind': 'process', 'id': process.get('processId'), 'code': process.get('processCode'),
            'name': process.get('processName'), 'tab': tab}


def device_target(row, code, tab, binding_code=None):
    return {'kind': 'device', 'id': row.get('c_resource_id'), 'code': row.get('c_resource_code'),
            'name': row.get('c_resource_name'), 'processCode': code, 'bindingProcessCode': binding_code or code,
            'tab': tab}


def _editable_device(row):
    capability = as_constraints(row.get('j_capability_data'))
    source = capability.get('sourceSystem') or capability.get('source_system')
    replay = source == '联试/回放数据' if source else str(row.get('c_resource_code') or '').startswith('R-REPLAY')
    return row.get('b_enabled') is not False and not replay


class ConfigurationDiagnostics:
    """Use one live resource/binding catalogue for the whole readiness request."""

    def __init__(self, db):
        self.db = db
        self.capacity = ConstraintService(db, datetime.now(timezone.utc), 1)
        self.bindings = device_bindings(db)
        self.catalog = db.execute(text("""select c_resource_id,c_resource_code,c_resource_name,
            c_workshop_code,j_capability_data,c_resource_status,b_enabled from t_res_base_resource
            order by c_resource_code""")).mappings().all()
        self.available = [r for r in self.catalog if r['c_workshop_code'] is not None]
        self.by_ref = {r[key]: r for r in self.catalog for key in ('c_resource_id', 'c_resource_code')}

    def process_issues(self, row, order, constraints, standard_minutes):
        code = row.get('c_process_code')
        operation = {'process_code': code, 'process_name': row.get('c_process_name'),
                     'specification': order.get('c_specification'), 'product_id': order.get('c_product_id'),
                     'constraints': constraints}
        process = {'processId': row.get('c_process_id'), 'processCode': code, 'processName': row.get('c_process_name')}
        route_target = process_target(process, 'devices')
        explicit = (constraints.get('resourceIds') or constraints.get('resource_ids')
                    or constraints.get('resourceCodes') or constraints.get('resourceCandidates') or [])
        if constraints.get('resourceListRequired') and not explicit:
            return [{**process, 'code': 'RESOURCE_CAPABILITY_MISMATCH', 'message': '工艺限定了机台，但尚未选定任何机台',
                     'targets': [route_target]}], []
        candidates = self.capacity.production_candidates(operation, order.get('c_product_id'), self.available)
        allowed_ids = {r['c_resource_id'] for r in candidates}
        bindings = self.bindings.get(code, [])
        issues = []
        # An explicit reference can also point at a disabled, retired or renamed machine.
        # Keep those references navigable even if another permitted machine can already run.
        refs = explicit
        if not refs and not candidates:
            # Timings only load enabled machines. Inspect the ledger as well so a
            # disabled machine with the right capability has a visible diagnosis.
            refs = [b['c_resource_id'] for b in bindings]
            refs.extend(r['c_resource_id'] for r in self.catalog
                        if resource_capability_matches(r, operation, order.get('c_product_id')))
        seen = set()
        for ref in refs:
            resource = self.by_ref.get(ref)
            rid = resource['c_resource_id'] if resource else ref
            if rid in allowed_ids or rid in seen:
                continue
            seen.add(rid)
            targets = [route_target]
            if resource:
                name = resource['c_resource_code']
                reasons = []
                if not resource['b_enabled']:
                    reasons.append('已停用')
                elif resource['c_resource_status'] != 'available':
                    reasons.append('不处于可排产状态')
                if not valid_workshop(resource['c_workshop_code']):
                    reasons.append('未配置所属车间')
                reason = '、'.join(reasons) if reasons else '与当前工序、产品规格或设备规则不匹配'
                if _editable_device(resource):
                    targets.insert(0, device_target(resource, code, 'basic'))
                elif not candidates:
                    targets.insert(0, device_target({}, code, 'basic'))
            else:
                name, reason = ref, '未在设备台账中找到，请调整工艺中的限定机台'
            issues.append({**process, 'code': 'RESOURCE_CAPABILITY_MISMATCH', 'message': f'机台 {name} {reason}',
                           'required': not candidates, 'targets': targets})
        if not candidates:
            if not explicit and len(issues) > 1:
                combined = issues[0]
                combined['message'] = '。'.join(issue['message'] for issue in issues)
                for issue in issues[1:]:
                    for target in issue['targets']:
                        if target not in combined['targets']:
                            combined['targets'].append(target)
                issues = [combined]
            if not issues:
                issues.append({**process, 'code': 'RESOURCE_CAPABILITY_MISMATCH',
                               'message': '没有匹配的可用机台，请配置设备的工序能力或调整工艺的设备规则',
                               'targets': [device_target({}, code, 'basic'), route_target]})
            return issues, []
        if not duration_for_quantity(standard_minutes, constraints, 1):
            minutes, _ = device_times(bindings, 1, constraints)
            timed = {r['c_resource_id'] for r in candidates if r['c_resource_id'] in minutes}
            binding_codes = {r['c_resource_id']: r['c_process_code'] for r in bindings}
            for r in candidates:
                rid = r['c_resource_id']
                if rid in timed:
                    continue
                code_name = r['c_resource_code']
                name = r['c_resource_name']
                label = f'{name}（{code_name}）' if name and name != code_name else code_name
                message = f'机台 {label} 缺少该工序的有效标准节拍'
                required = not timed
                targets = [process_target(process, 'takt')]
                if _editable_device(r):
                    targets.insert(0, device_target(r, code, 'takt', binding_codes.get(rid)))
                issues.append({**process, 'code': 'ROUTE_DURATION_MISSING', 'required': required,
                               'message': message, 'targets': targets})
        return issues, []


def missing_route_issue(route_id, product_id=None):
    if route_id:
        return {'code': 'ROUTE_DATA_MISSING', 'message': '工艺路线缺少有效工序，请维护该路线的工序结构',
                'targets': [process_target({}, 'structure')]}
    return {'code': 'ROUTE_DATA_MISSING', 'message': '订单产品未关联可用工艺路线，请补齐该产品的路线关联后重新校验',
            'targets': [{'kind':'process','tab':'association','productId':product_id,'id':product_id}]}


def attach_run_issues(db, conflicts, operations, orders, resources, inherited):
    """Attach editor targets to solve-time failures. Time windows still need a full rerun."""
    by_task = {op['task_id']: op for op in operations}
    by_order = {o['orderId']: o for o in orders or []}
    by_formal = {r['c_task_id']: r for r in inherited}
    by_ref = {r[key]: r for r in resources for key in ('c_resource_code', 'c_resource_id')}
    for conflict in conflicts:
        code = conflict.get('code')
        task_id = conflict.get('taskId')
        op = by_task.get(task_id, {})
        formal = by_formal.get(task_id, {})
        oid = conflict.get('orderId') or op.get('order_id') or formal.get('c_order_id')
        order = by_order.get(oid, {})
        ctx = {'orderId': oid, 'orderNo': order.get('order') or formal.get('c_order_no'),
               'productId': order.get('product') or op.get('product_id') or formal.get('c_product_id'),
               'routeId': order.get('routeId') or formal.get('c_route_id'),
               'routeCode': order.get('routeCode') or formal.get('c_route_code'),
               'effectiveRouteId': order.get('effectiveRouteId'), 'routeVariant': order.get('routeVariant'),
               'processId': formal.get('c_process_id'),
               'processCode': conflict.get('processCode') or op.get('process_code') or formal.get('c_process_code'),
               'processName': conflict.get('processName') or op.get('process_name') or formal.get('c_process_name')}
        base = {**ctx, 'code': code, 'taskId': task_id, 'rerunRequired': True,
                'message': conflict.get('message') or conflict.get('reason')}
        targets = []
        if code == 'WORKSHOP_CALENDAR_UNAVAILABLE':
            targets = [{'kind': 'calendar', 'code': w, 'name': w} for w in conflict.get('workshopCodes', []) if w]
        elif code == 'RESOURCE_CAPABILITY_MISMATCH':
            rule = op.get('constraints') or {}
            keys = rule.get('resourceIds') or rule.get('resource_ids') or rule.get('resourceCodes') or rule.get('resourceCandidates') or []
            targets = [device_target(by_ref[k], ctx['processCode'], 'basic') for k in keys if k in by_ref and _editable_device(by_ref[k])]
            if not targets and ctx['processCode']:
                targets.append(device_target({}, ctx['processCode'], 'basic'))
            targets.append(process_target(ctx, 'devices'))
        elif code == 'ROUTE_DURATION_MISSING' and conflict.get('missingProcesses'):
            conflict['configIssues'] = [{**base, **p, 'targets': [process_target(p, 'takt')]}
                                        for p in conflict['missingProcesses']]
            continue
        elif code == 'ROUTE_DATA_MISSING':
            targets = missing_route_issue(conflict.get('editableRouteId'),ctx['productId'])['targets']
        elif code == 'ROUTE_DURATION_MISSING':
            targets = [process_target(ctx, 'takt')]
            resource = by_ref.get(conflict.get('resourceId') or formal.get('c_resource_id'))
            if resource and _editable_device(resource):
                targets.insert(0, device_target(resource, ctx['processCode'], 'takt'))
        elif code == 'ROUTE_VARIANT_CHANGED':
            targets = [process_target(ctx, 'structure')]
        elif code in ('OUTSOURCE_RULE_INVALID', 'OUTSOURCE_MODE_INVALID', 'OUTSOURCE_LOT_LIMIT', 'OUTSOURCE_CAPACITY_INSUFFICIENT'):
            targets = [process_target(ctx, 'outsource')]
        conflict['configIssues'] = [{**base, 'targets': targets}]
