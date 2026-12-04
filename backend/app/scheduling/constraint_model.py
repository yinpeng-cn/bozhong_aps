"""Shared hard-constraint primitives used by all APS planning paths.

The service deliberately contains only deterministic, database-independent
rules.  Callers supply operation dictionaries and use the same transition
semantics for primary scheduling, rolling scheduling and promise evaluation.
"""
import json
from datetime import datetime, timedelta, timezone
from math import ceil, floor, isfinite
from zoneinfo import ZoneInfo
from sqlalchemy import text
from app.services.product_dimensions import DIMENSION_AXES, parse_product_dimensions
from app.services.workshop_binding import valid_workshop

TRANSITION_FIELDS = ('changeoverMinutes', 'setupMinutes', 'changeMoldMinutes', 'trialMinutes', 'cleaningMinutes', 'lineClearMinutes')
COMBINATION_TRANSITION_MODE = 'max_parallel'

def as_constraints(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value) or {}
        except (TypeError, ValueError):
            return {}
    return {}

def optional_route_tooling(constraints):
    """Older route-editor snapshots used explicitTooling for the same configured list."""
    c = as_constraints(constraints)
    return bool(c.get('toolingOptional') or c.get('explicitTooling'))


def tooling_requirements(operation, process_bindings=None):
    """Return normalized AND tools and OR groups for every planning path."""
    c = as_constraints(operation.get('constraints') or operation.get('_constraints'))
    required = {str(x) for x in (c.get('toolIds') or c.get('toolCodes') or c.get('tool_ids') or [])}
    groups = []
    for raw in (c.get('toolGroups') or c.get('tool_groups') or []):
        if not isinstance(raw, dict):
            continue
        values = [str(x) for x in (raw.get('tools') or [])]
        if str(raw.get('mode', 'AND')).upper() == 'OR':
            if values:
                groups.append(values)
        else:
            required.update(values)
    if not required and not groups and process_bindings and not optional_route_tooling(c):
        process = operation.get('process_code') or operation.get('c_process_code')
        if bound_tools := process_bindings.get(str(process)):
            groups.append(bound_tools)
    return required, groups


def matched_tool_groups(required, alternatives, eligible):
    """Available physical instances for each individual tool or alternative group."""
    groups = [{tool} for tool in sorted(required)] + list(alternatives)
    return [{i for key in group for i in eligible.get(key, ())} for group in groups]


def describe_tooling_conflicts(db, conflicts):
    """Attach display names to tool keys, including unavailable master data."""
    issues = [issue for issue in conflicts if issue.get('code') in ('TOOLING_UNAVAILABLE', 'FORMAL_TOOLING_FACTS_MISSING') and issue.get('toolIds')]
    keys = sorted({key for issue in issues for key in issue['toolIds']})
    if not keys:
        return
    rows = db.execute(text("""select r.c_tool_id,r.c_tool_code,r.c_tool_name,r.b_enabled,
            null::text as c_tool_instance_id,null::text as c_instance_code
        from t_mst_tooling_resource r where r.c_tool_id=any(:keys) or r.c_tool_code=any(:keys)
        union all
        select r.c_tool_id,r.c_tool_code,r.c_tool_name,r.b_enabled,i.c_tool_instance_id,i.c_instance_code
        from t_mst_tooling_instance i join t_mst_tooling_resource r using (c_tool_id)
        where i.c_tool_instance_id=any(:keys) or i.c_instance_code=any(:keys)"""), {'keys': keys}).mappings()
    by_key = {}
    for row in rows:
        instance = row['c_instance_code']
        detail = {'enabled': row.get('b_enabled'), 'toolId': row['c_tool_id'], 'name': row['c_tool_name'], 'code': row['c_tool_code'],
                  'instanceId': row['c_tool_instance_id'], 'instanceCode': instance}
        aliases = (row['c_tool_instance_id'], instance) if instance else (row['c_tool_id'], row['c_tool_code'])
        for alias in aliases:
            by_key[alias] = detail
    for issue in issues:
        details = [{'key': key, **by_key.get(key, {})} for key in issue['toolIds']]
        labels = {}
        for detail in details:
            name, code = detail.get('name'), detail.get('code')
            label = f'{name}（{code}）' if name and code and name != code else name or code or detail['key']
            if detail.get('instanceCode'):
                label += f" / 实例 {detail['instanceCode']}"
            if detail.get('enabled') is False:
                label += '（已停用，请在工艺中更换工装）'
            detail['label'] = label
            labels[detail['key']] = label
        issue['toolDetails'] = details
        if issue.get('toolGroups'):
            groups = [list(dict.fromkeys(labels[key] for key in group)) for group in issue['toolGroups']]
            description = '、'.join(f"（{' 或 '.join(group)}）" if len(group) > 1 else group[0] for group in groups)
        else:
            separator = ' 或 ' if issue.get('anyTool') else '、'
            description = separator.join(dict.fromkeys(labels.values()))
        issue['message'] += f'：{description}'


