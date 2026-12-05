"""Resolve the route editor's order-specific outsourcing rules for every planning entry point."""

from hashlib import sha256
import json
from math import ceil

from sqlalchemy import text

from app.services.dispatch_boundary import PENDING_SCHEDULE
from app.services.duration import duration_to_minutes, route_step_timing
from app.services.order_route import ensure_order_route, order_route_locked_sql, select_order_variant
from app.services.operation_quantity import operation_plan_quantity


OUTSIDE_MODES = ('可委外', '必须委外')
RECEIVED = ('已回厂验收', '已完成')


def load_order_policies(db, order_ids, *, lock_routes=True):
    if not order_ids:
        return {}
    # Variants and older outsourcing records use the plan pool's display number.
    # Compute line suffixes over the same pool before filtering the requested IDs.
    orders = db.execute(text(f"""with pool as (
        select o.c_order_id,o.c_order_no,o.c_order_line_no,o.c_product_id,o.c_route_id,o.c_route_code,
            o.n_order_quantity,o.j_route_snapshot->'erpImposition' as imposition,
            count(*) over(partition by coalesce(o.c_order_no,o.c_order_id)) as lines,
            row_number() over(partition by coalesce(o.c_order_no,o.c_order_id) order by o.c_order_id) as line_index
        from t_ord_base_production_order o where not o.b_source_excluded and o.c_order_status <> 'source_excluded'
    ) select o.*,r.c_route_id as route_id,r.j_route_data->'variants' as variants,r.j_route_data->'processes' as standard_steps,
        (select jsonb_build_object('revision',t.j_schedule_details->>'routeRevision',
                  'variant',t.j_schedule_details->>'routeVariant') from t_aps_task_schedule_task t
         join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
         where t.c_order_id=o.c_order_id and v.c_schedule_status='formal' and t.c_task_status<>'cancelled' and t.j_schedule_details ? 'routeRevision'
         order by t.c_task_id limit 1) as formal_route,
        {order_route_locked_sql('o.c_order_id')} as route_locked,
        (select op.c_route_id from t_ord_route_order_process op where op.c_order_id=o.c_order_id
         and op.c_process_status<>'superseded' order by op.n_sequence_no limit 1) as bound_route_id
      from pool o left join lateral (
        select c_route_id,j_route_data from t_mst_route_process_route r
        where case when nullif(o.c_route_id,'') is not null then r.c_route_id=o.c_route_id
            when nullif(o.c_route_code,'') is not null then r.c_route_code=o.c_route_code
            else r.c_route_status='active' and (r.c_product_id=o.c_product_id or exists (
                select 1 from t_mst_product_product p where o.c_product_id in (p.c_product_id,p.c_product_code)
                and r.c_product_id in (p.c_product_id,p.c_product_code))) end
        order by r.c_route_version desc,r.c_route_id limit 1 {"for share of r" if lock_routes else ""}
      ) r on true where o.c_order_id=any(:ids)"""), {'ids': list(order_ids)}).mappings()
    policies = {}
    aliases = {}
    for order in orders:
        oid = order['c_order_id']
        base = order['c_order_no'] or oid
        line = str(order['c_order_line_no'] or order['line_index']).zfill(2)
        display = f'{base}-{line}' if order['lines'] > 1 else base
        keys = {oid, display}
        variants = order['variants'] or []
        standard = variants[0] if variants else {}
        variant = select_order_variant(variants, oid, display)
        frozen = (order.get('formal_route') or {}) if order.get('route_locked') else {}
        if order.get('route_locked') and order.get('bound_route_id'):
            bound = order['bound_route_id']
            saved_variant = next((v for v in variants[1:] if v.get('routeId') == bound), None)
            if saved_variant is not None:
                variant = saved_variant
            elif bound != order['route_id']:
                # The original variant may have since been merged or deleted.
                variant = {}
            elif variant.get('routeId') and variant['routeId'] != bound:
                variant = standard
        config = variant.get('config') or {}
        steps = variant.get('processes')
        revision_input = [order['route_id'], variant.get('code'), steps if steps is not None else order.get('standard_steps'),
                          {key: config.get(key) for key in ('takt','tools','devices','deviceRules','outsourceRules')}]
        revision = sha256(json.dumps(revision_input, ensure_ascii=False, sort_keys=True,
                                     separators=(',',':'), default=str).encode()).hexdigest()
        effective_route = (order.get('bound_route_id') if order.get('route_locked') else None) or variant.get('routeId') or order['route_id']
        policies[oid] = {'revision': frozen.get('revision') or revision,
                         'orderQuantity': order.get('n_order_quantity'), 'imposition': order.get('imposition'),
                         'orderAliases':sorted(keys), 'route': order['route_id'], 'rules': config.get('outsourceRules') or {},
                         'effectiveRoute': effective_route,
                         'variant': frozen.get('variant') or variant.get('code'), 'steps': variant.get('processes'),
                         'locked': bool(order.get('route_locked')), 'takt': config.get('takt') or {},
                         'deviceRules': config.get('deviceRules') or {}, 'legacyDevices': config.get('devices') or {},
                         'tools': config.get('tools') or {},
                         'commitments': {}}
        for key in keys:
            aliases[key] = oid
    records = db.execute(text("""select * from t_aps_outsource_task where c_order_id=any(:keys)
        and c_task_status in ('已确认待发出','已回厂验收','已完成')"""), {'keys':list(aliases)}).mappings()
    for record in records:
        data = record['j_extra_data'] or {}
        # Older UI versions stored the total order qty in n_quantity.
        qty = float(data.get('outsourceQty') or record['n_quantity'] or 0)
        if qty > 0:
            policies[aliases[record['c_order_id']]]['commitments'][record['c_process']] = {
                'id': record['c_task_id'], 'quantity': qty, 'status': record['c_task_status'],
                'lead': float(record['n_lead_time_days'] or 0), 'returnedAt': record['d_returned_time'],
                'supplier': record['c_supplier']}
    return policies


