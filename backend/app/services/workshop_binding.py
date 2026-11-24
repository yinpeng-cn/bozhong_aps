"""Resource ownership and optional process defaults; process capability is independent."""
import json
from math import isfinite
from fastapi import HTTPException
from sqlalchemy import text

WORKSHOPS = ('印刷车间', '机械车间', '制袋车间', '包装车间')
SHARED_TOOL_WORKSHOP = '全厂共享'


def process_workshops(db):
    if db is None:
        return None
    return {row['c_process_code']: row['c_workshop_code'] for row in db.execute(text(
        "select c_process_code,c_workshop_code from t_mst_process_workshop where c_status='active'"
    )).mappings().all()}


def as_list(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return [value] if value else []
    return list(value) if isinstance(value, (list, tuple, set)) else ([] if value is None else [value])


def normalize_dimension_range(value):
    """Store positive equipment limits. Zero and blank leave that bound open."""
    if value in (None, ''):
        return {}
    if not isinstance(value, dict):
        raise HTTPException(422, detail={'code': 'RESOURCE_DIMENSION_RANGE_INVALID', 'message': '设备尺寸范围必须是长、宽、高的最小值和最大值'})
    normalized = {}
    labels = {'length': '长', 'width': '宽', 'height': '高'}
    for axis, label in labels.items():
        raw_min = value.get(f'{axis}Min', value.get(f'{axis}_min'))
        raw_max = value.get(f'{axis}Max', value.get(f'{axis}_max'))
        try:
            minimum = 0 if raw_min in (None, '') else float(raw_min)
            maximum = 0 if raw_max in (None, '') else float(raw_max)
        except (OverflowError, TypeError, ValueError) as exc:
            raise HTTPException(422, detail={'code': 'RESOURCE_DIMENSION_RANGE_INVALID', 'message': f'{label}的尺寸边界必须是非负数字'}) from exc
        if any(not isfinite(bound) or bound < 0 for bound in (minimum, maximum)):
            raise HTTPException(422, detail={'code': 'RESOURCE_DIMENSION_RANGE_INVALID', 'message': f'{label}的尺寸边界必须是非负数字'})
        if maximum and minimum > maximum:
            raise HTTPException(422, detail={'code': 'RESOURCE_DIMENSION_RANGE_INVALID', 'message': f'{label}的最小值不能大于最大值'})
        if minimum:
            normalized[f'{axis}Min'] = minimum
        if maximum:
            normalized[f'{axis}Max'] = maximum
    if normalized:
        normalized['unit'] = str(value.get('unit') or 'mm')
    return normalized


def resolve_process_codes(db, values):
    codes = []
    for value in as_list(values):
        row = db.execute(text('''select c_process_code from t_mst_local_process
            where c_process_code=:v or c_process_id=:v or c_process_name=:v
            order by (c_process_code=:v) desc limit 1'''), {'v': str(value)}).scalar()
        codes.append(str(row or value))
    return list(dict.fromkeys(codes))


def valid_workshop(value):
    return isinstance(value, str) and bool(value.strip()) and value==value.strip() and len(value)<=64 and value not in {'待配置','全厂','全厂共享','—'}


def workshop_options(db):
    """Use actual configured workshops; the built-in four are starter choices."""
    rows=db.execute(text("""select c_workshop_code from t_res_base_resource
        union select c_workshop_code from t_res_calendar_work_calendar
        union select c_scope from t_res_shift_template where b_active=true""")).scalars().all()
    return list(dict.fromkeys([*WORKSHOPS, *sorted({x for x in rows if valid_workshop(x)})]))


def validate_scope(db, workshop, codes, *, shared_workshops=None, allow_shared=False):
    """Validate user-owned resource scope, never compare with process defaults."""
    allowed = as_list(shared_workshops)
    if not valid_workshop(workshop) and not (allow_shared and workshop == SHARED_TOOL_WORKSHOP):
        raise HTTPException(422, detail={'code': 'WORKSHOP_REQUIRED', 'message': '请选择明确的所属车间'})
    if workshop == SHARED_TOOL_WORKSHOP and (not allowed or any(not valid_workshop(x) for x in allowed)):
        raise HTTPException(422, detail={'code': 'SHARED_WORKSHOP_SCOPE_REQUIRED', 'message': '共享工装必须指定适用车间'})
    return workshop


def normalize_resource_capability(db, capability):
    cap = dict(capability or {})
    values = next((cap[k] for k in ('processCodes','processCode','processes','process_code','process') if k in cap), [])
    cap['processCodes'] = resolve_process_codes(db, values)
    raw_range = cap.get('dimensionRange', cap.get('sizeRange'))
    cap['dimensionRange'] = normalize_dimension_range(raw_range)
    cap.pop('sizeRange', None)
    return cap
