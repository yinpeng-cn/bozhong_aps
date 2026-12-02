"""Per-tool change history shared by master data, routing and ERP writes."""
import json
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.services.ids import new_id
from app.scheduling.constraint_model import tooling_requirements


def record_tool_change(db, user, action, tool_id, before=None, after=None):
    def snapshot(value):
        if value is not None:
            return json.dumps({**value, 'toolId': tool_id}, ensure_ascii=False, default=str)

    db.execute(text("""insert into t_aud_log_operation_log
        (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status)
        values (:log,:user,:action,'tooling',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"""),
        {'log': new_id('audit'), 'user': user['sub'], 'action': action, 'id': tool_id,
         'before': snapshot(before), 'after': snapshot(after)})


# The first APIs stored the database row before editing and an API patch afterwards.
# Read both representations so old records retain their original meaning.
_MASTER = {
    'code': ('c_tool_code', '工装编码'), 'name': ('c_tool_name', '工装名称'),
    'type': ('c_tool_type', '工装类型'), 'spec': ('c_specification', '规格'),
    'workshop': ('c_workshop_code', '归属车间'), 'location': ('c_location', '存放区域'),
    'status': ('c_tool_status', '工装状态'), 'total': ('n_total_quantity', '总数'),
    'available': ('n_available_quantity', '可用数'), 'changeover': ('n_changeover_minutes', '默认工装切换时间'),
    'processes': ('j_processes', '适用工序'), 'mode': ('mode', '管理方式'),
    'participatesInAps': ('participatesInAps', '参与 APS 排产'), 'priority': ('priority', '默认使用优先级'),
    'allowedWorkshops': ('allowedWorkshops', '共享车间'), 'products': ('products', '产品关系'),
    'note': ('note', '备注'), 'unavailablePeriods': ('unavailablePeriods', '不可用时段'),
}
_INSTANCE = {
    'instanceCode': ('c_instance_code', '实例编号'), 'status': ('c_tool_status', '状态'),
    'workshop': ('c_workshop_code', '车间'), 'resourceCode': ('c_resource_code', '绑定设备'),
    'productIds': ('j_product_ids', '适用产品'), 'processCodes': ('j_process_codes', '适用工序'),
    'specification': ('c_specification', '规格'), 'calibrationDueTime': ('d_calibration_due_time', '校准到期时间'),
}
_MATRIX = {
    'from_tool': ('c_from_tool_instance', '前工装'), 'to_tool': ('c_to_tool_instance', '后工装'),
    'from_product': ('c_from_product', '前产品'), 'to_product': ('c_to_product', '后产品'),
    'resource': ('c_resource_code', '设备'), 'changeover': ('n_changeover_minutes', '切换时间'),
    'mold': ('n_change_mold_minutes', '换模时间'), 'trial': ('n_trial_minutes', '试制时间'),
    'cleaning': ('n_cleaning_minutes', '清洁时间'), 'clear': ('n_line_clear_minutes', '清线时间'),
}
_STATUS = {'available': '正常', 'occupied': '实际占用', 'actual': '实际占用', 'repair': '维修',
           'maintenance': '维修', 'calibration': '待校准', 'unavailable': '不可用', 'frozen': '冻结'}


def _fields(row, fields):
    extra = row.get('j_extra_data') or row.get('extra')
    extra = extra if isinstance(extra, dict) else {}
    values = {}
    for key, (column, _) in fields.items():
        if column in row:
            values[key] = row[column]
        elif key in row:
            values[key] = row[key]
        elif key in extra:
            values[key] = extra[key]
    return values


def _minute(value):
    if not value:
        return '未设置'
    try:
        dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if dt.tzinfo:
            dt = dt.astimezone(ZoneInfo('Asia/Shanghai'))
        return dt.strftime('%Y-%m-%d %H:%M')
    except ValueError:
        return str(value)


def _display(key, value):
    if value is None or value == '' or value == []:
        return '未设置'
    if key == 'status':
        return _STATUS.get(str(value), str(value))
    if key == 'calibrationDueTime':
        return _minute(value)
    if isinstance(value, bool):
        return '是' if value else '否'
    if isinstance(value, list):
        return '、'.join(str(item) for item in value if isinstance(item, (str, int))) or '已设置'
    if key in ('total', 'available', 'changeover', 'mold', 'trial', 'cleaning', 'clear'):
        try:
            number = format(Decimal(str(value)), 'f')
        except InvalidOperation:
            return str(value)
        if '.' in number:
            number = number.rstrip('0').rstrip('.')
        return number if key in ('total', 'available') else number + ' 分钟'
    return str(value)