def effective_order_steps(db, order_id, policy, *, materialize=False):
    """Use the selected route version for planning and preserve the executed order's original chain."""
    policy = policy or {}
    def with_plan_quantity(rows):
        result = []
        for row in rows:
            quantity, issue = operation_plan_quantity(policy.get('orderQuantity'), policy.get('imposition'),
                                                      row['c_process_code'], row.get('n_planned_quantity'))
            result.append({**row, 'n_planned_quantity': quantity, 'plan_quantity_issue': issue})
        return result

    def order_steps():
        return db.execute(text("""select op.c_order_process_id,op.c_route_id,op.c_process_id,op.n_sequence_no,
            op.n_planned_quantity,p.n_standard_duration,p.c_process_code,p.c_process_name,p.j_process_constraints
            from t_ord_route_order_process op left join t_mst_route_process p on p.c_process_id=op.c_process_id
            where op.c_order_id=:order and op.c_process_status<>'superseded' order by op.n_sequence_no"""),
            {'order':order_id}).mappings().all()

    route = policy.get('effectiveRoute') or policy.get('route')
    if policy.get('locked'):
        rows = order_steps()
        facts = db.execute(text("""select distinct on(t.c_order_process_id) t.c_order_process_id,t.j_schedule_details
            from t_aps_task_schedule_task t join t_aps_version_schedule_version v
              on v.c_schedule_version_id=t.c_schedule_version_id
            where v.c_schedule_status='formal' and t.c_order_id=:order and t.c_task_status<>'cancelled' and t.j_schedule_details ? 'routeConstraints'
            order by t.c_order_process_id,t.c_task_id"""), {'order':order_id}).mappings()
        saved = {r['c_order_process_id']: r['j_schedule_details'] for r in facts}
        return with_plan_quantity([{**r, 'saved_route':saved.get(r['c_order_process_id'], {})} for r in rows])
    if not route:
        return with_plan_quantity(order_steps())
    rows = db.execute(text("""select c_process_id,c_route_id,n_sequence_no,c_process_code,c_process_name,
        n_standard_duration,j_process_constraints from t_mst_route_process
        where c_route_id=:route order by n_sequence_no"""), {'route':route}).mappings().all()
    steps = policy.get('steps')
    if isinstance(steps, list):
        by_id = {r['c_process_id']:r for r in rows}
        by_code = {r['c_process_code']:r for r in rows}
        effective = []
        for index, step in enumerate(steps, 1):
            selected = by_id.get(step.get('processId')) if step.get('processId') else by_code.get(step.get('processCode'))
            if selected is None:
                return []
            effective.append({**selected, 'n_sequence_no':index})
        rows = effective
    elif not rows:
        return with_plan_quantity(order_steps())
    if materialize and rows:
        ensure_order_route(db, order_id, route, with_plan_quantity(rows))
        return with_plan_quantity(order_steps())
    return with_plan_quantity(rows)


