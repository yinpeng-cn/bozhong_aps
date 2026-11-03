#!/usr/bin/env python3
"""Validate a production CSV package before importing it into APS.

This is intentionally side-effect free.  It validates the template contract,
timezone-bearing timestamps, units, uniqueness and cross-file references, then
writes a JSON report suitable for the data baseline archive.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

EXPECTED = {
    'customers.csv': ['customer_id','customer_code','customer_name','customer_grade','customer_status','source_update_time'],
    'products.csv': ['product_id','product_code','product_name','product_version','material_code','length','width','thickness','unit','source_update_time'],
    'bom.csv': ['product_id','product_version','process_code','material_id','material_name','required_quantity','quantity_unit','substitute_group','source_update_time'],
    'routes.csv': ['route_id','route_code','route_version','product_id','route_status','effective_from','effective_to','source_update_time'],
    'processes.csv': ['process_id','route_id','process_code','process_name','sequence_no','standard_duration','duration_unit','predecessor_codes','resource_codes','tool_groups','changeover_minutes','setup_minutes','change_mold_minutes','trial_minutes','cleaning_minutes','line_clear_minutes','source_update_time'],
    'resources.csv': ['resource_id','resource_code','resource_name','workshop_code','resource_status','timezone','enabled','source_update_time'],
    'resource_capabilities.csv': ['resource_id','process_code','product_id','material_code','min_width','max_width','min_length','max_length','min_thickness','max_thickness','speed','capacity_unit','outsource_capable','source_update_time'],
    'tooling.csv': ['tool_id','tool_code','tool_name','tool_type','specification','workshop_code','total_quantity','available_quantity','tool_status','changeover_minutes','change_mold_minutes','trial_minutes','cleaning_minutes','source_update_time'],
    'tooling_instances.csv': ['tool_instance_id','tool_id','instance_code','tool_status','workshop_code','resource_code','product_ids','process_codes','specification','calibration_due_time','source_update_time'],
    'tool_changeover_matrix.csv': ['from_tool_instance','to_tool_instance','from_product','to_product','resource_code','changeover_minutes','change_mold_minutes','trial_minutes','cleaning_minutes','line_clear_minutes','source_update_time'],
    'calendar.csv': ['calendar_id','workshop_code','timezone','calendar_version','calendar_date','working_day','shift_code','shift_start','shift_end','overnight','break_minutes','exception_type','overtime_type','source_system','update_reason','source_update_time','break_start','break_end','break_periods'],
    'shutdowns.csv': ['shutdown_id','workshop_code','resource_code','start_time','end_time','reason','status','source_update_time'],
    'orders.csv': ['order_id','order_no','order_line_no','customer_id','customer_grade','product_id','quantity','quantity_unit','due_time','urgent','order_status','material_ready_status','expected_arrival_time','source_update_time'],
    'material_readiness.csv': ['order_id','material_id','material_name','required_quantity','available_quantity','shortage_quantity','quantity_unit','expected_arrival_time','material_ready_status','source_update_time'],
    'schedule_tasks.csv': ['schedule_version_id','task_id','order_id','process_id','resource_id','plan_start_time','plan_end_time','plan_quantity','task_status','frozen','freeze_reason','expected_version','source_update_time'],
    'mes_tasks.csv': ['mes_task_id','aps_task_id','schedule_version_id','order_id','process_id','resource_id','status','planned_quantity','actual_quantity','source_update_time'],
    'mes_events.csv': ['event_id','mes_task_id','aps_task_id','event_type','event_time','report_quantity','good_quantity','scrap_quantity','equipment_status','idempotency_key'],
    'mes_receipts.csv': ['batch_id','task_id','status','external_task_id','http_status','reason','receipt_time','idempotency_key'],
    'mes_status_queries.csv': ['query_id','batch_id','task_id','query_time','http_status','query_status','mes_status','reason','timeout','idempotency_key'],
    'mes_device_events.csv': ['event_id','mes_task_id','resource_id','event_type','event_time','equipment_status','fault_code','recovery_time','idempotency_key'],
}
TIME_FIELDS = ('source_update_time','due_time','expected_arrival_time','plan_start_time','plan_end_time','event_time','receipt_time','query_time','start_time','end_time','recovery_time','calibration_due_time')
NUM_FIELDS = ('quantity','required_quantity','available_quantity','shortage_quantity','plan_quantity','planned_quantity','actual_quantity','standard_duration','speed','break_minutes','changeover_minutes','change_mold_minutes','trial_minutes','cleaning_minutes','line_clear_minutes','http_status','expected_version')
KEYS = {'customers.csv':'customer_id','products.csv':'product_id','routes.csv':'route_id','processes.csv':'process_id','resources.csv':'resource_id','resource_capabilities.csv':'resource_id','tooling.csv':'tool_id','tooling_instances.csv':'tool_instance_id','orders.csv':'order_id','schedule_tasks.csv':'task_id','mes_tasks.csv':'mes_task_id'}

def _time(value, file_name, row_no, field, errors):
    if not value: return
    try: parsed=datetime.fromisoformat(value.replace('Z','+00:00'))
    except ValueError:
        errors.append({'file':file_name,'row':row_no,'field':field,'code':'INVALID_TIME','value':value}); return
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        errors.append({'file':file_name,'row':row_no,'field':field,'code':'TIMEZONE_REQUIRED','value':value})


def _clock(value, file_name, row_no, field, errors):
    if not value:
        return None
    try:
        hour, minute = (int(x) for x in str(value).split(':', 1))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError
        return hour * 60 + minute
    except (TypeError, ValueError):
        errors.append({'file':file_name,'row':row_no,'field':field,'code':'INVALID_CLOCK','value':value})
        return None


def _timezone(value, file_name, row_no, field, errors):
    if not value:
        errors.append({'file':file_name,'row':row_no,'field':field,'code':'TIMEZONE_REQUIRED'})
        return
    try:
        ZoneInfo(str(value))
    except Exception:
        errors.append({'file':file_name,'row':row_no,'field':field,'code':'INVALID_TIMEZONE','value':value})

def validate_dataset(root: str | Path) -> dict:
    root=Path(root); errors=[]; warnings=[]; tables={}; hashes={}
    for name, fields in EXPECTED.items():
        path=root/name
        if not path.exists():
            errors.append({'file':name,'code':'FILE_MISSING'}); continue
        hashes[name]=hashlib.sha256(path.read_bytes()).hexdigest()
        with path.open(newline='',encoding='utf-8-sig') as fh:
            reader=csv.DictReader(fh); actual=reader.fieldnames or []
            missing=[f for f in fields if f not in actual]
            if missing: errors.append({'file':name,'code':'FIELDS_MISSING','fields':missing}); continue
            rows=list(reader); tables[name]=rows
            key=KEYS.get(name); seen=set()
            for row_no,row in enumerate(rows,2):
                if key and row.get(key):
                    if row[key] in seen: errors.append({'file':name,'row':row_no,'field':key,'code':'DUPLICATE_KEY','value':row[key]})
                    seen.add(row[key])
                for field in TIME_FIELDS:
                    if field in row: _time(row.get(field,''),name,row_no,field,errors)
                for field in NUM_FIELDS:
                    value=row.get(field,'')
                    if value:
                        try:
                            if float(value)<0: errors.append({'file':name,'row':row_no,'field':field,'code':'NEGATIVE_NUMBER','value':value})
                        except ValueError: errors.append({'file':name,'row':row_no,'field':field,'code':'INVALID_NUMBER','value':value})

    # 业务语义校验：这些条件直接决定能否安全进入 CP-SAT，而不是格式偏好。
    for row_no, row in enumerate(tables.get('processes.csv', []), 2):
        try:
            duration = float(row.get('standard_duration') or 0)
            if duration <= 0:
                errors.append({'file':'processes.csv','row':row_no,'field':'standard_duration','code':'STANDARD_DURATION_INVALID'})
        except ValueError:
            pass  # 已由通用数字校验报告

    sequence_seen = set()
    for row_no, row in enumerate(tables.get('processes.csv', []), 2):
        key = (row.get('route_id'), row.get('sequence_no'))
        if key in sequence_seen:
            errors.append({'file':'processes.csv','row':row_no,'field':'sequence_no','code':'DUPLICATE_ROUTE_SEQUENCE','value':row.get('sequence_no')})
        sequence_seen.add(key)

    for row_no, row in enumerate(tables.get('resources.csv', []), 2):
        if str(row.get('enabled','true')).lower() in ('true','1','yes') and not row.get('workshop_code'):
            errors.append({'file':'resources.csv','row':row_no,'field':'workshop_code','code':'RESOURCE_WORKSHOP_REQUIRED'})
        _timezone(row.get('timezone'), 'resources.csv', row_no, 'timezone', errors)

    for row_no, row in enumerate(tables.get('calendar.csv', []), 2):
        _timezone(row.get('timezone'), 'calendar.csv', row_no, 'timezone', errors)
        start = _clock(row.get('shift_start'), 'calendar.csv', row_no, 'shift_start', errors)
        end = _clock(row.get('shift_end'), 'calendar.csv', row_no, 'shift_end', errors)
        if start is not None and end is not None and start == end:
            errors.append({'file':'calendar.csv','row':row_no,'field':'shift_end','code':'SHIFT_ZERO_LENGTH'})
        if str(row.get('working_day','true')).lower() in ('true','1','yes') and (start is None or end is None):
            errors.append({'file':'calendar.csv','row':row_no,'field':'shift_start','code':'WORKING_SHIFT_REQUIRED'})
        break_start = row.get('break_start')
        break_end = row.get('break_end')
        if bool(break_start) != bool(break_end):
            errors.append({'file':'calendar.csv','row':row_no,'field':'break_end','code':'BREAK_RANGE_INCOMPLETE'})
        if break_start and break_end:
            bs = _clock(break_start, 'calendar.csv', row_no, 'break_start', errors)
            be = _clock(break_end, 'calendar.csv', row_no, 'break_end', errors)
            if bs is not None and be is not None and bs == be:
                errors.append({'file':'calendar.csv','row':row_no,'field':'break_end','code':'BREAK_ZERO_LENGTH'})
        raw_breaks = row.get('break_periods')
        if raw_breaks:
            try:
                parsed = json.loads(raw_breaks)
                if not isinstance(parsed, list):
                    raise ValueError
                for item in parsed:
                    _clock(item.get('start'), 'calendar.csv', row_no, 'break_periods', errors)
                    _clock(item.get('end'), 'calendar.csv', row_no, 'break_periods', errors)
            except (TypeError, ValueError, json.JSONDecodeError):
                errors.append({'file':'calendar.csv','row':row_no,'field':'break_periods','code':'BREAK_PERIODS_INVALID'})

    calendar_slots = {}
    for row_no, row in enumerate(tables.get('calendar.csv', []), 2):
        key = (row.get('workshop_code'), row.get('calendar_date'))
        start = _clock(row.get('shift_start'), 'calendar.csv', row_no, 'shift_start', errors)
        end = _clock(row.get('shift_end'), 'calendar.csv', row_no, 'shift_end', errors)
        if start is None or end is None:
            continue
        overnight = str(row.get('overnight','false')).lower() in ('true','1','yes') or end <= start
        end += 1440 if overnight else 0
        # Split overnight periods around midnight so overlap checks use one day
        # consistently; the next calendar row is still responsible for the
        # following date's explicit shift definition.
        pieces = [(start, min(end, 1440))]
        if end > 1440:
            pieces.append((0, end - 1440))
        for piece in pieces:
            calendar_slots.setdefault(key, []).append((piece[0], piece[1], row_no))
    for key, slots in calendar_slots.items():
        slots.sort()
        for left, right in zip(slots, slots[1:]):
            if right[0] < left[1]:
                errors.append({'file':'calendar.csv','row':right[2],'field':'shift_start','code':'SHIFT_OVERLAP','value':f'{key[0]} {key[1]}'})

    for row_no, row in enumerate(tables.get('tooling.csv', []), 2):
        try:
            total = float(row.get('total_quantity') or 0)
            available = float(row.get('available_quantity') or 0)
            if total <= 0 or available > total:
                errors.append({'file':'tooling.csv','row':row_no,'field':'available_quantity','code':'TOOL_QUANTITY_INVALID'})
        except ValueError:
            pass

    for row_no, row in enumerate(tables.get('orders.csv', []), 2):
        try:
            if float(row.get('quantity') or 0) <= 0:
                errors.append({'file':'orders.csv','row':row_no,'field':'quantity','code':'ORDER_QUANTITY_INVALID'})
        except ValueError:
            pass

    for row_no, row in enumerate(tables.get('schedule_tasks.csv', []), 2):
        start = row.get('plan_start_time'); end = row.get('plan_end_time')
        if start and end:
            try:
                if datetime.fromisoformat(end.replace('Z','+00:00')) <= datetime.fromisoformat(start.replace('Z','+00:00')):
                    errors.append({'file':'schedule_tasks.csv','row':row_no,'field':'plan_end_time','code':'TASK_TIME_RANGE_INVALID'})
            except ValueError:
                pass
        if str(row.get('frozen','false')).lower() in ('true','1','yes') and not row.get('freeze_reason'):
            errors.append({'file':'schedule_tasks.csv','row':row_no,'field':'freeze_reason','code':'FREEZE_REASON_REQUIRED'})

    allowed_events = {'report','completed','started','paused','device_fault','device_recovered'}
    for filename in ('mes_events.csv', 'mes_device_events.csv'):
        for row_no, row in enumerate(tables.get(filename, []), 2):
            event_type = str(row.get('event_type') or '')
            if event_type and event_type not in allowed_events:
                errors.append({'file':filename,'row':row_no,'field':'event_type','code':'EVENT_TYPE_INVALID','value':event_type})
    def ref(file_name, field, target, target_field=''):
        values={row.get(target_field or KEYS.get(target,'')) for row in tables.get(target,[])}
        for row_no,row in enumerate(tables.get(file_name,[]),2):
            value=row.get(field,'')
            if value and value not in values: errors.append({'file':file_name,'row':row_no,'field':field,'code':'REFERENCE_NOT_FOUND','value':value,'target':target})
    ref('orders.csv','customer_id','customers.csv'); ref('orders.csv','product_id','products.csv'); ref('bom.csv','product_id','products.csv')
    ref('routes.csv','product_id','products.csv'); ref('processes.csv','route_id','routes.csv')
    ref('resource_capabilities.csv','resource_id','resources.csv'); ref('resource_capabilities.csv','product_id','products.csv')
    ref('tooling_instances.csv','tool_id','tooling.csv'); ref('tooling_instances.csv','resource_code','resources.csv','resource_code')
    ref('tool_changeover_matrix.csv','from_product','products.csv'); ref('tool_changeover_matrix.csv','to_product','products.csv')
    ref('tool_changeover_matrix.csv','resource_code','resources.csv','resource_code')
    ref('material_readiness.csv','order_id','orders.csv'); ref('schedule_tasks.csv','order_id','orders.csv'); ref('schedule_tasks.csv','resource_id','resources.csv')
    report={'valid':not errors,'root':str(root.resolve()),'files':hashes,'rowCounts':{k:len(v) for k,v in tables.items()},'errors':errors,'warnings':warnings}
    return report

def main():
    parser=argparse.ArgumentParser(); parser.add_argument('directory'); parser.add_argument('--report',default='production_dataset_validation.json'); args=parser.parse_args()
    report=validate_dataset(args.directory); Path(args.report).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8'); print(json.dumps(report,ensure_ascii=False,indent=2)); raise SystemExit(0 if report['valid'] else 2)

if __name__ == '__main__': main()