# Older masters store the process list directly. Use the same fallback as the
# tooling drawer so an old binding cannot silently turn into a tool-free step.
TOOL_BINDINGS_SQL = """select b.c_process_code,b.c_tool_id
    from t_mst_tooling_process_binding b join t_mst_tooling_resource r using (c_tool_id)
    where b.c_status='active' and r.b_enabled
    union all
    select process.code,r.c_tool_id from t_mst_tooling_resource r
    cross join lateral jsonb_array_elements_text(case when jsonb_typeof(r.j_processes)='array'
        then r.j_processes else '[]'::jsonb end) process(code)
    where r.b_enabled and process.code not in ('','未绑定标准工序')
      and not exists(select 1 from t_mst_tooling_process_binding b where b.c_tool_id=r.c_tool_id and b.c_status='active')"""


def load_tool_process_bindings(db):
    rows = db.execute(text(TOOL_BINDINGS_SQL)).mappings()
    bindings = {}
    for row in rows:
        bindings.setdefault(str(row['c_process_code']), set()).add(str(row['c_tool_id']))
    return bindings


def resource_dimension_matches(resource, operation):
    """Return whether an order's L/W/H fits the resource's configured range."""
    capability = as_constraints(resource.get('j_capability_data'))
    dimension_range = capability.get('dimensionRange', capability.get('sizeRange'))
    if not isinstance(dimension_range, dict) or not dimension_range:
        return True
    dimensions = parse_product_dimensions(
        operation.get('specification')
        or operation.get('product_specification')
        or as_constraints(operation.get('constraints') or operation.get('_constraints')).get('specification'),
        allow_labels=True,
    )
    if dimensions is None:
        return True
    for axis, actual in zip(DIMENSION_AXES, dimensions):
        if actual == 0:
            continue
        try:
            raw_min = dimension_range.get(f'{axis}Min', dimension_range.get(f'{axis}_min'))
            raw_max = dimension_range.get(f'{axis}Max', dimension_range.get(f'{axis}_max'))
            minimum = 0 if raw_min in (None, '') else float(raw_min)
            maximum = 0 if raw_max in (None, '') else float(raw_max)
        except (OverflowError, TypeError, ValueError):
            return False
        if any(not isfinite(bound) or bound < 0 for bound in (minimum, maximum)):
            return False
        if (minimum and actual < minimum) or (maximum and actual > maximum):
            return False
    return True


AVAILABLE_TOOL_MASTER_SQL = """r.b_enabled=true and (r.j_extra_data->>'participatesInAps') is distinct from 'false'
    and r.c_tool_status in ('available','ready','可用','正常','就绪','紧张')"""
AVAILABLE_TOOL_SQL = f"{AVAILABLE_TOOL_MASTER_SQL} and i.c_tool_status in ('available','ready','可用','正常','就绪')"


def load_tool_instances(db, tooling_rows=None, started=None):
    """读取现场工装实例；不再根据主档数量伪造 ``tool#0`` 实例。"""
    rows = db.execute(text(f"""select i.c_tool_instance_id,i.c_tool_id,i.c_instance_code,r.c_tool_code
        from t_mst_tooling_instance i join t_mst_tooling_resource r on r.c_tool_id=i.c_tool_id
        where {AVAILABLE_TOOL_SQL}
          and (i.d_calibration_due_time is null or i.d_calibration_due_time > coalesce(:started, now()))"""),
        {'started': started}).mappings().all()
    result = {}
    for row in rows:
        keys = {str(row[key]) for key in ('c_tool_instance_id','c_instance_code','c_tool_id','c_tool_code') if row.get(key)}
        for key in keys:
            result.setdefault(key, []).append(str(row['c_tool_instance_id']))
    return result


def load_tool_eligibility_rows(db, ids):
    if not ids:
        return []
    return db.execute(text("""select i.c_tool_instance_id,i.c_instance_code,i.j_product_ids,i.j_process_codes,i.c_specification,
        i.c_workshop_code,i.c_resource_code,r.c_workshop_code as master_workshop,r.j_extra_data,r.j_processes,
        coalesce((select jsonb_agg(b.c_process_code) from t_mst_tooling_process_binding b
          where b.c_tool_id=r.c_tool_id and b.c_status='active'),'[]'::jsonb) as bound_processes
        from t_mst_tooling_instance i join t_mst_tooling_resource r on r.c_tool_id=i.c_tool_id
        where i.c_tool_instance_id=any(:ids) and r.b_enabled=true
          and (r.j_extra_data->>'participatesInAps') is distinct from 'false'"""), {'ids': ids}).mappings().all()