def process_policy(policy, name, code, original=None, saved_route=None):
    policy = policy or {}
    fact = policy.get('commitments', {}).get(name) or policy.get('commitments', {}).get(code)
    if policy.get('locked') and isinstance(saved_route, dict) and 'routeConstraints' in saved_route:
        return {**saved_route['routeConstraints'], 'toolingOptional': True}, fact
    constraints = {**(original or {}), 'toolingOptional': True}
    takt = policy.get('takt', {})
    constraints.update(route_step_timing(takt.get(code, takt.get(name))))
    if 'processPrepMinutes' not in constraints and (constraints.get('ratePerHour') or constraints.get('setupMinutes')):
        constraints['processPrepMinutes'] = float(constraints.get('setupMinutes') or 0)
    def configured(field):
        values = policy.get(field) or {}
        return values.get(code, values.get(name))
    devices = configured('deviceRules')
    legacy_devices = configured('legacyDevices')
    if devices is None and isinstance(legacy_devices, list) and legacy_devices:
        devices = {'mode':'限定设备', 'devices':legacy_devices}
    if isinstance(devices, dict):
        for key in ('resourceCandidates','resourceCodes','resourceIds','resource_ids','excludedResources','resourceListRequired','preferredResource'):
            constraints.pop(key, None)
        picked = [str(value).strip().split()[0] for value in devices.get('devices', []) if str(value or '').strip()]
        if devices.get('mode') == '限定设备':
            constraints.update(resourceCandidates=picked, resourceListRequired=True)
        elif devices.get('mode') == '排除设备':
            constraints['excludedResources'] = picked
        if str(devices.get('preferred') or '').strip():
            constraints['preferredResource'] = str(devices['preferred']).strip().split()[0]
    tools = configured('tools')
    if isinstance(tools, (list, dict)):
        for key in ('toolIds','toolCodes','tool_ids','toolGroups','tool_groups'):
            constraints.pop(key, None)
        keys = tools if isinstance(tools, list) else tools.get('toolIds') or []
        constraints.update(toolIds=list(dict.fromkeys(keys)), explicitTooling=True)
        if isinstance(tools, dict) and tools.get('toolGroups'):
            constraints['toolGroups'] = tools['toolGroups']
    rule = configured('rules') or constraints.get('outsourceRule')
    if rule:
        rule = dict(rule)
        rule['capacityKey'] = rule.get('supplier') or f"{policy.get('route') or ''}/{code or name}"
        constraints['outsourceRule'] = rule
    return constraints, fact


def route_snapshot(policy, constraints, standard_minutes, path=None):
    return {'routeRevision': (policy or {}).get('revision'), 'routeVariant': (policy or {}).get('variant'),
            'effectiveRouteId': (policy or {}).get('effectiveRoute'), 'routeConstraints': dict(constraints), 'routeStandardMinutes': float(standard_minutes or 0),
            'routePath': path}


def allowed_device(constraints, resource_id, resource_code):
    keys = {resource_id, resource_code}
    allowed = constraints.get('resourceIds') or constraints.get('resource_ids') or constraints.get('resourceCodes') or constraints.get('resourceCandidates')
    if (allowed or constraints.get('resourceListRequired')) and not keys.intersection(allowed or ()):
        return False
    return not keys.intersection(constraints.get('excludedResources') or ())

def outside_allowed(constraints):
    return (constraints.get('outsourceRule') or {}).get('mode') in OUTSIDE_MODES


