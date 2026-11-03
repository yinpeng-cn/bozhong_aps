#!/usr/bin/env python3
"""事务化导入现场 CSV 基线。

导入前先执行同一份校验器；任一文件或数据库写入失败都会回滚整批，
并输出文件哈希、行数和写入统计，避免现场数据只导入半套。
"""
from __future__ import annotations

import argparse, csv, json
from datetime import datetime
from pathlib import Path
from sqlalchemy import text

from app.db.session import SessionLocal
from app.services.material_status import calculate_material_status
from tools.validate_production_dataset import validate_dataset


def _time(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=__import__('datetime').timezone.utc)


def _rows(root, name):
    path = Path(root) / name
    if not path.exists():
        return []
    with path.open(newline='', encoding='utf-8-sig') as fh:
        return list(csv.DictReader(fh))


def _json(value, default):
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return [x.strip() for x in str(value).split('|') if x.strip()]


def import_dataset(root: str | Path) -> dict:
    root = Path(root)
    validation = validate_dataset(root)
    if not validation['valid']:
        raise ValueError(json.dumps(validation['errors'], ensure_ascii=False))
    stats = {}
    with SessionLocal() as db:
        try:
            customers = _rows(root, 'customers.csv')
            for row in customers:
                db.execute(text("""insert into t_mst_customer_customer
                    (c_customer_id,c_customer_code,c_customer_name,c_customer_grade,d_source_update_time)
                    values (:id,:code,:name,:grade,:source)
                    on conflict(c_customer_id) do update set c_customer_code=excluded.c_customer_code,
                    c_customer_name=excluded.c_customer_name,c_customer_grade=excluded.c_customer_grade,
                    d_source_update_time=excluded.d_source_update_time,d_update_time=now()
                    where t_mst_customer_customer.d_source_update_time is null
                       or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_mst_customer_customer.d_source_update_time)"""),
                    {'id': row['customer_id'], 'code': row['customer_code'], 'name': row['customer_name'],
                     'grade': row.get('customer_grade') or None, 'source': _time(row.get('source_update_time'))})
            stats['customers'] = len(customers)

            products = _rows(root, 'products.csv')
            for row in products:
                db.execute(text("""insert into t_mst_product_product
                    (c_product_id,c_product_code,c_product_name,c_product_version,c_material_code,c_specification,c_unit,d_source_update_time)
                    values (:id,:code,:name,:version,:material,:spec,:unit,:source)
                    on conflict(c_product_id) do update set c_product_code=excluded.c_product_code,
                    c_product_name=excluded.c_product_name,c_product_version=excluded.c_product_version,
                    c_material_code=excluded.c_material_code,c_specification=excluded.c_specification,
                    c_unit=excluded.c_unit,d_source_update_time=excluded.d_source_update_time,d_update_time=now()
                    where t_mst_product_product.d_source_update_time is null
                       or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_mst_product_product.d_source_update_time)"""),
                    {'id': row['product_id'], 'code': row['product_code'], 'name': row['product_name'],
                     'version': row.get('product_version') or None, 'material': row.get('material_code') or None,
                     'spec': '|'.join(x for x in (row.get('length'), row.get('width'), row.get('thickness')) if x) or None,
                     'unit': row.get('unit') or '件', 'source': _time(row.get('source_update_time'))})
            stats['products'] = len(products)

            # BOM 明细是产品主档的业务事实；按产品聚合后一次写入，避免只导入订单摘要。
            bom_rows = _rows(root, 'bom.csv')
            bom_by_product = {}
            for row in bom_rows:
                bom_by_product.setdefault(row['product_id'], []).append({
                    'processCode': row.get('process_code'), 'materialId': row.get('material_id'),
                    'materialName': row.get('material_name'), 'requiredQuantity': float(row.get('required_quantity') or 0),
                    'quantityUnit': row.get('quantity_unit') or '件', 'substituteGroup': row.get('substitute_group') or None,
                })
            bom_ignored = bom_created = bom_updated = 0
            for product_id, items in bom_by_product.items():
                # BOM 有独立源时间；旧 BOM 不能覆盖较新的产品结构。
                source_times = [_time(r.get('source_update_time')) for r in bom_rows
                                if r.get('product_id') == product_id and r.get('source_update_time')]
                bom_source = max(source_times) if source_times else None
                old = db.execute(text("select d_bom_source_update_time,j_bom_data from t_mst_product_product where c_product_id=:id"), {'id': product_id}).mappings().first()
                result = db.execute(text("""update t_mst_product_product
                    set j_bom_data=cast(:bom as jsonb),d_bom_source_update_time=:source,c_bom_version=:version,
                        d_bom_effective_time=:effective,c_bom_source_batch_id=:batch,d_update_time=now()
                    where c_product_id=:id and (d_bom_source_update_time is null
                       or (cast(:source as timestamptz) is not null and cast(:source as timestamptz) > d_bom_source_update_time))"""),
                    {'id': product_id, 'bom': json.dumps({'items': items}, ensure_ascii=False), 'source': bom_source,
                     'version': next((r.get('product_version') for r in bom_rows if r.get('product_id') == product_id and r.get('product_version')), None),
                     'effective': next((_time(r.get('effective_time')) for r in bom_rows if r.get('product_id') == product_id and r.get('effective_time')), None),
                     'batch': next((r.get('source_batch_id') for r in bom_rows if r.get('product_id') == product_id and r.get('source_batch_id')), None)})
                if result.rowcount == 0:
                    bom_ignored += 1
                elif old and old.get('j_bom_data'):
                    bom_updated += 1
                else:
                    bom_created += 1
                if result.rowcount:
                    version = next((r.get('product_version') for r in bom_rows if r.get('product_id') == product_id and r.get('product_version')), None)
                    batch = next((r.get('source_batch_id') for r in bom_rows if r.get('product_id') == product_id and r.get('source_batch_id')), None)
                    effective = next((_time(r.get('effective_time')) for r in bom_rows if r.get('product_id') == product_id and r.get('effective_time')), None)
                    snapshot_id = f"{product_id}:{version or 'UNKNOWN'}:{bom_source.isoformat() if bom_source else 'UNKNOWN'}"
                    db.execute(text("""insert into t_mst_product_bom_version
                        (c_bom_snapshot_id,c_product_id,c_bom_version,c_source_batch_id,c_bom_status,d_effective_time,d_source_update_time,j_bom_data)
                        values(:snapshot,:product,:version,:batch,'active',:effective,:source,cast(:bom as jsonb))
                        on conflict(c_bom_snapshot_id) do update set c_bom_status='active',d_effective_time=excluded.d_effective_time,
                        d_source_update_time=excluded.d_source_update_time,j_bom_data=excluded.j_bom_data,d_update_time=now()"""),
                        {'snapshot': snapshot_id, 'product': product_id, 'version': version, 'batch': batch,
                         'effective': effective, 'source': bom_source, 'bom': json.dumps({'items': items}, ensure_ascii=False)})
            # 现场可以用 products.csv 的 bomStatus/isBomDeleted 标记停用或删除；
            # 这会生成空的 BOM 快照，而不是保留旧明细继续参与齐套计算。
            for product in products:
                raw_status = str(product.get('bom_status') or '').lower()
                if raw_status not in ('deleted', 'inactive', '停用', '删除') and str(product.get('is_bom_deleted') or '').lower() not in ('true','1','yes'):
                    continue
                product_id = product['product_id']; source = _time(product.get('source_update_time'))
                result = db.execute(text("""update t_mst_product_product set j_bom_data='{"items":[]}'::jsonb,
                    d_bom_source_update_time=:source,c_bom_version=:version,c_bom_source_batch_id=:batch,d_update_time=now()
                    where c_product_id=:id and (d_bom_source_update_time is null or (cast(:source as timestamptz) is not null and cast(:source as timestamptz)>d_bom_source_update_time))"""),
                    {'id': product_id, 'source': source, 'version': product.get('product_version'), 'batch': product.get('source_batch_id')})
                if result.rowcount:
                    bom_updated += 1
                    version = product.get('product_version'); batch = product.get('source_batch_id')
                    snapshot_id = f"{product_id}:{version or 'UNKNOWN'}:{source.isoformat() if source else 'UNKNOWN'}"
                    db.execute(text("""insert into t_mst_product_bom_version
                        (c_bom_snapshot_id,c_product_id,c_bom_version,c_source_batch_id,c_bom_status,d_source_update_time,j_bom_data)
                        values(:snapshot,:product,:version,:batch,'inactive',:source,'{"items":[]}'::jsonb)
                        on conflict(c_bom_snapshot_id) do update set c_bom_status='inactive',d_source_update_time=excluded.d_source_update_time,
                        j_bom_data=excluded.j_bom_data,d_update_time=now()"""),
                        {'snapshot': snapshot_id, 'product': product_id, 'version': version, 'batch': batch, 'source': source})
                else:
                    bom_ignored += 1
            stats['bom'] = len(bom_rows)
            stats['bomCreated'] = bom_created
            stats['bomUpdated'] = bom_updated
            stats['bomIgnored'] = bom_ignored

            routes = _rows(root, 'routes.csv')
            for row in routes:
                db.execute(text("""insert into t_mst_route_process_route
                    (c_route_id,c_route_code,c_route_version,c_product_id,c_route_status,d_effective_time,d_expire_time,d_source_update_time)
                    values (:id,:code,:version,:product,:status,:start,:end,:source)
                    on conflict(c_route_id) do update set c_route_code=excluded.c_route_code,
                    c_route_version=excluded.c_route_version,c_product_id=excluded.c_product_id,
                    c_route_status=excluded.c_route_status,d_effective_time=excluded.d_effective_time,
                    d_expire_time=excluded.d_expire_time,d_source_update_time=excluded.d_source_update_time,d_update_time=now()
                    where t_mst_route_process_route.d_source_update_time is null
                       or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_mst_route_process_route.d_source_update_time)"""),
                    {'id': row['route_id'], 'code': row['route_code'], 'version': row.get('route_version') or '1',
                     'product': row['product_id'], 'status': row.get('route_status') or 'active',
                     'start': _time(row.get('effective_from')), 'end': _time(row.get('effective_to')),
                     'source': _time(row.get('source_update_time'))})
            stats['routes'] = len(routes)
            processes = _rows(root, 'processes.csv')
            for row in processes:
                constraints = {'predecessorCodes': _json(row.get('predecessor_codes'), []), 'resourceCodes': _json(row.get('resource_codes'), []), 'toolGroups': _json(row.get('tool_groups'), [])}
                for key, field in (('changeoverMinutes','changeover_minutes'),('setupMinutes','setup_minutes'),('changeMoldMinutes','change_mold_minutes'),('trialMinutes','trial_minutes'),('cleaningMinutes','cleaning_minutes'),('lineClearMinutes','line_clear_minutes')):
                    if row.get(field): constraints[key] = float(row[field])
                db.execute(text("""insert into t_mst_route_process
                    (c_process_id,c_route_id,c_process_code,c_process_name,n_sequence_no,b_required,n_standard_duration,c_duration_unit,j_process_constraints,d_source_update_time)
                    values (:id,:route,:code,:name,:seq,:required,:duration,:unit,cast(:constraints as jsonb),:source)
                    on conflict(c_process_id) do update set c_route_id=excluded.c_route_id,c_process_code=excluded.c_process_code,
                    c_process_name=excluded.c_process_name,n_sequence_no=excluded.n_sequence_no,b_required=excluded.b_required,
                    n_standard_duration=excluded.n_standard_duration,c_duration_unit=excluded.c_duration_unit,
                    j_process_constraints=excluded.j_process_constraints,d_source_update_time=excluded.d_source_update_time,d_update_time=now()
                    where t_mst_route_process.d_source_update_time is null
                       or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_mst_route_process.d_source_update_time)"""),
                    {'id': row['process_id'], 'route': row['route_id'], 'code': row['process_code'], 'name': row['process_name'],
                     'seq': int(row['sequence_no']), 'required': str(row.get('required','true')).lower() == 'true',
                     'duration': float(row['standard_duration']), 'unit': row.get('duration_unit') or 'minute',
                     'constraints': json.dumps(constraints, ensure_ascii=False), 'source': _time(row.get('source_update_time'))})
            stats['processes'] = len(processes)

            resources = _rows(root, 'resources.csv')
            for row in resources:
                capability = next((x for x in _rows(root, 'resource_capabilities.csv') if x.get('resource_id') == row['resource_id']), None)
                cap = dict(capability or {})
                db.execute(text("""insert into t_res_base_resource
                    (c_resource_id,c_resource_code,c_resource_name,c_workshop_code,c_resource_type,j_capability_data,c_resource_status,b_enabled,d_source_update_time)
                    values (:id,:code,:name,:workshop,'equipment',cast(:cap as jsonb),:status,:enabled,:source)
                    on conflict(c_resource_id) do update set c_resource_code=excluded.c_resource_code,
                    c_resource_name=excluded.c_resource_name,c_workshop_code=excluded.c_workshop_code,
                    j_capability_data=excluded.j_capability_data,c_resource_status=excluded.c_resource_status,
                    b_enabled=excluded.b_enabled,d_source_update_time=excluded.d_source_update_time,d_update_time=now()
                    where t_res_base_resource.d_source_update_time is null
                       or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_res_base_resource.d_source_update_time)"""),
                    {'id': row['resource_id'], 'code': row['resource_code'], 'name': row['resource_name'],
                     'workshop': row.get('workshop_code') or None, 'cap': json.dumps(cap, ensure_ascii=False),
                     'status': row.get('resource_status') or 'available', 'enabled': str(row.get('enabled','true')).lower() == 'true',
                     'source': _time(row.get('source_update_time'))})
            stats['resources'] = len(resources)

            tooling = _rows(root, 'tooling.csv')
            for row in tooling:
                db.execute(text("""insert into t_mst_tooling_resource
                    (c_tool_id,c_tool_code,c_tool_name,c_tool_type,c_specification,c_workshop_code,n_total_quantity,n_available_quantity,c_tool_status,n_changeover_minutes,b_enabled,d_source_update_time)
                    values (:id,:code,:name,:type,:spec,:workshop,:total,:available,:status,:changeover,:enabled,:source)
                    on conflict(c_tool_id) do update set c_tool_code=excluded.c_tool_code,c_tool_name=excluded.c_tool_name,
                    c_tool_type=excluded.c_tool_type,c_specification=excluded.c_specification,c_workshop_code=excluded.c_workshop_code,
                    n_total_quantity=excluded.n_total_quantity,n_available_quantity=excluded.n_available_quantity,c_tool_status=excluded.c_tool_status,
                    n_changeover_minutes=excluded.n_changeover_minutes,b_enabled=excluded.b_enabled,d_source_update_time=excluded.d_source_update_time,d_update_time=now()
                    where t_mst_tooling_resource.d_source_update_time is null
                       or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_mst_tooling_resource.d_source_update_time)"""),
                    {'id': row['tool_id'], 'code': row['tool_code'], 'name': row['tool_name'], 'type': row.get('tool_type'),
                     'spec': row.get('specification'), 'workshop': row.get('workshop_code'), 'total': float(row.get('total_quantity') or 0),
                     'available': float(row.get('available_quantity') or 0), 'status': row.get('tool_status') or 'available',
                     'changeover': float(row.get('changeover_minutes') or 0), 'enabled': True, 'source': _time(row.get('source_update_time'))})
            stats['tooling'] = len(tooling)

            instances = _rows(root, 'tooling_instances.csv')
            for row in instances:
                db.execute(text("""insert into t_mst_tooling_instance
                    (c_tool_instance_id,c_tool_id,c_instance_code,c_tool_status,c_workshop_code,c_resource_code,j_product_ids,j_process_codes,c_specification,d_calibration_due_time,d_source_update_time)
                    values(:id,:tool,:code,:status,:workshop,:resource,cast(:products as jsonb),cast(:processes as jsonb),:spec,:calibration,:source)
                    on conflict(c_tool_instance_id) do update set c_tool_id=excluded.c_tool_id,c_instance_code=excluded.c_instance_code,
                    c_tool_status=excluded.c_tool_status,c_workshop_code=excluded.c_workshop_code,c_resource_code=excluded.c_resource_code,
                    j_product_ids=excluded.j_product_ids,j_process_codes=excluded.j_process_codes,c_specification=excluded.c_specification,
                    d_calibration_due_time=excluded.d_calibration_due_time,d_source_update_time=excluded.d_source_update_time,d_update_time=now()
                    where t_mst_tooling_instance.d_source_update_time is null
                       or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_mst_tooling_instance.d_source_update_time)"""),
                    {'id': row['tool_instance_id'], 'tool': row['tool_id'], 'code': row['instance_code'], 'status': row.get('tool_status') or 'available',
                     'workshop': row.get('workshop_code') or None, 'resource': row.get('resource_code') or None,
                     'products': json.dumps(_json(row.get('product_ids'), []), ensure_ascii=False),
                     'processes': json.dumps(_json(row.get('process_codes'), []), ensure_ascii=False), 'spec': row.get('specification') or None,
                     'calibration': _time(row.get('calibration_due_time')), 'source': _time(row.get('source_update_time'))})
            stats['toolingInstances'] = len(instances)

            matrices = _rows(root, 'tool_changeover_matrix.csv')
            for row in matrices:
                db.execute(text("""insert into t_mst_tooling_changeover_matrix
                    (c_matrix_id,c_from_tool_instance,c_to_tool_instance,c_from_product,c_to_product,c_resource_code,
                     n_changeover_minutes,n_change_mold_minutes,n_trial_minutes,n_cleaning_minutes,n_line_clear_minutes,d_source_update_time)
                    values (:id,:from_tool,:to_tool,:from_product,:to_product,:resource,:changeover,:mold,:trial,:cleaning,:clear,:source)
                    on conflict(c_matrix_id) do update set n_changeover_minutes=excluded.n_changeover_minutes,
                    n_change_mold_minutes=excluded.n_change_mold_minutes,n_trial_minutes=excluded.n_trial_minutes,
                    n_cleaning_minutes=excluded.n_cleaning_minutes,n_line_clear_minutes=excluded.n_line_clear_minutes,
                    d_source_update_time=excluded.d_source_update_time,d_update_time=now()
                    where t_mst_tooling_changeover_matrix.d_source_update_time is null
                       or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_mst_tooling_changeover_matrix.d_source_update_time)"""),
                    {'id': row.get('matrix_id') or f"{row.get('from_tool_instance','ANY')}-{row.get('to_tool_instance','ANY')}-{row.get('resource_code','ANY')}",
                     'from_tool': row.get('from_tool_instance') or None, 'to_tool': row.get('to_tool_instance') or None,
                     'from_product': row.get('from_product') or None, 'to_product': row.get('to_product') or None,
                     'resource': row.get('resource_code') or None, 'changeover': float(row.get('changeover_minutes') or 0),
                     'mold': float(row.get('change_mold_minutes') or 0), 'trial': float(row.get('trial_minutes') or 0),
                     'cleaning': float(row.get('cleaning_minutes') or 0), 'clear': float(row.get('line_clear_minutes') or 0),
                     'source': _time(row.get('source_update_time'))})
            stats['toolChangeoverMatrix'] = len(matrices)

            calendars = _rows(root, 'calendar.csv')
            calendar_groups = {}
            for row in calendars:
                key=(row['workshop_code'], row['calendar_date'])
                group=calendar_groups.setdefault(key, {'rows': [], 'periods': []})
                group['rows'].append(row)
                if row.get('shift_start') and row.get('shift_end'):
                    period = {'name': row.get('shift_code') or 'shift', 'start': row['shift_start'], 'end': row['shift_end'], 'break': float(row.get('break_minutes') or 0)}
                    if row.get('break_start') and row.get('break_end'):
                        period.update({'breakStart': row['break_start'], 'breakEnd': row['break_end']})
                    if row.get('break_periods'):
                        period['breakPeriods'] = _json(row.get('break_periods'), [])
                    group['periods'].append(period)
            for (workshop_code, calendar_date), group in calendar_groups.items():
                # 同一日期同一班次不能产生不确定的排程窗口。
                shift_codes = [r.get('shift_code') for r in group['rows'] if r.get('shift_start') and r.get('shift_end')]
                if len(shift_codes) != len(set(shift_codes)):
                    raise ValueError(f'calendar.csv 同一车间/日期存在重复班次：{workshop_code}/{calendar_date}')
                ranked = sorted(group['rows'], key=lambda r: (_time(r.get('source_update_time')) or datetime.min.replace(tzinfo=__import__('datetime').timezone.utc)), reverse=True)
                row=ranked[0]
                periods=group['periods']
                db.execute(text("""insert into t_res_calendar_work_calendar
                    (c_calendar_id,c_workshop_code,d_calendar_date,j_work_periods,b_working_day,j_exception_data,d_source_update_time)
                    values (:id,:workshop,:date,cast(:periods as jsonb),:working,cast(:exception as jsonb),:source)
                    on conflict(c_workshop_code,d_calendar_date) do update set c_calendar_id=excluded.c_calendar_id,
                    j_work_periods=excluded.j_work_periods,b_working_day=excluded.b_working_day,j_exception_data=excluded.j_exception_data,
                    d_source_update_time=excluded.d_source_update_time,d_update_time=now()
                    where t_res_calendar_work_calendar.d_source_update_time is null
                       or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_res_calendar_work_calendar.d_source_update_time)"""),
                    {'id': row['calendar_id'], 'workshop': workshop_code, 'date': calendar_date, 'periods': json.dumps(periods, ensure_ascii=False),
                     'working': str(row.get('working_day','true')).lower() == 'true', 'exception': json.dumps({'type': row.get('exception_type'), 'overtimeType': row.get('overtime_type')}, ensure_ascii=False), 'source': _time(row.get('source_update_time'))})
            stats['calendar'] = len(calendars)

            shutdowns = _rows(root, 'shutdowns.csv')
            for row in shutdowns:
                db.execute(text("""insert into t_res_shutdown_plan(c_shutdown_id,c_workshop_code,d_start_time,d_end_time,c_shift_scope,c_reason,c_status)
                    values(:id,:workshop,:start,:end,:scope,:reason,:status)
                    on conflict(c_shutdown_id) do update set c_workshop_code=excluded.c_workshop_code,d_start_time=excluded.d_start_time,
                    d_end_time=excluded.d_end_time,c_shift_scope=excluded.c_shift_scope,c_reason=excluded.c_reason,c_status=excluded.c_status,d_update_time=now()"""),
                    {'id': row['shutdown_id'], 'workshop': row['workshop_code'], 'start': _time(row['start_time']), 'end': _time(row['end_time']),
                     'scope': row.get('resource_code'), 'reason': row.get('reason'), 'status': row.get('status') or 'planned'})
            stats['shutdowns'] = len(shutdowns)

            orders = _rows(root, 'orders.csv')
            for row in orders:
                db.execute(text("""insert into t_ord_base_production_order
                    (c_order_id,c_order_no,c_order_line_no,c_customer_id,c_product_id,n_order_quantity,c_quantity_unit,d_customer_due_time,c_order_status,c_customer_grade_snapshot,c_material_ready_status,b_locked,d_source_update_time)
                    values(:id,:no,:line,:customer,:product,:qty,:unit,:due,:status,:grade,:material,false,:source)
                    on conflict(c_order_id) do update set c_order_no=excluded.c_order_no,c_order_line_no=excluded.c_order_line_no,
                    c_customer_id=excluded.c_customer_id,c_product_id=excluded.c_product_id,n_order_quantity=excluded.n_order_quantity,
                    c_quantity_unit=excluded.c_quantity_unit,d_customer_due_time=excluded.d_customer_due_time,c_order_status=excluded.c_order_status,
                    c_customer_grade_snapshot=excluded.c_customer_grade_snapshot,c_material_ready_status=excluded.c_material_ready_status,
                    d_source_update_time=excluded.d_source_update_time,d_update_time=now()
                    where t_ord_base_production_order.d_source_update_time is null
                       or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_ord_base_production_order.d_source_update_time)"""),
                    {'id': row['order_id'], 'no': row['order_no'], 'line': row.get('order_line_no') or '1', 'customer': row['customer_id'], 'product': row['product_id'],
                     'qty': float(row['quantity']), 'unit': row.get('quantity_unit') or '件', 'due': _time(row.get('due_time')), 'status': row.get('order_status') or 'pending_schedule',
                     'grade': row.get('customer_grade'), 'material': row.get('material_ready_status') or 'UNKNOWN', 'source': _time(row.get('source_update_time'))})
            stats['orders'] = len(orders)

            material_rows = _rows(root, 'material_readiness.csv')
            for row in material_rows:
                db.execute(text("""insert into t_mst_material_inventory
                    (c_material_id,c_material_code,c_material_name,n_available_quantity,c_unit,d_source_update_time)
                    values(:id,:code,:name,:available,:unit,:source)
                    on conflict(c_material_id) do update set c_material_code=excluded.c_material_code,c_material_name=excluded.c_material_name,
                    n_available_quantity=excluded.n_available_quantity,c_unit=excluded.c_unit,d_source_update_time=excluded.d_source_update_time,d_update_time=now()
                    where t_mst_material_inventory.d_source_update_time is null
                       or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_mst_material_inventory.d_source_update_time)"""),
                    {'id': row['material_id'], 'code': row['material_id'], 'name': row.get('material_name'),
                     'available': float(row.get('available_quantity') or 0), 'unit': row.get('quantity_unit') or '件', 'source': _time(row.get('source_update_time'))})
                db.execute(text("""insert into t_ord_material_readiness_detail
                    (c_order_id,c_material_id,n_required_quantity,n_available_quantity,n_shortage_quantity,c_material_ready_status,d_expected_arrival_time,d_source_update_time)
                    values(:order,:material,:required,:available,:shortage,:status,:arrival,:source)
                    on conflict(c_order_id,c_material_id) do update set n_required_quantity=excluded.n_required_quantity,
                    n_available_quantity=excluded.n_available_quantity,n_shortage_quantity=excluded.n_shortage_quantity,
                    c_material_ready_status=excluded.c_material_ready_status,d_expected_arrival_time=excluded.d_expected_arrival_time,
                    d_source_update_time=excluded.d_source_update_time,d_update_time=now()
                    where t_ord_material_readiness_detail.d_source_update_time is null
                       or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_ord_material_readiness_detail.d_source_update_time)"""),
                    {'order': row['order_id'], 'material': row['material_id'], 'required': float(row.get('required_quantity') or 0),
                     'available': float(row.get('available_quantity') or 0), 'shortage': float(row.get('shortage_quantity') or 0),
                     'status': row.get('material_ready_status') or 'UNKNOWN', 'arrival': _time(row.get('expected_arrival_time')),
                     'source': _time(row.get('source_update_time'))})
            # 订单门禁与明细在同一事务内更新；任何缺料明细都会将订单置为 SHORTAGE，
            # 全部齐套才允许 READY，不能只导入库存而留下旧的 UNKNOWN 状态。
            # 每个订单都必须经过齐套计算；即使齐套文件没有该订单明细，也必须保持 UNKNOWN，
            # 不能沿用 CSV 中可能过时的 READY。
            for order_id in sorted({row['order_id'] for row in orders} | {row['order_id'] for row in material_rows}):
                order_product = db.execute(text("select c_product_id from t_ord_base_production_order where c_order_id=:order"), {'order': order_id}).scalar()
                bom_items = db.execute(text("select coalesce(j_bom_data->'items','[]'::jsonb) from t_mst_product_product where c_product_id=:product"), {'product': order_product}).scalar() or []
                details = db.execute(text("""select c_material_id,n_required_quantity,n_available_quantity,n_shortage_quantity,
                    c_material_ready_status,d_expected_arrival_time from t_ord_material_readiness_detail where c_order_id=:order"""), {'order': order_id}).mappings().all()
                detail_dicts = [{'c_material_id': x['c_material_id'], 'n_required_quantity': x['n_required_quantity'],
                    'n_available_quantity': x['n_available_quantity'], 'c_material_ready_status': x['c_material_ready_status']} for x in details]
                status = calculate_material_status(bom_items, detail_dicts)
                summary = db.execute(text("""select max(d_expected_arrival_time) arrival from t_ord_material_readiness_detail where c_order_id=:order"""), {'order': order_id}).mappings().one()
                db.execute(text("""update t_ord_base_production_order set c_material_ready_status=:status,
                    d_expected_arrival_time=:arrival,d_update_time=now() where c_order_id=:order"""),
                    {'order': order_id, 'status': status, 'arrival': summary['arrival']})
            stats['materialReadiness'] = len(material_rows)

            schedule_rows = _rows(root, 'schedule_tasks.csv')
            task_ignored = 0
            for row in schedule_rows:
                version_exists = db.execute(text("select 1 from t_aps_version_schedule_version where c_schedule_version_id=:id"), {'id': row['schedule_version_id']}).scalar()
                order_exists = db.execute(text("select 1 from t_ord_base_production_order where c_order_id=:id"), {'id': row['order_id']}).scalar()
                process_id = row['process_id']
                process_exists = db.execute(text("select 1 from t_ord_route_order_process where c_order_process_id=:id"), {'id': process_id}).scalar()
                if not process_exists:
                    process_id = db.execute(text("select c_order_process_id from t_ord_route_order_process where c_order_id=:order and c_process_id=:process order by n_sequence_no limit 1"), {'order': row['order_id'], 'process': row['process_id']}).scalar()
                    process_exists = bool(process_id)
                if not (version_exists and order_exists and process_exists):
                    raise ValueError(f"schedule_tasks.csv 关联不存在：{row['task_id']}")
                version = db.execute(text("select c_schedule_version_type,c_schedule_status from t_aps_version_schedule_version where c_schedule_version_id=:id"), {'id': row['schedule_version_id']}).mappings().one()
                if version['c_schedule_version_type'] not in ('formal','正式') or version['c_schedule_status'] not in ('formal','正式','adopted'):
                    raise ValueError(f"schedule_tasks.csv 只能导入正式版本：{row['schedule_version_id']}")
                start = _time(row.get('plan_start_time')); end = _time(row.get('plan_end_time'))
                if not start or not end or end <= start:
                    raise ValueError(f"SCHEDULE_TIME_INVALID: {row['task_id']}")
                quantity = float(row.get('plan_quantity') or 0)
                if quantity <= 0:
                    raise ValueError(f"SCHEDULE_QUANTITY_INVALID: {row['task_id']}")
                frozen = str(row.get('frozen','false')).lower() == 'true'
                if frozen and not row.get('freeze_reason'):
                    raise ValueError(f"SCHEDULE_FREEZE_REASON_REQUIRED: {row['task_id']}")
                resource_id = row.get('resource_id') or None
                resource = db.execute(text("select c_workshop_code,c_resource_status,b_enabled,j_capability_data from t_res_base_resource where c_resource_id=:id"), {'id': resource_id}).mappings().first() if resource_id else None
                if resource_id and (not resource or not resource['c_workshop_code'] or not resource['b_enabled'] or resource['c_resource_status'] != 'available'):
                    raise ValueError(f"SCHEDULE_RESOURCE_INVALID: {row['task_id']}")
                if resource_id:
                    overlap = db.execute(text("""select c_task_id from t_aps_task_schedule_task
                        where c_schedule_version_id=:version and c_resource_id=:resource and c_task_id<>:task
                          and d_plan_start_time < :end and d_plan_end_time > :start limit 1"""),
                        {'version': row['schedule_version_id'], 'resource': resource_id, 'task': row['task_id'], 'start': start, 'end': end}).scalar()
                    if overlap:
                        raise ValueError(f"SCHEDULE_RESOURCE_OVERLAP: {row['task_id']}:{overlap}")
                incoming_source = _time(row.get('source_update_time'))
                existing = db.execute(text("select d_source_update_time,c_task_status,b_frozen from t_aps_task_schedule_task where c_task_id=:id"), {'id': row['task_id']}).mappings().first()
                other_formal = db.execute(text("""select t.c_schedule_version_id from t_aps_task_schedule_task t
                    join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
                    where t.c_task_id=:task and v.c_schedule_status='formal' and t.c_schedule_version_id<>:version"""), {'task': row['task_id'], 'version': row['schedule_version_id']}).scalar()
                if other_formal:
                    raise ValueError(f"SCHEDULE_TASK_MULTI_FORMAL_VERSION: {row['task_id']}")
                if existing and ((existing['d_source_update_time'] and (incoming_source is None or incoming_source <= existing['d_source_update_time'])) or existing['b_frozen'] or existing['c_task_status'] in ('dispatched','running','completed')):
                    task_ignored += 1
                    continue
                db.execute(text("""insert into t_aps_task_schedule_task
                    (c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,c_freeze_reason,b_frozen,n_expected_version,d_source_update_time,c_source_batch_id)
                    values(:task,:version,:order,:process,:resource,:start,:end,:quantity,:status,:reason,:frozen,:expected,:source,:batch)
                    on conflict(c_task_id) do update set c_resource_id=excluded.c_resource_id,d_plan_start_time=excluded.d_plan_start_time,
                    d_plan_end_time=excluded.d_plan_end_time,n_plan_quantity=excluded.n_plan_quantity,c_task_status=excluded.c_task_status,
                    c_freeze_reason=excluded.c_freeze_reason,b_frozen=excluded.b_frozen,n_expected_version=excluded.n_expected_version,
                    d_source_update_time=excluded.d_source_update_time,c_source_batch_id=excluded.c_source_batch_id,d_update_time=now()
                    where (t_aps_task_schedule_task.d_source_update_time is null
                       or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_aps_task_schedule_task.d_source_update_time))
                      and not t_aps_task_schedule_task.b_frozen
                      and t_aps_task_schedule_task.c_task_status not in ('dispatched','running','completed')
                      and t_aps_task_schedule_task.c_schedule_version_id = excluded.c_schedule_version_id"""),
                    {'task': row['task_id'], 'version': row['schedule_version_id'], 'order': row['order_id'], 'process': process_id,
                     'resource': resource_id, 'start': start, 'end': end,
                     'quantity': quantity, 'status': row.get('task_status') or 'planned', 'reason': row.get('freeze_reason') or None,
                     'frozen': frozen, 'expected': int(float(row.get('expected_version') or 1)), 'source': incoming_source,
                     'batch': row.get('source_batch_id') or row.get('schedule_batch_id') or row['schedule_version_id']})
            stats['scheduleTasks'] = len(schedule_rows)
            stats['scheduleTasksIgnored'] = task_ignored

            mes_event_rows = _rows(root, 'mes_events.csv')
            for row in mes_event_rows:
                event_id = row.get('event_id') or row.get('idempotency_key')
                task_id = row.get('aps_task_id') or row.get('mes_task_id')
                if not event_id or not task_id:
                    raise ValueError('mes_events.csv 必须提供 event_id 和 aps_task_id/mes_task_id')
                task = db.execute(text("""select c_task_id,c_order_id,c_order_process_id,n_plan_quantity,d_plan_start_time,c_task_status
                    from t_aps_task_schedule_task where c_task_id=:task"""), {'task': task_id}).mappings().first()
                # 若本批没有正式任务表，允许原始 MES 证据归档；一旦任务存在，所有执行事实必须严格关联。
                if task:
                    if row.get('order_id') and row['order_id'] != task['c_order_id']:
                        raise ValueError(f'mes_events.csv 订单与任务不一致：{event_id}')
                    if row.get('process_id') and row['process_id'] != task['c_order_process_id']:
                        raise ValueError(f'mes_events.csv 工序与任务不一致：{event_id}')
                    event_time = _time(row.get('event_time'))
                    if event_time and task['d_plan_start_time'] and event_time < task['d_plan_start_time']:
                        raise ValueError(f'mes_events.csv 报工早于任务开始：{event_id}')
                    qty = float(row.get('report_quantity') or row.get('good_quantity') or 0)
                    if task['n_plan_quantity'] is not None:
                        reported = db.execute(text("select coalesce(sum(n_report_quantity),0) from t_mes_actual_execution where c_task_id=:task"), {'task': task_id}).scalar() or 0
                        if float(reported) + qty > float(task['n_plan_quantity']) + 1e-9:
                            raise ValueError(f'mes_events.csv 报工数量超过计划：{event_id}')
                    good = float(row.get('good_quantity') or 0); scrap = float(row.get('scrap_quantity') or 0)
                    if good + scrap > qty + 1e-9 and qty > 0:
                        raise ValueError(f'mes_events.csv 良品/废品数量不一致：{event_id}')
                    if row.get('event_type') in ('completed','complete'):
                        done = db.execute(text("select 1 from t_mes_actual_execution where c_task_id=:task and c_event_type in ('completed','complete') limit 1"), {'task': task_id}).scalar()
                        if done:
                            raise ValueError(f'mes_events.csv 重复完成事件：{event_id}')
                    if task['c_task_status'] == 'completed' and row.get('event_type') not in ('completed','complete'):
                        raise ValueError(f'mes_events.csv 已完成任务不可继续报工：{event_id}')
                db.execute(text("""insert into t_mes_actual_execution
                    (c_event_id,c_task_id,c_order_id,c_order_process_id,c_event_type,n_report_quantity,d_event_time,c_equipment_status,j_event_data,c_idempotency_key)
                    values(:event,:task,:order,:process,:type,:quantity,:time,:equipment,cast(:payload as jsonb),:key)
                    on conflict(c_idempotency_key) do nothing"""),
                    {'event': event_id, 'task': task_id, 'order': row.get('order_id') or None, 'process': row.get('process_id') or None,
                     'type': row.get('event_type') or 'report', 'quantity': float(row.get('report_quantity') or row.get('good_quantity') or 0),
                     'time': _time(row.get('event_time')), 'equipment': row.get('equipment_status') or None,
                     'payload': json.dumps(row, ensure_ascii=False), 'key': row.get('idempotency_key') or event_id})
            stats['mesEvents'] = len(mes_event_rows)

            # 计划冻结、MES 任务/事件/回执/状态查询和设备事件没有一个可安全
            # 猜测的统一业务外键，先进入带哈希基线表；正式接口联试时再按双方
            # 确认的字段映射写入执行事实表，避免导入器静默丢失现场证据。
            baseline_specs = {
                'schedule_tasks.csv': 'task_id', 'mes_tasks.csv': 'mes_task_id',
                'mes_events.csv': 'event_id', 'mes_receipts.csv': 'idempotency_key',
                'mes_device_events.csv': 'event_id', 'mes_status_queries.csv': 'query_id',
            }
            for filename, key_field in baseline_specs.items():
                rows = _rows(root, filename)
                for index, row in enumerate(rows):
                    key = str(row.get(key_field) or row.get('task_id') or f'row-{index + 1}')
                    db.execute(text("""insert into t_int_production_baseline_row
                        (c_source_file,c_source_key,j_payload,d_source_update_time)
                        values(:file,:key,cast(:payload as jsonb),:source)
                        on conflict(c_source_file,c_source_key) do update set j_payload=excluded.j_payload,
                        d_source_update_time=excluded.d_source_update_time,d_update_time=now()
                        where t_int_production_baseline_row.d_source_update_time is null
                           or (excluded.d_source_update_time is not null and excluded.d_source_update_time > t_int_production_baseline_row.d_source_update_time)"""),
                        {'file': filename, 'key': key, 'payload': json.dumps(row, ensure_ascii=False),
                         'source': _time(row.get('source_update_time') or row.get('event_time') or row.get('receipt_time') or row.get('query_time'))})
                stats[filename.replace('.csv','')] = len(rows)
            # 将已经具备明确字段映射的 MES 证据同步到执行状态机；未知字段仍保留在基线表，
            # 但不会静默伪造成功状态。
            receipt_updates = 0
            for row in _rows(root, 'mes_receipts.csv'):
                task_id = row.get('task_id'); raw = str(row.get('status') or '').lower()
                if not task_id:
                    continue
                mapped = 'success' if raw in ('success','accepted','received','已接收') else ('pending' if raw in ('pending','unknown','timeout','未确认') else 'failed')
                result = db.execute(text("""update t_int_mes_dispatch_task set c_status=:status,c_last_error=:reason,
                    d_confirmed_time=case when :confirmed then now() else d_confirmed_time end,d_update_time=now()
                    where c_task_id=:task"""), {'status': mapped, 'reason': row.get('reason'), 'confirmed': mapped == 'success', 'task': task_id})
                receipt_updates += result.rowcount
            stats['mesReceiptStateUpdates'] = receipt_updates
            query_updates = 0
            for row in _rows(root, 'mes_status_queries.csv'):
                batch_id = row.get('batch_id'); query_status = str(row.get('query_status') or row.get('mes_status') or '').lower()
                if not batch_id:
                    continue
                mapped = 'success' if query_status in ('success','accepted','received','已接收') else ('failed' if query_status in ('failed','rejected','拒绝') else 'pending')
                result = db.execute(text("""update t_int_mes_compensation_task set c_status=:status,c_reason=:reason,
                    d_update_time=now() where c_batch_id=:batch and c_status not in ('closed','success')"""), {'status': mapped, 'reason': row.get('reason'), 'batch': batch_id})
                query_updates += result.rowcount
                if row.get('task_id'):
                    db.execute(text("""update t_int_mes_dispatch_task set c_status=:status,c_last_error=:reason,
                        d_confirmed_time=case when :confirmed then now() else d_confirmed_time end,d_update_time=now()
                        where c_task_id=:task and c_status not in ('success','closed')"""),
                        {'status': mapped, 'reason': row.get('reason'), 'confirmed': mapped == 'success', 'task': row['task_id']})
            stats['mesStatusQueryUpdates'] = query_updates
            db.commit()
        except Exception:
            db.rollback()
            raise
    return {'valid': True, 'files': validation['files'], 'rowCounts': validation['rowCounts'], 'imported': stats}


def main():
    parser = argparse.ArgumentParser(); parser.add_argument('directory'); parser.add_argument('--report', default='production_dataset_import.json')
    args = parser.parse_args(); result = import_dataset(args.directory)
    Path(args.report).write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


if __name__ == '__main__':
    main()
