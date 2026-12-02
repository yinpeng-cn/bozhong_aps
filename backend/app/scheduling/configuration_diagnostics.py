"""Turn a scheduling prerequisite into a link to the configuration that controls it."""
from datetime import datetime, timezone

from sqlalchemy import text

from .constraint_model import (
    ConstraintService, as_constraints, describe_tooling_conflicts, eligible_tool_instances, load_tool_eligibility_rows,
    load_tool_instances, load_tool_process_bindings, optional_route_tooling, tooling_requirements,
)
from .outsource_inputs import device_bindings, device_times
from .tooling_outages import saved_tooling_conflicts
from app.services.duration import duration_for_quantity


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


def tooling_issue(conflict):
    targets = []
    for detail in conflict.get('toolDetails', []):
        if detail.get('enabled') is False:
            continue
        targets.append({'kind': 'tooling', 'id': detail.get('toolId'), 'code': detail.get('code') or detail['key'],
                        'name': detail.get('name'), 'missing': not detail.get('toolId'),
                        'instanceId': detail.get('instanceId'), 'instanceCode': detail.get('instanceCode')})
    targets.append(process_target(conflict, 'tools'))
    return {**conflict, 'targets': targets}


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
        self.bound_tools = None
        self.instances = None
        self.instance_rows = {}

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
        refs = explicit or ([] if candidates else [b['c_resource_id'] for b in bindings])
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
                if not resource['b_enabled'] or resource['c_resource_status'] != 'available':
                    reason = '未启用或不处于可排产状态'
                elif not resource['c_workshop_code']:
                    reason = '未配置所属车间'
                else:
                    reason = '与当前工序、产品规格或设备规则不匹配'
                if _editable_device(resource):
                    targets.insert(0, device_target(resource, code, 'basic'))
            else:
                name, reason = ref, '未在设备台账中找到，请调整工艺中的限定机台'
            issues.append({**process, 'code': 'RESOURCE_CAPABILITY_MISMATCH', 'message': f'机台 {name} {reason}',
                           'required': not candidates, 'targets': targets})
        if not candidates:
            if not issues:
                issues.append({**process, 'code': 'RESOURCE_CAPABILITY_MISMATCH',
                               'message': '没有匹配的可用机台，请配置设备的工序能力或调整工艺的设备规则',
                               'targets': [device_target({}, code, 'basic'), route_target]})
            return issues, []
        groups, compatible = self._tool_compatibility(operation, candidates)
        equipped = {rid for rid, keys in compatible.items() if all(group & keys for group, _ in groups)}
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
                if equipped:
                    required = bool(rid in equipped and not timed & equipped)
                    if timed and required:
                        message += '；现有工装适用本机，有节拍的机台无法配齐所需工装'
                targets = [process_target(process, 'takt')]
                if _editable_device(r):
                    targets.insert(0, device_target(r, code, 'takt', binding_codes.get(rid)))
                issues.append({**process, 'code': 'ROUTE_DURATION_MISSING', 'required': required,
                               'message': message, 'targets': targets})
        if equipped or not groups:
            return issues, []
        seen = set().union(*compatible.values())
        missing = [{'toolIds': sorted(keys), 'anyTool': any_tool, 'message': '缺少与候选设备及车间匹配的可用工装'}
                   for keys, any_tool in groups if not keys & seen]
        if not missing:
            missing = [{'toolIds': sorted(set().union(*(keys for keys, _ in groups))),
                        'toolGroups': [sorted(keys) for keys, _ in groups], 'message': '同一候选设备无法同时配齐所需工装'}]
        return issues, [{**process, **issue, 'code': 'TOOLING_UNAVAILABLE'} for issue in missing]

    def _tool_compatibility(self, operation, candidates):
        # The solver assigns optional route tools on the equipment it can actually use.
        # They never disqualify a machine that has the required process capability and takt.
        if optional_route_tooling(operation['constraints']):
            return [], {}
        if self.bound_tools is None:
            self.bound_tools = load_tool_process_bindings(self.db)
        required, alternatives = tooling_requirements(operation, self.bound_tools)
        groups = [({key}, False) for key in sorted(required)] + [(set(keys), True) for keys in alternatives]
        compatible = {r['c_resource_id']: set() for r in candidates}
        if not groups:
            return groups, compatible
        needed = required.union(*alternatives)
        if self.instances is None:
            self.instances = load_tool_instances(self.db)
            ids = sorted({i for values in self.instances.values() for i in values})
            self.instance_rows = {r['c_tool_instance_id']: r for r in load_tool_eligibility_rows(self.db, ids)}
        requested = {key: self.instances[key] for key in needed if key in self.instances}
        rows = [self.instance_rows[i] for i in {i for values in requested.values() for i in values}
                if i in self.instance_rows]
        for r in candidates:
            scoped = eligible_tool_instances(self.db, requested, {**operation, 'workshop_code': r['c_workshop_code'],
                'resource_id': r['c_resource_id'], 'resource_code': r['c_resource_code']}, eligibility_rows=rows)
            compatible[r['c_resource_id']] = {key for key, instances in scoped.items() if instances}
        return groups, compatible