def eligible_tool_instances(db, tool_instances, operation, *, eligibility_rows=None):
    """按实例级产品、工序和规格能力过滤工装候选。"""
    if not tool_instances:
        return {}
    rows = eligibility_rows
    if rows is None:
        rows = load_tool_eligibility_rows(db, sorted({i for values in tool_instances.values() for i in values}))
    constraints = as_constraints(operation.get('constraints') or operation.get('_constraints'))
    product = operation.get('product_id') or operation.get('c_product_id')
    process = operation.get('process_code') or operation.get('c_process_code')
    spec = constraints.get('toolSpecification') or constraints.get('specification')
    workshop = operation.get('workshop_code') or operation.get('c_workshop_code') or constraints.get('workshopCode')
    resource = operation.get('resource_code') or operation.get('c_resource_code') or constraints.get('resourceCode')
    allowed = set()
    for row in rows:
        products = row.get('j_product_ids') or []
        processes = row.get('j_process_codes') or []
        if isinstance(products, str):
            try: products = json.loads(products)
            except (TypeError, ValueError): products = [products]
        if isinstance(processes, str):
            try: processes = json.loads(processes)
            except (TypeError, ValueError): processes = [processes]
        if products and str(product) not in {str(x) for x in products}:
            continue
        if processes and str(process) not in {str(x) for x in processes}:
            continue
        if workshop:
            # NULL is unconfigured; cross-workshop use requires an explicit shared
            # master scope. The instance keeps ONE ID for global NoOverlap.
            extra = as_constraints(row.get('j_extra_data'))
            master = row.get('master_workshop')
            if master == '全厂共享':
                if workshop not in (extra.get('allowedWorkshops') or []) or row.get('c_workshop_code') != master:
                    continue
            elif master != workshop or row.get('c_workshop_code') != workshop:
                continue
            bound = row.get('bound_processes') or row.get('j_processes') or []
            if not bound or str(process) not in {str(x) for x in bound}:
                continue
            if not processes:
                continue
        if row.get('c_resource_code') and resource is not None and str(row['c_resource_code']) not in {str(resource),str(operation.get('resource_id') or '')}:
            continue
        if spec and row.get('c_specification') and str(spec) != str(row['c_specification']):
            continue
        allowed.add(str(row['c_tool_instance_id']))
    return {key: [instance for instance in values if instance in allowed] for key, values in tool_instances.items()}


def possible_bound_tool_instances(db, tool_instances, process_bindings, operation, resource=None):
    """Protect possible occupancy of an older formal task lacking instance facts."""
    if optional_route_tooling(operation.get('constraints') or operation.get('_constraints')):
        return set()
    required, alternatives = tooling_requirements(operation, process_bindings)
    candidates = {tool: tool_instances[tool] for tool in required.union(*alternatives)
                  if tool in tool_instances}
    if candidates and resource and resource.get('c_workshop_code'):
        candidates = eligible_tool_instances(db, candidates, {
            **operation, 'workshop_code': resource['c_workshop_code'], 'resource_code': resource.get('c_resource_code'),
            'resource_id': resource.get('c_resource_id'),
        })
    return {instance for instances in candidates.values() for instance in instances}


class ToolingDisplay:
    """Resolve references after equipment selection, without reserving a resource."""

    def __init__(self, db):
        self.db = db
        self.models = {}
        self.instances = {}
        self.bindings = {}
        self.rows = []
        if db is None:
            return
        self.bindings = load_tool_process_bindings(db)
        for row in db.execute(text("""select c_tool_id,c_tool_code,c_workshop_code,j_extra_data
                from t_mst_tooling_resource where b_enabled""")).mappings():
            for key in (row['c_tool_id'], row['c_tool_code']):
                self.models[key] = row
        self.instances = load_tool_instances(db)
        ids = {i for values in self.instances.values() for i in values}
        self.rows = load_tool_eligibility_rows(db, sorted(ids))

    def for_operation(self, operation, resource):
        required, groups = tooling_requirements(operation, self.bindings)
        workshop = resource.get('c_workshop_code')
        scoped = {**operation, 'workshop_code': workshop, 'resource_id': resource.get('c_resource_id'),
                  'resource_code': resource.get('c_resource_code')}
        labels = []
        for group in [{key} for key in sorted(required)] + list(groups):
            candidates = {key: self.instances.get(key, []) for key in group}
            matches = eligible_tool_instances(self.db, candidates, scoped, eligibility_rows=self.rows)
            ids = {i for values in matches.values() for i in values}
            if len(ids) == 1:
                labels.extend(row['c_instance_code'] for row in self.rows if row['c_tool_instance_id'] in ids)
            else:
                models = {row['c_tool_code'] for key in group if (row := self.models.get(key))
                          and (row['c_workshop_code'] == workshop or (row['c_workshop_code'] == '全厂共享'
                               and workshop in (as_constraints(row['j_extra_data']).get('allowedWorkshops') or [])))}
                if len(models) == 1:
                    labels.extend(models)
        return list(dict.fromkeys(labels))


def resource_capability_matches(resource, operation, product_id=None):
    """Common resource/product/process/material capability filtering."""
    capability = as_constraints(resource.get('j_capability_data'))
    process_code = operation.get('process_code', operation.get('c_process_code'))
    process_name = operation.get('process_name', operation.get('c_process_name'))
    constraints = as_constraints(operation.get('constraints') or operation.get('_constraints'))
    def match(keys, value):
        allowed = next((capability.get(k) for k in keys if capability.get(k) is not None), None)
        if not allowed or value is None:
            return True
        return str(value) in {str(x) for x in (allowed if isinstance(allowed, list) else [allowed])}
    process_allowed = next((capability.get(k) for k in ('processCodes', 'processes', 'processCode', 'process_code', 'process') if capability.get(k) is not None), None)
    process_values = {str(x) for x in (process_allowed if isinstance(process_allowed, list) else [process_allowed])} if process_allowed else set()
    code_based = any(k in capability for k in ('processCodes','processCode','process_code'))
    route_aliases = as_constraints(capability.get('routeProcessAliases'))
    if code_based and route_aliases:
        for code in tuple(process_values):
            aliases = route_aliases.get(code)
            if isinstance(aliases, list):
                process_values.update(str(alias) for alias in aliases if alias)
    process_matches = not process_values or any(value is not None and str(value) in process_values for value in ((process_code,) if code_based else (process_code, process_name)))
    return (
        bool(process_values)
        and process_matches
        and match(('productIds', 'products', 'productId'), product_id or operation.get('product_id'))
        and match(('materials', 'materialCodes', 'materialCode'), constraints.get('materialCode'))
        and resource_dimension_matches(resource, operation)
    )


