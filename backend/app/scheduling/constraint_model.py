"""Shared hard-constraint primitives used by all APS planning paths.

The service deliberately contains only deterministic, database-independent
rules.  Callers supply operation dictionaries and use the same transition
semantics for primary scheduling, rolling scheduling and promise evaluation.
"""
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from sqlalchemy import text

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

def tooling_keys(operation):
    c = as_constraints(operation.get('constraints') or operation.get('_constraints'))
    # 统一模型在完成 OR 工装选择后会把实际实例放到操作顶层；
    # 兼容快照内嵌 constraints 的旧格式，确保矩阵按最终实例匹配。
    selected = (
        operation.get('selectedToolInstances')
        or operation.get('selected_tool_instances')
        or c.get('selectedToolInstances')
        or c.get('selected_tool_instances')
    )
    if selected:
        return {str(x) for x in selected}
    values = c.get('toolIds') or c.get('toolCodes') or c.get('tool_ids') or []
    return {str(x) for x in values}


def tooling_requirements(operation):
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
    return required, groups


def load_tool_instances(db, tooling_rows=None, started=None):
    """读取现场工装实例；不再根据主档数量伪造 ``tool#0`` 实例。"""
    rows = db.execute(text("""select c_tool_instance_id,c_tool_id,c_instance_code,c_tool_status,
        c_workshop_code,c_resource_code,j_product_ids,j_process_codes,c_specification,d_calibration_due_time
        from t_mst_tooling_instance
        where c_tool_id in (select c_tool_id from t_mst_tooling_resource where b_enabled=true and c_tool_status in ('available','ready','可用','正常','就绪','紧张'))
          and c_tool_status in ('available','ready','可用','就绪')
          and (d_calibration_due_time is null or d_calibration_due_time > coalesce(:started, now()))"""),
        {'started': started}).mappings().all()
    result = {}
    for row in rows:
        keys = {str(row['c_tool_instance_id']), str(row['c_instance_code']), str(row['c_tool_id'])}
        for key in keys:
            result.setdefault(key, []).append(str(row['c_tool_instance_id']))
    return result


def eligible_tool_instances(db, tool_instances, operation):
    """按实例级产品、工序和规格能力过滤工装候选。"""
    ids = sorted({instance for values in tool_instances.values() for instance in values})
    if not ids:
        return {}
    rows = db.execute(text("""select i.c_tool_instance_id,i.j_product_ids,i.j_process_codes,i.c_specification,
        i.c_workshop_code,i.c_resource_code,r.c_workshop_code as master_workshop,r.j_extra_data,r.j_processes,
        coalesce((select jsonb_agg(b.c_process_code) from t_mst_tooling_process_binding b
          where b.c_tool_id=r.c_tool_id and b.c_status='active'),'[]'::jsonb) as bound_processes
        from t_mst_tooling_instance i join t_mst_tooling_resource r on r.c_tool_id=i.c_tool_id
        where i.c_tool_instance_id=any(:ids) and r.b_enabled=true"""), {'ids': ids}).mappings().all()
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
        if products and product is not None and str(product) not in {str(x) for x in products}:
            continue
        if processes and process is not None and str(process) not in {str(x) for x in processes}:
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
    process_matches = not process_values or any(value is not None and str(value) in process_values for value in ((process_code,) if code_based else (process_code, process_name)))
    return (
        bool(process_values)
        and process_matches
        and match(('productIds', 'products', 'productId'), product_id or operation.get('product_id'))
        and match(('materials', 'materialCodes', 'materialCode'), constraints.get('materialCode'))
    )