def missing_route_issue(route_id):
    if route_id:
        return {'code': 'ROUTE_DATA_MISSING', 'message': '工艺路线缺少有效工序，请维护该路线的工序结构',
                'targets': [process_target({}, 'structure')]}
    return {'code': 'ROUTE_DATA_MISSING', 'message': '订单产品未关联可用工艺路线，请补齐该产品的路线关联后重新校验',
            'targets': []}


def formal_tooling_issues(db, task_ids, formal=None):
    """Recheck only outstanding inherited assignments against their current times and tool records."""
    if not task_ids:
        return []
    if formal is None:
        rows = db.execute(text("""select t.c_task_id,t.c_order_id,o.c_order_no,o.c_product_id,
                p.c_process_code,p.c_process_name
            from t_aps_task_schedule_task t join t_aps_version_schedule_version v using (c_schedule_version_id)
            join t_ord_base_production_order o using (c_order_id)
            left join t_ord_route_order_process op using (c_order_process_id)
            left join t_mst_route_process p on p.c_process_id=op.c_process_id
            where t.c_task_id=any(:ids) and v.c_schedule_status='formal'
              and t.c_task_status in ('planned','ready','paused')"""), {'ids': list(task_ids)}).mappings()
        formal = {r['c_task_id']: r for r in rows}
    checks = saved_tooling_conflicts(db, [tid for tid in task_ids if tid in formal])
    for check in checks:
        check['code'] = 'TOOLING_UNAVAILABLE'
    describe_tooling_conflicts(db, checks)
    issues = []
    for check in checks:
        task_id = check['taskId']
        row = formal[task_id]
        issue = tooling_issue({**check, 'formalToolingTaskId': task_id, 'rerunRequired': False,
            'orderId': row['c_order_id'], 'orderNo': row.get('c_order_no'), 'productId': row.get('c_product_id'),
            'processCode': row.get('c_process_code'), 'processName': row.get('c_process_name')})
        issue['targets'] = [{**t, 'tab': check.get('tab')} for t in issue['targets']
                            if t['kind'] == 'tooling' and t.get('id')]
        issues.append(issue)
    return issues


def attach_run_issues(db, conflicts, operations, orders, resources, inherited):
    """Attach editor targets to solve-time failures. Time windows still need a full rerun."""
    by_task = {op['task_id']: op for op in operations}
    by_order = {o['orderId']: o for o in orders or []}
    by_formal = {r['c_task_id']: r for r in inherited}
    by_ref = {r[key]: r for r in resources for key in ('c_resource_code', 'c_resource_id')}
    formal_blocked = [c['taskId'] for c in conflicts if c.get('code') == 'TOOLING_UNAVAILABLE'
                      and c.get('taskId') in by_formal and not c.get('toolIds')]
    formal_tools = {}
    for issue in formal_tooling_issues(db, formal_blocked, by_formal):
        formal_tools.setdefault(issue['taskId'], []).append(issue)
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
               'processCode': conflict.get('processCode') or op.get('process_code') or formal.get('c_process_code'),
               'processName': conflict.get('processName') or op.get('process_name') or formal.get('c_process_name')}
        base = {**ctx, 'code': code, 'taskId': task_id, 'rerunRequired': True,
                'message': conflict.get('message') or conflict.get('reason')}
        targets = []
        if task_id in formal_blocked and code == 'TOOLING_UNAVAILABLE':
            conflict['formalToolingTaskId'] = task_id
            conflict['configIssues'] = formal_tools.get(task_id, [])
            continue
        if code in ('TOOLING_UNAVAILABLE', 'FORMAL_TOOLING_FACTS_MISSING'):
            issue = tooling_issue({**base, **conflict})
            if formal:
                issue['targets'] = [t for t in issue['targets'] if t['kind'] == 'tooling' and t.get('id')]
            conflict['configIssues'] = [issue]
            continue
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
            targets = missing_route_issue(conflict.get('editableRouteId'))['targets']
        elif code == 'ROUTE_DURATION_MISSING':
            targets = [process_target(ctx, 'takt')]
        elif code in ('OUTSOURCE_RULE_INVALID', 'OUTSOURCE_MODE_INVALID', 'OUTSOURCE_LOT_LIMIT', 'OUTSOURCE_CAPACITY_INSUFFICIENT'):
            targets = [process_target(ctx, 'outsource')]
        conflict['configIssues'] = [{**base, 'targets': targets}]