def _clock_minute(value):
    hour, minute = map(int, value.split(':')[:2])
    return hour * 60 + minute


def calendar_block_intervals(calendar, base_minute, day_end_minute, overtime_windows=()):
    """Return non-working intervals for one local calendar day.

    A day with no working periods after applying its template and overrides
    has no capacity. Explicit closures also take precedence over overtime.
    """
    start=max(0, int(base_minute)); end=max(start, int(day_end_minute))
    if not calendar or not calendar.get('b_working_day'):
        return [(start, end)] if end > start else []
    working=[]
    for period in calendar.get('j_work_periods') or []:
        ws = base_minute + _clock_minute(period.get('start', '00:00'))
        we = base_minute + _clock_minute(period.get('end', '23:59'))
        if we <= ws: we += 1440
        working.append((ws, we))
    working.extend((base_minute + ws, base_minute + we) for ws, we in overtime_windows)
    blocked = []
    cursor = start
    for ws, we in merge_intervals((max(start, ws), min(end, we)) for ws, we in working):
        if ws > cursor:
            blocked.append((cursor, ws))
        cursor = we
    if cursor < end:
        blocked.append((cursor, end))
    return blocked


def merge_intervals(blocks):
    """Merge overlapping fixed intervals before binding them to NoOverlap."""
    merged=[]
    for begin,end in sorted((a,b) for a,b in blocks if b>a):
        if merged and begin<=merged[-1][1]:
            merged[-1]=(merged[-1][0],max(merged[-1][1],end))
        else:
            merged.append((begin,end))
    return merged


def mes_fault_intervals(db, resource_id, started, horizon):
    """Return equipment fault intervals from MES facts for a resource."""
    events=db.execute(text("""select d_event_time,c_equipment_status
        from t_mes_actual_execution
        where c_equipment_status in ('fault','recovered','故障','恢复')
          and (
            j_event_data->>'resourceId'=:resource
            or j_event_data->>'resourceCode'=:resource
            or j_event_data->>'resourceId'=(select c_resource_code from t_res_base_resource where c_resource_id=:resource)
            or j_event_data->>'resourceCode'=(select c_resource_code from t_res_base_resource where c_resource_id=:resource)
          )
        order by d_event_time"""), {'resource':resource_id}).mappings().all()
    blocks=[]; fault_start=None
    for event in events:
        status=str(event['c_equipment_status']).lower()
        if status in ('fault','故障') and fault_start is None:
            fault_start=event['d_event_time']
        elif status in ('recovered','恢复') and fault_start is not None:
            bs=max(0,int((fault_start-started).total_seconds()/60)); be=min(horizon,int((event['d_event_time']-started).total_seconds()/60))
            if be>bs: blocks.append((bs,be))
            fault_start=None
    if fault_start is not None:
        bs=max(0,int((fault_start-started).total_seconds()/60))
        if horizon>bs: blocks.append((bs,horizon))
    return blocks


def resource_unavailable_intervals(db, resource_id, started, horizon):
    """Shared maintenance + MES fault hard blocks for a resource."""
    rows=db.execute(text("""select d_start_time,d_end_time
        from t_res_shutdown_plan
        where c_workshop_code=(select c_workshop_code from t_res_base_resource where c_resource_id=:resource)
          and c_status in ('planned','approved','active','待生效','已生效','生效中','pending')
          and d_end_time>:start and d_start_time<:until"""), {'resource':resource_id,'start':started,'until':started+timedelta(minutes=horizon)}).mappings().all()
    blocks=[]
    for row in rows:
        bs=max(0,int((row['d_start_time']-started).total_seconds()/60)); be=min(horizon,int((row['d_end_time']-started).total_seconds()/60))
        if be>bs: blocks.append((bs,be))
    blocks.extend(mes_fault_intervals(db, resource_id, started, horizon))
    return sorted(blocks)