def committed_parts(quantity, constraints, fact):
    """Each part has the same route sequence. Only an authorised split changes its quantity."""
    if not fact:
        return [(quantity, constraints)]
    external = min(quantity, fact['quantity'])
    parts = []
    if external < quantity:
        remainder = constraints if (constraints.get('outsourceRule') or {}).get('mode') == '必须委外' else {
            **constraints, 'outsourceRule': {'mode':'自制'}}
        parts.append((quantity - external, remainder))
    if external and fact['status'] not in RECEIVED:
        rule = dict(constraints.get('outsourceRule') or {})
        rule.update(mode='必须委外', leadTimeDays=fact['lead'], commitmentId=fact['id'])
        if fact['supplier']:
            rule.update(supplier=fact['supplier'], capacityKey=fact['supplier'])
        # A confirmed order may predate the route editor. Keep its accepted lot.
        rule.setdefault('maxQty', external)
        rule.setdefault('capacityPerDay', ceil(external / max(1, fact['lead'])))
        parts.append((external, {**constraints,'outsourceRule':rule}))
    return parts


def device_bindings(db, codes=None):
    if db is None or (codes is not None and not codes):
        return {}
    rows = db.execute(text("""select p.c_process_code,r.c_resource_id,r.c_resource_code,
        b.n_standard_takt,b.c_takt_unit,b.n_setup_minutes,b.j_binding_data,
        r.j_capability_data->'routeProcessAliases'->p.c_process_code as aliases
        from t_res_process_binding b join t_mst_local_process p on p.c_process_id=b.c_process_id
        join t_res_base_resource r on r.c_resource_id=b.c_resource_id
        where b.c_status='active' and p.c_status='active' and r.b_enabled
          and r.c_resource_status='available'
        order by p.c_process_code,b.c_binding_id""")).mappings().all()
    by_code = {}
    for row in rows:
        code = row['c_process_code']
        if codes is None or code in codes:
            by_code.setdefault(code, {})[row['c_resource_id']] = row
    for row in rows:
        aliases = row['aliases']
        if isinstance(aliases, list):
            for code in aliases:
                if isinstance(code, str) and (codes is None or code in codes):
                    by_code.setdefault(code, {}).setdefault(row['c_resource_id'], row)
    return {code: list(bindings.values()) for code, bindings in by_code.items()}


def device_times(bindings, quantity, constraints):
    durations, setups = {}, {}
    for row in bindings:
        if not allowed_device(constraints, row['c_resource_id'], row['c_resource_code']):
            continue
        try:
            takt = duration_to_minutes(row['n_standard_takt'], row['c_takt_unit'] or 'minute')
        except ValueError:
            takt = 0
        for key in (row['c_resource_id'], row['c_resource_code']):
            if takt > 0:
                durations[key] = max(1, ceil(takt * quantity))
            if 'processPrepMinutes' not in constraints:
                setups[key] = max(0, float(row['n_setup_minutes'] or 0))
    return durations, setups


def device_changeovers(bindings):
    return {key: ceil(float(row['n_setup_minutes'])) for row in bindings
            if row.get('n_setup_minutes')
            for key in (row['c_resource_id'], row['c_resource_code'])}


def dispatch_blocks(db, rows):
    external = [row for row in rows if (row.get('j_schedule_details') or {}).get('processingMode') == 'outsource'
                and row.get('c_task_status') != 'cancelled']
    policies = load_order_policies(db, {row['c_order_id'] for row in external}) if external else {}
    waiting = {}
    blocks = {}
    for row in external:
        oid = row['c_order_id']
        commitments = policies.get(oid, {}).get('commitments', {})
        fact = commitments.get(row.get('c_process_name')) or commitments.get(row.get('c_process_code'))
        blocks[row['c_task_id']] = '委外加工通过委外任务发出'
        if not fact or fact['status'] not in RECEIVED or fact['quantity'] < float(row['n_plan_quantity']):
            waiting[oid] = min(waiting.get(oid, row['n_sequence_no']), row['n_sequence_no'])
    unscheduled = {}
    for row in rows:
        sequence = row.get('n_sequence_no')
        if row.get('c_task_status') in ('paused', PENDING_SCHEDULE) and sequence is not None:
            order = row['c_order_id']
            unscheduled[order] = min(unscheduled.get(order, sequence), sequence)
    for row in rows:
        order, sequence = row['c_order_id'], row.get('n_sequence_no')
        if sequence is None:
            continue
        if order in unscheduled and sequence > unscheduled[order] and row.get('c_task_status') in ('planned', 'ready'):
            blocks.setdefault(row['c_task_id'], '前序工序已暂停或待排产，重排后才能下发')
        if order in waiting and sequence > waiting[order]:
            blocks.setdefault(row['c_task_id'], '前序委外尚未足量回厂验收')
    return blocks