def _products_by_code(value):
    if not isinstance(value, list):
        return {}
    return {str(p['code']): p for p in value if isinstance(p, dict) and p.get('code')}


def _differences(before, after, fields):
    old, new = _fields(before, fields), _fields(after, fields)
    if fields is _MASTER and 'c_tool_id' in before:
        old.setdefault('participatesInAps', True)
        old.setdefault('priority', '主用')
        if 'c_tool_id' in after:
            new.setdefault('participatesInAps', True)
            new.setdefault('priority', '主用')
    changes = []
    for key, value in new.items():
        previous = old.get(key)
        if key == 'products':
            if previous != value:
                old_products = _products_by_code(previous)
                new_products = _products_by_code(value)
                product_changes = []
                for verb, codes in [('新增', new_products.keys() - old_products.keys()),
                                    ('移除', old_products.keys() - new_products.keys()),
                                    ('调整', {c for c in old_products.keys() & new_products if old_products[c] != new_products[c]})]:
                    if codes:
                        product_changes.append(verb + '产品关系 ' + '、'.join(sorted(map(str, codes))))
                if previous or value:
                    changes.extend(product_changes or ['调整产品关系'])
            continue
        if key == 'unavailablePeriods':
            if (previous or []) != (value or []):
                changes.append('调整不可用时段')
            continue
        left, right = _display(key, previous), _display(key, value)
        if left != right:
            changes.append(f'{fields[key][1]}由{left}改为{right}')
    return '，'.join(changes)


def change_summary(action, before, after, business_id=''):
    before, after = before or {}, after or {}
    if action == 'TOOLING_BASELINE':
        return '工装主档已建立。'
    if action == 'TOOLING_CREATE':
        fields = _fields(after, _MASTER)
        counts = [label + ' ' + _display(key, fields[key]) for key, label in [('total', '总数'), ('available', '可用')]
                  if fields.get(key) is not None]
        return '新增工装' + ('，' + '，'.join(counts) if counts else '') + '。'
    if action == 'TOOLING_UPDATE':
        return (_differences(before, after, _MASTER) or '保存工装配置') + '。'
    if action == 'TOOLING_DISABLE':
        return '停用工装主档。'
    if action in ('TOOLING_INSTANCE_CREATE', 'TOOLING_INSTANCE_UPDATE'):
        old, new = _fields(before, _INSTANCE), _fields(after, _INSTANCE)
        code = new.get('instanceCode') or after.get('code') or old.get('instanceCode') or business_id
        if action.endswith('CREATE'):
            return f'新增工装实例 {code}' + ('，状态为' + _display('status', new['status']) if new.get('status') else '') + '。'
        changes = _differences(before, after, _INSTANCE)
        return f'更新工装实例 {code}' + ('，' + changes if changes else '') + '。'
    if action.startswith('TOOLING_BINDING_'):
        old = before.get('c_process_name') or before.get('c_process_code')
        new = after.get('c_process_name') or after.get('processCode')
        if action.endswith('DELETE'):
            return f'解除与工序“{old}”的绑定。'
        if action.endswith('UPDATE'):
            return f'将绑定工序由“{old}”改为“{new}”。'
        return f'绑定工序“{new}”。'
    if action.startswith('TOOLING_UNAVAILABILITY_'):
        removing = action.endswith('DELETE')
        row = before if removing else after
        scope = row.get('instanceCode') or row.get('c_tool_instance_id') or '全部实例'
        reason = row.get('c_reason')
        return (f'{"撤销" if removing else "设置"}{scope}的不可用时段，'
                f'{_minute(row.get("d_start_time"))} 至 {_minute(row.get("d_end_time"))}'
                + (f'，原因：{reason}' if reason else '') + '。')
    if action == 'TOOLING_ROUTE_CHANGE':
        changes = []
        for verb, a, b in [('新增', after, before), ('移除', before, after)]:
            steps = sorted(set(a.get('steps') or []) - set(b.get('steps') or []))
            if steps:
                changes.append(verb + '工装引用（' + '、'.join(steps) + '）')
        return f'工艺 {after["routeCode"]} ' + '，'.join(changes) + '。'
    if action == 'TOOLING_JOINT_PLAN_CREATE':
        return f'加入联产方案“{after["name"]}”（{after["code"]}）。'
    if action == 'TOOLING_MATRIX_SYNC':
        if not before.get('id'):
            return f'新增切换矩阵 {after["id"]}，切换时间为{_display("changeover", after["changeover"])}。'
        changes = _differences(before, after, _MATRIX)
        return f'同步切换矩阵 {after["id"]}' + ('，' + changes if changes else '') + '。'
    return '保存工装变更。'