def tooling_unavailable_intervals(db, tool_instance_id, started, horizon):
    """Read master/instance closures and calibration expiry as real occupancy."""
    if db is None or not tool_instance_id or started is None:
        return []
    row = db.execute(text("""select r.j_extra_data,i.d_calibration_due_time,
          coalesce((select jsonb_agg(jsonb_build_object('start',u.d_start_time,'end',u.d_end_time))
            from t_mst_tooling_unavailability u
            where u.c_tool_id=i.c_tool_id and u.c_status='active'
              and (u.c_tool_instance_id is null or u.c_tool_instance_id=i.c_tool_instance_id)
              and u.d_end_time>:started and u.d_start_time<:until),'[]'::jsonb) as periods
        from t_mst_tooling_instance i
        join t_mst_tooling_resource r on r.c_tool_id=i.c_tool_id
        where i.c_tool_instance_id=:instance"""), {'instance': str(tool_instance_id), 'started': started,
                                                   'until': started + timedelta(minutes=horizon)}).mappings().first()
    if not row:
        return []
    periods = list(row.get('periods') or [])
    extra = as_constraints(row.get('j_extra_data'))
    legacy = extra.get('unavailablePeriods') if isinstance(extra, dict) else None
    if isinstance(legacy, list):
        periods.extend(period for period in legacy if isinstance(period, dict) and not period.get('id')
                       and period.get('instanceId') in (None, '', tool_instance_id))
    blocks = []
    tz = started.tzinfo or ZoneInfo('Asia/Shanghai')
    started = started.replace(tzinfo=tz)
    until = started + timedelta(minutes=horizon)
    calibration_due = row.get('d_calibration_due_time')
    if calibration_due:
        periods.append({'start': calibration_due, 'end': until})
    for period in periods:
        if not isinstance(period, dict):
            continue
        try:
            raw_start, raw_end = period.get('start'), period.get('end')
            begin = datetime.fromisoformat(str(raw_start).replace('Z', '+00:00'))
            finish = datetime.fromisoformat(str(raw_end).replace('Z', '+00:00'))
            if begin.tzinfo is None:
                begin = begin.replace(tzinfo=tz)
            if finish.tzinfo is None:
                finish = finish.replace(tzinfo=tz)
            begin, finish = begin.astimezone(tz), finish.astimezone(tz)
            if finish <= begin or finish <= started or begin >= until:
                continue
            bs = max(0, floor((begin - started).total_seconds() / 60))
            be = min(horizon, ceil((finish - started).total_seconds() / 60))
            if be > bs:
                blocks.append((bs, be))
        except (TypeError, ValueError, OverflowError):
            continue
    return merge_intervals(blocks)

def transition_minutes(previous, current, force=False, *, opening=False):
    """Return sequence-dependent setup when product, process or tooling changes.

    Process code/name is used instead of the order-process row id because that
    id is unique per order.  This keeps the zero-gap fast path for two tasks
    with the same product, process and tooling while still reserving parameter
    adjustment time when the process changes on the same machine.
    """
    previous_process = (previous.get('process_code') or previous.get('c_process_code')
                        or previous.get('process_name') or previous.get('c_process_name'))
    current_process = (current.get('process_code') or current.get('c_process_code')
                       or current.get('process_name') or current.get('c_process_name'))
    same_product = previous.get('product_id', previous.get('c_product_id')) == current.get('product_id', current.get('c_product_id'))
    same_process = previous_process == current_process
    if not force and same_product and same_process:
        return 0
    pc = as_constraints(previous.get('constraints') or previous.get('_constraints'))
    cc = as_constraints(current.get('constraints') or current.get('_constraints'))
    fields = ('trialMinutes', 'cleaningMinutes', 'lineClearMinutes') if opening else TRANSITION_FIELDS
    return max(0, int(sum(float(cc.get(k) or pc.get(k) or 0) for k in fields)))

def matrix_transition_minutes(db, previous, current, resource_code=None, lookup=None, *, opening=False):
    """Resolve the field-confirmed tooling matrix before JSON fallback."""
    before, after = [], []
    if lookup is not None:
        return lookup.matrix_minutes(before, after, previous.get('product_id', previous.get('c_product_id')),
                                     current.get('product_id', current.get('c_product_id')), resource_code, opening=opening)
    if db is None:
        return None, None
    pairs=[(a,b) for a in (before or [None]) for b in (after or [None])]
    # 现场尚未提供主/辅工装角色和并行切换矩阵，因此规则版本明确采用
    # max_parallel：每个匹配组合取最严格的单项时间，避免重复累加同一
    # 次并行换型。切换矩阵导入时必须保持同一业务口径。
    best=None
    fields = ('n_trial_minutes','n_cleaning_minutes','n_line_clear_minutes')
    if not opening:
        fields = ('n_changeover_minutes','n_change_mold_minutes',*fields)
    for from_tool,to_tool in pairs:
        params={'from_tool': from_tool, 'to_tool': to_tool,
                'from_product': previous.get('product_id', previous.get('c_product_id')),
                'to_product': current.get('product_id', current.get('c_product_id')), 'resource': resource_code}
        row=db.execute(text("""select c_matrix_id,n_changeover_minutes,n_change_mold_minutes,n_trial_minutes,n_cleaning_minutes,n_line_clear_minutes
        from t_mst_tooling_changeover_matrix
        where (c_from_tool_instance=:from_tool or c_from_tool_instance is null)
          and (c_to_tool_instance=:to_tool or c_to_tool_instance is null)
          and (c_from_product=:from_product or c_from_product is null)
          and (c_to_product=:to_product or c_to_product is null)
          and (c_resource_code=:resource or c_resource_code is null)
        order by
          (c_from_tool_instance is not null)::int +
          (c_to_tool_instance is not null)::int +
          (c_from_product is not null)::int +
          (c_to_product is not null)::int +
          (c_resource_code is not null)::int desc,
          d_source_update_time desc nulls last,
          c_matrix_id desc
        limit 1"""), params).mappings().first()
        if row:
            minutes = sum(float(row.get(k) or 0) for k in fields)
            if best is None or minutes > best[0]:
                best = (minutes, row)
    if not best:
        return None, None
    return max(0,int(best[0])), best[1]['c_matrix_id']