def calendar_block_intervals(calendar, base_minute, day_end_minute):
    """Return non-working intervals for one local calendar day.

    Missing calendars are deliberately a full-day block.  All three planning
    paths use this policy so an absent calendar cannot silently create capacity.
    """
    start=max(0, int(base_minute)); end=max(start, int(day_end_minute))
    if not calendar or not calendar.get('b_working_day'):
        return [(start, end)] if end > start else []
    periods=calendar.get('j_work_periods') or []
    if not periods:
        return [(start, end)] if end > start else []
    working=[]
    for period in periods:
        sh, sm = map(int, str(period.get('start','00:00')).split(':')[:2])
        eh, em = map(int, str(period.get('end','23:59')).split(':')[:2])
        ws=base_minute + sh*60 + sm; we=base_minute + eh*60 + em
        if we <= ws: we += 1440
        working.append((ws, we))
    # Staff breaks and split shifts do not power down production equipment.
    # Machine downtime is modelled separately by shutdown/maintenance/MES
    # fault intervals, never by a crew's lunch or breakMinutes field.
    working=[(min(ws for ws, _ in working), max(we for _, we in working))]
    blocked=[]; cursor=start
    for ws,we in sorted(working):
        ws=max(start,ws); we=min(end,we)
        if ws>cursor: blocked.append((cursor,ws))
        cursor=max(cursor,we)
    if cursor<end: blocked.append((cursor,end))
    return [(max(start,a), min(end,b)) for a,b in blocked if b>a]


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
          and c_status in ('planned','approved','active')
          and d_end_time>:start and d_start_time<:until"""), {'resource':resource_id,'start':started,'until':started+timedelta(minutes=horizon)}).mappings().all()
    blocks=[]
    for row in rows:
        bs=max(0,int((row['d_start_time']-started).total_seconds()/60)); be=min(horizon,int((row['d_end_time']-started).total_seconds()/60))
        if be>bs: blocks.append((bs,be))
    blocks.extend(mes_fault_intervals(db, resource_id, started, horizon))
    return sorted(blocks)

def tooling_unavailable_intervals(db, tool_instance_id, started, horizon):
    """读取 APS 工装临时不可用时段并转换为求解器相对分钟。

    工装页面保存的时段属于工装主档，实际占用由真实工装实例承担；
    因此同一主档下的每个实例都必须在 CP-SAT 中避开这些区间。
    无法解析的时段直接忽略并由数据校验/接口层报告，不得伪造可用时间。
    """
    if db is None or not tool_instance_id or started is None:
        return []
    row = db.execute(text("""select r.j_extra_data
        from t_mst_tooling_instance i
        join t_mst_tooling_resource r on r.c_tool_id=i.c_tool_id
        where i.c_tool_instance_id=:instance limit 1"""), {'instance': str(tool_instance_id)}).mappings().first()
    if not row:
        return []
    extra = row.get('j_extra_data') or {}
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except (TypeError, ValueError):
            extra = {}
    periods = extra.get('unavailablePeriods') if isinstance(extra, dict) else []
    if not isinstance(periods, list):
        return []
    blocks = []
    tz = started.tzinfo or ZoneInfo('Asia/Shanghai')
    until = started + timedelta(minutes=horizon)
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
            bs = max(0, int((begin - started).total_seconds() / 60))
            be = min(horizon, int((finish - started).total_seconds() / 60))
            if be > bs:
                blocks.append((bs, be))
        except (TypeError, ValueError, OverflowError):
            continue
    return sorted(blocks)

def transition_minutes(previous, current, force=False):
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
    if not force and same_product and same_process and tooling_keys(previous) == tooling_keys(current):
        return 0
    pc = as_constraints(previous.get('constraints') or previous.get('_constraints'))
    cc = as_constraints(current.get('constraints') or current.get('_constraints'))
    return max(0, int(sum(float(cc.get(k) or pc.get(k) or 0) for k in TRANSITION_FIELDS)))

def matrix_transition_minutes(db, previous, current, resource_code=None):
    """Resolve the field-confirmed tooling matrix before JSON fallback."""
    before = sorted(tooling_keys(previous)); after = sorted(tooling_keys(current))
    pairs=[(a,b) for a in (before or [None]) for b in (after or [None])]
    # 现场尚未提供主/辅工装角色和并行切换矩阵，因此规则版本明确采用
    # max_parallel：每个匹配组合取最严格的单项时间，避免重复累加同一
    # 次并行换型。切换矩阵导入时必须保持同一业务口径。
    best=None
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
        if row and (best is None or float(row.get('n_changeover_minutes') or 0)+float(row.get('n_change_mold_minutes') or 0)+float(row.get('n_trial_minutes') or 0)+float(row.get('n_cleaning_minutes') or 0)+float(row.get('n_line_clear_minutes') or 0) > best[0]):
            best=(sum(float(row.get(k) or 0) for k in ('n_changeover_minutes','n_change_mold_minutes','n_trial_minutes','n_cleaning_minutes','n_line_clear_minutes')),row)
    if not best:
        return None, None
    return max(0,int(best[0])), best[1]['c_matrix_id']


def debug_time_minutes(db, previous, current, resource_code=None):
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
        return (0, None) if tooling_keys(previous) == tooling_keys(current) else (None, None)
    if not current_product or not current_process:
        return None, None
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


def resolve_transition_minutes(db, previous, current, resource_code=None, force=False):
    """统一解析设备级切换矩阵，并在矩阵缺失时使用工艺默认规则。

    所有排程入口都必须通过该函数，确保矩阵优先级、组合工装语义和
    默认转换规则保持一致；调用方只负责把结果绑定到具体设备选择变量。
    """
    # A generic matrix/default must not charge unchanged product, process and
    # selected tooling again merely because this is another production order.
    same_product = previous.get('product_id', previous.get('c_product_id')) == current.get('product_id', current.get('c_product_id'))
    def process_key(row):
        return row.get('process_code') or row.get('c_process_code') or row.get('process_name') or row.get('c_process_name')
    if not force and same_product and process_key(previous) == process_key(current) and tooling_keys(previous) == tooling_keys(current):
        return 0, None
    debug, debug_id = debug_time_minutes(db, previous, current, resource_code)
    if debug is not None:
        return debug, debug_id
    matrix, matrix_id = matrix_transition_minutes(db, previous, current, resource_code)
    if matrix is not None:
        return matrix, matrix_id
    return transition_minutes(previous, current, force=force), None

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
        self._shift_templates = None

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
        outsource_required = bool(constraints.get('outsourceRequired'))
        result = []
        for resource in resources if resources is not None else self.resources():
            if resource.get('b_enabled') is False or resource.get('c_resource_status', 'available') != 'available':
                continue
            if explicit and str(resource.get('c_resource_id')) not in explicit and str(resource.get('c_resource_code')) not in explicit:
                continue
            capability = as_constraints(resource.get('j_capability_data'))
            if outsource_required and not any(capability.get(k) for k in ('outsource','isOutsource','outsourceCapable')):
                continue
            if resource_capability_matches(resource, operation, product):
                result.append(resource)
        return result

    def calendar_blocks(self, resource):
        """返回整个排程视窗的日历禁用区间，缺失日历按全天不可用。"""
        tz_name = resource.get('c_timezone') or 'Asia/Shanghai'
        cache_key = (resource.get('c_workshop_code'), tz_name)
        if cache_key in self._calendar_cache:
            return list(self._calendar_cache[cache_key])
        try:
            local_tz = ZoneInfo(tz_name)
        except Exception:
            local_tz = ZoneInfo('UTC')
        local_now = self.started.astimezone(local_tz)
        day_cursor = local_now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc) if self.started.tzinfo else local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        blocks = []
        for day_offset in range((self.horizon // 1440) + 2):
            day = local_now.date() + timedelta(days=day_offset)
            base = int(((day_cursor + timedelta(days=day_offset)) - self.started).total_seconds() / 60)
            day_end = min(self.horizon, base + 1440)
            if day_end <= 0 or base >= self.horizon:
                continue
            calendar = self.db.execute(text("""select j_work_periods,b_working_day
                from t_res_calendar_work_calendar
                where c_workshop_code=:shop and d_calendar_date=:date limit 1"""),
                {'shop': resource.get('c_workshop_code'), 'date': day}).mappings().first()
            if calendar:
                periods = calendar.get('j_work_periods') or []
                placeholder = (len(periods) == 1 and periods[0].get('start') == '00:00'
                               and periods[0].get('end') == '23:59')
                if calendar.get('b_working_day') and placeholder:
                    if self._shift_templates is None:
                        self._shift_templates = [dict(row) for row in self.db.execute(text(
                            "select c_shift_id,c_scope,j_shifts,d_effective_date from t_res_shift_template where b_active=true"
                        )).mappings().all()]
                    shop = resource.get('c_workshop_code')
                    templates = [row for row in self._shift_templates
                                 if row['c_scope'] in (shop, '全厂') and row.get('j_shifts')
                                 and (not row.get('d_effective_date') or row['d_effective_date'] <= day)]
                    templates.sort(key=lambda row: (row['c_scope'] == shop,
                                   str(row.get('d_effective_date') or ''), str(row['c_shift_id'])), reverse=True)
                    # Match the frontend's template-backed placeholder; do not
                    # silently turn an unknown shift into 24-hour capacity.
                    calendar = {**dict(calendar), 'j_work_periods': templates[0]['j_shifts'] if templates else []}
            blocks.extend(calendar_block_intervals(calendar, base, day_end))
        # Duplicate calendar rows and cross-day clipping can produce adjacent
        # or overlapping blocked intervals.  A CP-SAT NoOverlap collection
        # cannot contain two overlapping fixed intervals, so normalize them
        # before binding the resource calendar.
        merged = []
        for begin, finish in sorted((int(a), int(b)) for a, b in blocks if b > a):
            if merged and begin <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], finish))
            else:
                merged.append((begin, finish))
        self._calendar_cache[cache_key] = tuple(merged)
        return merged

    def unavailable_blocks(self, resource_id):
        return resource_unavailable_intervals(self.db, resource_id, self.started, self.horizon)

    def tooling_unavailable_blocks(self, tool_instance_id):
        return tooling_unavailable_intervals(self.db, tool_instance_id, self.started, self.horizon)

    def transition(self, previous, current, resource_code=None, force=False):
        return resolve_transition_minutes(self.db, previous, current, resource_code, force=force)

    @staticmethod
    def bind_no_overlap(model, interval_groups):
        """统一把设备/工装占用组绑定到 CP-SAT NoOverlap。"""
        for intervals in interval_groups.values():
            if intervals:
                model.add_no_overlap(intervals)