def resolve_tool_ids(db, keys):
    if not keys:
        return {}
    rows = db.execute(text("""select distinct on (ref) ref,c_tool_id from (
            select c_tool_id as ref,c_tool_id,1 as priority from t_mst_tooling_resource where c_tool_id=any(:keys)
            union all select c_tool_code,c_tool_id,2 from t_mst_tooling_resource where c_tool_code=any(:keys)
            union all select c_tool_instance_id,c_tool_id,3 from t_mst_tooling_instance where c_tool_instance_id=any(:keys)
            union all select c_instance_code,c_tool_id,4 from t_mst_tooling_instance where c_instance_code=any(:keys)
        ) aliases order by ref,priority"""), {'keys': list(keys)}).all()
    return dict(rows)


def stored_tool_steps(db, route_id):
    # ERP route snapshots can omit operations preserved in the normalized master.
    rows = db.execute(text("""select c_process_id as "processId",c_process_code as "processCode",
        c_process_name as "processName",j_process_constraints as constraints
        from t_mst_route_process where c_route_id=:id"""), {'id':route_id}).mappings()
    return [dict(row) for row in rows]


def route_tool_assignments(data):
    result = defaultdict(set)
    for index, variant in enumerate(data.get('variants') or [{}]):
        if not isinstance(variant, dict):
            continue
        label = variant.get('code') if index else '标准工艺'
        config = variant.get('config')
        configured = config.get('tools') if isinstance(config, dict) else None
        configured = configured if isinstance(configured, dict) else {}
        # Legacy configurations sometimes only stored a map of step names.
        steps = variant.get('processes', data.get('processes')) or [{'processName': name} for name in configured]
        for step in steps:
            if not isinstance(step, dict):
                continue
            code, name = step.get('processCode'), step.get('processName')
            tools = configured.get(code, configured.get(name))
            if isinstance(tools, list):
                constraints = {'toolIds': tools}
            elif isinstance(tools, dict):
                constraints = tools
            else:
                constraints = step.get('constraints')
            required, groups = tooling_requirements({'constraints': constraints})
            for key in required.union(*groups):
                if isinstance(key, str) and key:
                    result[key].add(f'{label} · {name or code}')
    return result


def record_route_changes(db, user, route_code, previous, saved, *, source=None):
    old, new = route_tool_assignments(previous), route_tool_assignments(saved)
    keys = {k for k in old.keys() | new.keys() if old[k] != new[k]}
    if not keys:
        return
    ids = resolve_tool_ids(db, old.keys() | new.keys())
    old_steps, new_steps = defaultdict(set), defaultdict(set)
    for key, tool_id in ids.items():
        old_steps[tool_id].update(old[key])
        new_steps[tool_id].update(new[key])
    for tool_id in old_steps:
        if old_steps[tool_id] != new_steps[tool_id]:
            record_tool_change(db, user, 'TOOLING_ROUTE_CHANGE', tool_id,
                               {'routeCode': route_code, 'steps': sorted(old_steps[tool_id])},
                               {'routeCode': route_code, 'steps': sorted(new_steps[tool_id]), 'source': source})


def record_matrix_changes(db, user, before, values):
    old = _fields(before or {}, _MATRIX)
    new = {key: values[key] for key in _MATRIX}
    if not _differences(old, new, _MATRIX):
        return
    keys = {row[k] for row in (old, new) for k in ('from_tool', 'to_tool') if row.get(k)}
    for tool_id in set(resolve_tool_ids(db, keys).values()):
        record_tool_change(db, user, 'TOOLING_MATRIX_SYNC', tool_id,
                           {**old, 'id':values['id']} if before else None, {**new, 'id':values['id']})