def debug_time_minutes(db, previous, current, resource_code=None, lookup=None):
    """Resolve the maintained product/process/device debug time.

    A debug time belongs to the *target* operation: when a machine changes to
    another product or process, it must be occupied while that product's
    parameters are prepared.  Consecutive tasks with the same product and
    process do not repeat the preparation.
    """
    if db is None or not previous or not current:
        return None, None
    previous_product = previous.get('product_id', previous.get('c_product_id'))
    current_product = current.get('product_id', current.get('c_product_id'))
    previous_process = (previous.get('process_code') or previous.get('c_process_code')
                        or previous.get('process_name') or previous.get('c_process_name'))
    current_process = (current.get('process_code') or current.get('c_process_code')
                       or current.get('process_name') or current.get('c_process_name'))
    if previous_product == current_product and previous_process == current_process:
        return 0, None
    if not current_product or not current_process:
        return None, None
    if lookup is not None:
        row = lookup.debug_row(current_product, current_process, resource_code)
    else:
        try:
            row = db.execute(text("""select c_debug_time_id,n_debug_minutes
                from t_mst_device_debug_time
                where c_product_id=:product and c_process_code=:process
                  and c_status='enabled'
                  and (c_resource_code=:resource or c_resource_code is null)
                  and (d_effective_time is null or d_effective_time <= now())
                order by (c_resource_code is not null) desc,d_effective_time desc nulls last,d_update_time desc
                limit 1"""), {'product': current_product, 'process': current_process, 'resource': resource_code}).mappings().first()
        except Exception:
            # Older development databases may not have applied migration 020 yet;
            # the API/migration check reports that state, while legacy scheduling
            # keeps its existing matrix/setup behavior instead of crashing.
            return None, None
    if not row or row.get('n_debug_minutes') is None:
        return None, None
    return max(0, int(float(row['n_debug_minutes']))), row.get('c_debug_time_id')


def default_tool_changeover_minutes(db, tool_keys, cache):
    missing = sorted(tool_keys - cache.keys())
    if missing:
        rows = db.execute(text("""select i.c_tool_instance_id,i.c_instance_code,r.c_tool_id,r.c_tool_code,r.n_changeover_minutes
            from t_mst_tooling_resource r
            left join t_mst_tooling_instance i on i.c_tool_id=r.c_tool_id
            where i.c_tool_instance_id=any(:keys) or i.c_instance_code=any(:keys)
               or r.c_tool_id=any(:keys) or r.c_tool_code=any(:keys)"""), {'keys': missing}).mappings()
        lookup = dict.fromkeys(missing, 0)
        for row in rows:
            minutes = float(row['n_changeover_minutes'] or 0)
            if not isfinite(minutes) or minutes <= 0:
                continue
            for field in ('c_tool_instance_id','c_instance_code','c_tool_id','c_tool_code'):
                key = row[field]
                if key in lookup:
                    lookup[key] = max(lookup[key], ceil(minutes))
        cache.update(lookup)
    return max((cache[key] for key in tool_keys), default=0)


def resolve_transition_minutes(db, previous, current, resource_code=None, force=False, *,
                               tool_changeovers=None, lookup=None, opening=False):
    """统一解析设备级切换矩阵，并在矩阵缺失时使用工艺默认规则。

    所有排程入口都必须通过该函数，确保矩阵优先级、组合工装语义和
    默认转换规则保持一致；调用方只负责把结果绑定到具体设备选择变量。
    """
    cc = as_constraints(current.get('constraints') or current.get('_constraints'))
    pc = as_constraints(previous.get('constraints') or previous.get('_constraints'))
    prep = 0 if opening else max(0, ceil(float(cc.get('processPrepMinutes', cc.get('setupMinutes')) or 0)))
    current = {**current, 'constraints': {**cc, 'setupMinutes': 0}}
    if previous:
        previous = {**previous, 'constraints': {**pc, 'setupMinutes': 0}}
    gap, source = _changeover_minutes(db, previous, current, resource_code, force, tool_changeovers, lookup, opening)
    return prep + gap, source


def _changeover_minutes(db, previous, current, resource_code, force, tool_changeovers, lookup, opening):
    # A generic matrix/default must not charge unchanged product, process and
    # selected tooling again merely because this is another production order.
    same_product = previous.get('product_id', previous.get('c_product_id')) == current.get('product_id', current.get('c_product_id'))
    def process_key(row):
        return row.get('process_code') or row.get('c_process_code') or row.get('process_name') or row.get('c_process_name')
    if previous and not force and same_product and process_key(previous) == process_key(current):
        return 0, None
    args = (db, previous, current, resource_code) if lookup is None else (db, previous, current, resource_code, lookup)
    debug, debug_id = debug_time_minutes(*args)
    matrix, matrix_id = matrix_transition_minutes(*args, opening=True) if opening else matrix_transition_minutes(*args)
    if matrix is not None:
        preparation, source = (debug, debug_id) if debug is not None and debug >= matrix else (matrix, matrix_id)
    else:
        preparation = debug if debug is not None else transition_minutes(previous, current, force=force, opening=opening)
        source = debug_id
    if opening:
        return preparation, source
    device_times = (current.get('resource_changeover_minutes') or current.get('resource_setup_minutes')
                    or current.get('resourceSetupMinutes') or {})
    equipment_minutes = max(0, ceil(float(device_times.get(str(resource_code)) or 0)))
    return (preparation, source) if preparation >= equipment_minutes else (equipment_minutes, None)

def validate_operation_duration(duration):
    if duration is None or float(duration) <= 0:
        raise ValueError('工艺路线缺少有效标准工时')
    return max(1, int(float(duration)))


class ConstraintService:
    """统一的有限产能约束读取服务。

    主排程、滚动排程和承诺评估均通过统一模型服务构造 CP-SAT 变量；本服务
    负责候选设备、日历、停机/MES 故障和转换规则等确定性输入。
    """

    def __init__(self, db, started, horizon):
        self.db = db
        self.started = started
        self.horizon = int(horizon)
        self._calendar_cache = {}
        self._workshop_calendar_rows = {}
        self._shift_templates = None
        self._tool_changeovers = {}
        self.transition_lookup = None
        self._load_transition_lookup = False

    def resources(self, require_workshop=True):
        where = "and c_workshop_code is not null" if require_workshop else ""
        return self.db.execute(text(f"""select c_resource_id,c_resource_code,c_workshop_code,
            c_timezone,j_capability_data,c_resource_status,b_enabled
            from t_res_base_resource
            where b_enabled=true and c_resource_status='available' {where}
            order by c_resource_code""")).mappings().all()

    def candidate_resources(self, operation, product_id=None, resources=None):
        """统一设备候选过滤；调用方可在结果上叠加场景专属限制。"""
        constraints = as_constraints(operation.get('constraints') or operation.get('_constraints'))
        product = product_id or operation.get('product_id') or operation.get('c_product_id')
        explicit = {str(x) for x in (
            constraints.get('resourceIds') or constraints.get('resource_ids') or
            constraints.get('resourceCodes') or constraints.get('resourceCandidates') or
            operation.get('resource_candidates') or operation.get('resourceCandidates') or [])}
        excluded = set(constraints.get('excludedResources') or ())
        takt_resources = set(constraints.get('taktResources') or ())
        if constraints.get('resourceListRequired') and not explicit:
            return []
        outsource_required = bool(constraints.get('outsourceRequired'))
        result = []
        for resource in resources if resources is not None else self.resources():
            if resource.get('b_enabled') is False or resource.get('c_resource_status', 'available') != 'available':
                continue
            keys = (resource.get('c_resource_id'), resource.get('c_resource_code'))
            if excluded.intersection(keys) or (takt_resources and not takt_resources.intersection(keys)):
                continue
            if explicit and str(resource.get('c_resource_id')) not in explicit and str(resource.get('c_resource_code')) not in explicit:
                continue
            capability = as_constraints(resource.get('j_capability_data'))
            if outsource_required and not any(capability.get(k) for k in ('outsource','isOutsource','outsourceCapable')):
                continue
            if resource_capability_matches(resource, operation, product):
                result.append(resource)
        return result

    def production_candidates(self, operation, product_id, resources, *, fixed=False):
        constraints = as_constraints(operation.get('constraints'))
        rule = constraints.get('outsourceRule')
        if rule and constraints.get('outsourceRequired'):
            operation = {**operation, 'constraints': {**constraints, 'outsourceRequired': False}}
        candidates = self.candidate_resources(operation, product_id, resources)
        # An older explicit outsource-only equipment rule can still select its external machine.
        if fixed or (not rule and constraints.get('outsourceRequired')):
            return candidates
        return [r for r in candidates if not any(as_constraints(r.get('j_capability_data')).get(k)
                for k in ('outsource', 'isOutsource', 'outsourceCapable'))]

    def _calendar_key(self, resource):
        return (resource.get('c_resource_id') or resource.get('c_resource_code'),
                resource.get('c_workshop_code'), resource.get('c_timezone') or 'Asia/Shanghai', self.horizon)

    def shift_openings(self, resource):
        """Offsets of the first regular shift, before any in-shift changeover."""
        key = self._calendar_key(resource)
        if key not in self._calendar_cache:
            self.calendar_blocks(resource)
        return self._calendar_cache.get(key, ((), ()))[1]

    def calendar_blocks(self, resource):
        """Resolve dated exceptions over the workshop or plant shift template."""
        cache_key = self._calendar_key(resource)
        if cache_key in self._calendar_cache:
            return list(self._calendar_cache[cache_key][0])
        try:
            local_tz = ZoneInfo(cache_key[2])
        except Exception:
            local_tz = ZoneInfo('UTC')
        local_now = self.started.astimezone(local_tz)
        day_cursor = local_now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc) if self.started.tzinfo else local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        blocks, openings = [], []
        if self._shift_templates is None:
            self._shift_templates = [dict(row) for row in self.db.execute(text(
                "select c_shift_id,c_scope,j_shifts,j_device_overtime,d_effective_date "
                "from t_res_shift_template where b_active=true"
            )).mappings().all()]
        shop = str(resource.get('c_workshop_code') or '')
        resource_keys = {
            str(value) for value in (
                resource.get('c_resource_id'), resource.get('c_resource_code')
            ) if value not in (None, '')
        }
        templates = sorted(
            (row for row in self._shift_templates if row.get('j_shifts')),
            key=lambda row: (
                str(row.get('d_effective_date') or ''),
                str(row.get('c_shift_id') or ''),
            ),
            reverse=True,
        )

        first_day = local_now.date() - timedelta(days=1)
        last_day = local_now.date() + timedelta(days=self.horizon // 1440 + 1)
        range_key = (shop, first_day, last_day)
        if range_key not in self._workshop_calendar_rows:
            self._workshop_calendar_rows[range_key] = self.db.execute(text("""
                select d_calendar_date,j_work_periods,b_working_day,j_exception_data from t_res_calendar_work_calendar
                where c_workshop_code=:shop
                and d_calendar_date between :first_day and :last_day order by d_calendar_date
            """), {'shop': shop, 'first_day': first_day, 'last_day': last_day}).mappings().all()
        previous_overtime = []
        next_overtime_day = None
        covered = 0
        overrides = {row['d_calendar_date']: row for row in self._workshop_calendar_rows[range_key]}
        known_workshop = valid_workshop(shop)
        has_default = known_workshop and any(
            t.get('c_scope') in (shop, '全厂')
            and (not t.get('d_effective_date') or t['d_effective_date'] <= last_day)
            for t in templates
        )
        if has_default:
            days = (first_day + timedelta(days=i) for i in range((last_day - first_day).days + 1))
        else:
            days = sorted(overrides)
        for day in days:
            day_offset = (day - local_now.date()).days
            base = int(((day_cursor + timedelta(days=day_offset)) - self.started).total_seconds() / 60)
            day_end = min(self.horizon, base + 1440)
            if base >= self.horizon:
                break
            if base > covered:
                blocks.append((covered, base))
            if day != next_overtime_day:
                previous_overtime = []
            overtime = []
            effective = {}
            for template in templates:
                effective_date = template.get('d_effective_date')
                if effective_date is None or effective_date <= day:
                    effective.setdefault(template.get('c_scope'), template)
            calendar = overrides.get(day) or {}
            exception = calendar.get('j_exception_data') or {}
            periods = calendar.get('j_work_periods') or []
            standard = (effective.get(shop) or effective.get('全厂')) if known_workshop else None
            placeholder = (len(periods) == 1 and periods[0].get('start') == '00:00'
                           and periods[0].get('end') == '23:59' and exception.get('type') != 'special')
            if calendar.get('b_working_day') is False or exception.get('type') in ('stop', 'holiday'):
                calendar = {'b_working_day': False}
            elif not calendar or placeholder or (standard and (exception.get('type') == 'normal'
                    or (exception.get('simulated') and exception.get('type') != 'special'))):
                calendar = {'b_working_day': bool(standard), 'j_work_periods': standard['j_shifts'] if standard else []}
            # Each overtime row has its own workshop. The template scope selects
            # standard shifts, and may differ from the row's workshop.
            for template in effective.values():
                for row in (template.get('j_device_overtime') or []):
                    if not isinstance(row, dict):
                        continue
                    if str(row.get('workshop') or row.get('workshopCode') or '') != shop:
                        continue
                    ids = row.get('resourceIds') or row.get('resources') or row.get('deviceIds') or []
                    if isinstance(ids, str):
                        ids = [ids]
                    if not resource_keys.intersection({str(value) for value in ids}):
                        continue
                    try:
                        start = _clock_minute(row.get('start') or '')
                        end = _clock_minute(row.get('end') or '')
                    except (AttributeError, ValueError):
                        continue
                    if end != start:
                        overtime.append((start, end + 1440 if end < start else end))
            if day_end > 0:
                blocks.extend(calendar_block_intervals(calendar, base, day_end, previous_overtime + overtime))
                regular = calendar.get('j_work_periods') or []
                if calendar.get('b_working_day') and regular:
                    opening = min(_clock_minute(period['start']) for period in regular)
                    if 0 <= base + opening < day_end and not any(
                            start < opening <= end for start, end in previous_overtime + overtime):
                        openings.append(base + opening)
            overnight_ends = [end for _, end in overtime if end > 1440]
            for period in calendar.get('j_work_periods') or []:
                start, end = _clock_minute(period['start']), _clock_minute(period['end'])
                if end <= start:
                    overnight_ends.append(end + 1440)
            previous_overtime = [(0, max(overnight_ends) - 1440)] if overnight_ends and calendar.get('b_working_day') else []
            next_overtime_day = day + timedelta(days=1)
            covered = max(covered, day_end)
        if covered < self.horizon:
            blocks.append((covered, self.horizon))
        # Duplicate calendar rows and cross-day clipping can produce adjacent
        # or overlapping blocked intervals.  A CP-SAT NoOverlap collection
        # cannot contain two overlapping fixed intervals, so normalize them
        # before binding the resource calendar.
        merged = merge_intervals(blocks)
        self._calendar_cache[cache_key] = (tuple(merged), tuple(openings))
        return merged

    def unavailable_blocks(self, resource_id):
        return resource_unavailable_intervals(self.db, resource_id, self.started, self.horizon)

    def tooling_unavailable_blocks(self, tool_instance_id):
        return tooling_unavailable_intervals(self.db, tool_instance_id, self.started, self.horizon)

    def prepare_transitions(self):
        self._load_transition_lookup = self.db is not None

    def transition(self, previous, current, resource_code=None, force=False, *, opening=False):
        if self._load_transition_lookup:
            from .transition_lookup import TransitionLookup
            self.transition_lookup = TransitionLookup(self.db)
            self._load_transition_lookup = False
        return resolve_transition_minutes(self.db, previous, current, resource_code, force=force,
                                          tool_changeovers=self._tool_changeovers, lookup=self.transition_lookup,
                                          opening=opening)

    @staticmethod
    def bind_no_overlap(model, interval_groups):
        """统一把设备/工装占用组绑定到 CP-SAT NoOverlap。"""
        for intervals in interval_groups.values():
            if intervals:
                model.add_no_overlap(intervals)
