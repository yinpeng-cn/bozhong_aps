#!/usr/bin/env python3
"""Build a deterministic preflight or CP-SAT replay from a production package.

The default mode is side-effect-free preflight.  ``--solve`` keeps the same
CSV-derived task selection but calls the unified CP-SAT solver against the
already imported isolated database, without creating a schedule version.
"""
from __future__ import annotations
import argparse, csv, json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
try:
    from .validate_production_dataset import validate_dataset
except ImportError:  # direct CLI execution from backend/tools
    from validate_production_dataset import validate_dataset

def rows(root, name):
    with (Path(root)/name).open(newline='', encoding='utf-8-sig') as fh:
        return list(csv.DictReader(fh))


def _build_solver_snapshot(root, report, *, baseline_id):
    """Build the common planning snapshot used by the real replay mode.

    The package is expected to have been imported into the isolated APS
    database before ``--solve`` is used.  CSV values still provide the exact
    order/route/task selection, while the solver reads calendars, shutdowns,
    tooling and current resource facts from that same database snapshot.
    """
    from app.scheduling.snapshot_builder import build_planning_snapshot

    root = Path(root)
    orders = rows(root, 'orders.csv')
    routes = rows(root, 'routes.csv')
    processes = rows(root, 'processes.csv')
    capabilities = rows(root, 'resource_capabilities.csv')
    resources = rows(root, 'resources.csv')
    route_by_product = {}
    for route in routes:
        if route.get('route_status') == 'active':
            route_by_product.setdefault(route.get('product_id'), route)
    process_by_route = {}
    for process in processes:
        process_by_route.setdefault(process.get('route_id'), []).append(process)
    capability_map = {}
    for item in capabilities:
        capability_map.setdefault((item.get('process_code'), item.get('product_id') or ''), set()).add(item.get('resource_id'))

    tasks = []
    for order in orders:
        if (report.get('orders_by_id') or {}).get(order.get('order_id'), {}).get('replayStatus') != 'ready':
            continue
        route = route_by_product.get(order.get('product_id'))
        if not route:
            continue
        for process in sorted(process_by_route.get(route.get('route_id'), []), key=lambda item: int(item.get('sequence_no') or 0)):
            candidates = sorted(capability_map.get((process.get('process_code'), order.get('product_id')), set())
                                or capability_map.get((process.get('process_code'), ''), set()))
            constraints = {
                'resourceCodes': candidates,
                'predecessorCodes': _json_value(process.get('predecessor_codes'), []),
            }
            for key, field in (
                ('changeoverMinutes', 'changeover_minutes'),
                ('setupMinutes', 'setup_minutes'),
                ('changeMoldMinutes', 'change_mold_minutes'),
                ('trialMinutes', 'trial_minutes'),
                ('cleaningMinutes', 'cleaning_minutes'),
                ('lineClearMinutes', 'line_clear_minutes'),
            ):
                if process.get(field):
                    constraints[key] = float(process[field])
            tasks.append({
                'task_id': f"{order['order_id']}:{process['process_id']}",
                'order_id': order['order_id'],
                'process_id': process['process_id'],
                'product_id': order['product_id'],
                'quantity': float(order.get('quantity') or 0),
                'remaining_quantity': float(order.get('quantity') or 0),
                'duration_minutes': int(float(process.get('standard_duration') or 0)),
                'due_time': order.get('due_time') or None,
                'resource_candidates': tuple(candidates),
                'constraints': constraints,
                'metadata': {
                    'sequence': int(process.get('sequence_no') or 0),
                    'customer_grade': order.get('customer_grade') or 'C',
                    'urgent': str(order.get('urgent') or '').lower() in {'true', '1', 'yes', 'y'},
                    'constraints': constraints,
                },
            })

    resource_rows = [
        {
            'c_resource_id': item.get('resource_id'),
            'c_resource_code': item.get('resource_code') or item.get('resource_id'),
            'c_workshop_code': item.get('workshop_code'),
            'c_timezone': item.get('timezone') or 'Asia/Shanghai',
            'c_resource_status': item.get('resource_status') or 'available',
            'b_enabled': str(item.get('enabled') or '').lower() not in {'false', '0', 'no'},
        }
        for item in resources
    ]
    return build_planning_snapshot(
        data_baseline_id=baseline_id,
        rule_version_id='rule-default',
        tasks=tasks,
        resources=resource_rows,
        allow_empty=not tasks,
    )


def _json_value(value, default):
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return [item.strip() for item in str(value).split('|') if item.strip()]


def _number(row, *fields):
    for field in fields:
        value = row.get(field)
        if value not in (None, ''):
            return float(value)
    return 0.0


def _status_counts(items, field):
    counts = Counter(str(row.get(field) or 'unknown').lower() for row in items)
    return dict(sorted(counts.items()))


def _execution_baseline(root):
    """Summarize execution facts and reject contradictions before CP-SAT.

    The CSV package can contain a formal task baseline and MES facts that are
    not yet mapped to the local database.  This check therefore uses only
    stable task identifiers and quantities, while preserving every raw row in
    the imported baseline table.  It prevents a replay from claiming success
    when MES quantities exceed the plan or when a receipt/query references an
    unknown task.
    """
    root = Path(root)
    schedule = rows(root, 'schedule_tasks.csv')
    mes_tasks = rows(root, 'mes_tasks.csv')
    events = rows(root, 'mes_events.csv')
    receipts = rows(root, 'mes_receipts.csv')
    queries = rows(root, 'mes_status_queries.csv')
    device_events = rows(root, 'mes_device_events.csv')

    known_tasks = set()
    planned_by_task = {}
    for row in schedule:
        task_id = str(row.get('task_id') or '')
        if task_id:
            known_tasks.add(task_id)
            planned_by_task[task_id] = _number(row, 'plan_quantity')
    for row in mes_tasks:
        for field in ('mes_task_id', 'aps_task_id'):
            task_id = str(row.get(field) or '')
            if task_id:
                known_tasks.add(task_id)
                planned_by_task.setdefault(task_id, _number(row, 'planned_quantity'))

    event_quantities = defaultdict(float)
    good_quantities = defaultdict(float)
    scrap_quantities = defaultdict(float)
    event_keys = []
    unknown_event_tasks = []
    quantity_errors = []
    for row in events:
        task_id = str(row.get('aps_task_id') or row.get('mes_task_id') or '')
        if task_id:
            if known_tasks and task_id not in known_tasks:
                unknown_event_tasks.append(task_id)
            reported = _number(row, 'report_quantity', 'good_quantity')
            good = _number(row, 'good_quantity')
            scrap = _number(row, 'scrap_quantity')
            event_quantities[task_id] += reported
            good_quantities[task_id] += good
            scrap_quantities[task_id] += scrap
            planned = planned_by_task.get(task_id)
            if planned is not None and event_quantities[task_id] > planned + 1e-9:
                quantity_errors.append({
                    'code': 'MES_REPLAY_QUANTITY_EXCEEDS_PLAN',
                    'taskId': task_id,
                    'reportedQuantity': event_quantities[task_id],
                    'plannedQuantity': planned,
                })
            if good + scrap > reported + 1e-9 and reported > 0:
                quantity_errors.append({
                    'code': 'MES_REPLAY_GOOD_SCRAP_EXCEEDS_REPORT',
                    'taskId': task_id,
                    'goodQuantity': good,
                    'scrapQuantity': scrap,
                    'reportedQuantity': reported,
                })
        event_keys.append(str(row.get('idempotency_key') or row.get('event_id') or ''))

    unknown_receipt_tasks = sorted({
        str(row.get('task_id') or '') for row in receipts
        if row.get('task_id') and known_tasks and str(row.get('task_id')) not in known_tasks
    })
    unknown_query_tasks = sorted({
        str(row.get('task_id') or '') for row in queries
        if row.get('task_id') and known_tasks and str(row.get('task_id')) not in known_tasks
    })
    duplicate_event_keys = sorted(key for key, count in Counter(event_keys).items() if key and count > 1)
    errors = quantity_errors[:]
    if unknown_event_tasks:
        errors.append({'code': 'MES_REPLAY_UNKNOWN_EVENT_TASK', 'taskIds': sorted(set(unknown_event_tasks))})
    if unknown_receipt_tasks:
        errors.append({'code': 'MES_REPLAY_UNKNOWN_RECEIPT_TASK', 'taskIds': unknown_receipt_tasks})
    if unknown_query_tasks:
        errors.append({'code': 'MES_REPLAY_UNKNOWN_QUERY_TASK', 'taskIds': unknown_query_tasks})
    if duplicate_event_keys:
        errors.append({'code': 'MES_REPLAY_DUPLICATE_EVENT', 'keys': duplicate_event_keys})

    task_results = []
    for task_id in sorted(known_tasks):
        planned = planned_by_task.get(task_id)
        actual = event_quantities.get(task_id, _number(next((row for row in mes_tasks if task_id in {row.get('mes_task_id'), row.get('aps_task_id')}), {}), 'actual_quantity'))
        task_results.append({
            'taskId': task_id,
            'plannedQuantity': planned,
            'reportedQuantity': actual,
            'remainingQuantity': max(0.0, (planned - actual) if planned is not None else 0.0),
            'fixed': any(str(row.get('task_id') or '') == task_id and (
                str(row.get('frozen', '')).lower() in {'true', '1', 'yes'} or
                str(row.get('task_status') or '').lower() in {'running', 'dispatched', 'completed'}
            ) for row in schedule),
        })

    checks = [
        {'name': 'event_quantities_do_not_exceed_plan', 'passed': not any(item['code'] == 'MES_REPLAY_QUANTITY_EXCEEDS_PLAN' for item in errors)},
        {'name': 'good_plus_scrap_does_not_exceed_report', 'passed': not any(item['code'] == 'MES_REPLAY_GOOD_SCRAP_EXCEEDS_REPORT' for item in errors)},
        {'name': 'event_task_references_are_known', 'passed': not unknown_event_tasks},
        {'name': 'receipt_task_references_are_known', 'passed': not unknown_receipt_tasks},
        {'name': 'status_query_task_references_are_known', 'passed': not unknown_query_tasks},
        {'name': 'event_idempotency_keys_are_unique', 'passed': not duplicate_event_keys},
    ]
    return {
        'consistent': not errors,
        'errors': errors,
        'checks': checks,
        'scheduleTasks': {
            'count': len(schedule),
            'frozenCount': sum(str(row.get('frozen', '')).lower() in {'true', '1', 'yes'} for row in schedule),
            'statusCounts': _status_counts(schedule, 'task_status'),
            'plannedQuantity': sum(_number(row, 'plan_quantity') for row in schedule),
        },
        'mesTasks': {
            'count': len(mes_tasks),
            'statusCounts': _status_counts(mes_tasks, 'status'),
            'plannedQuantity': sum(_number(row, 'planned_quantity') for row in mes_tasks),
            'actualQuantity': sum(_number(row, 'actual_quantity') for row in mes_tasks),
        },
        'mesEvents': {
            'count': len(events),
            'eventTypeCounts': _status_counts(events, 'event_type'),
            'reportedQuantity': sum(event_quantities.values()),
            'goodQuantity': sum(good_quantities.values()),
            'scrapQuantity': sum(scrap_quantities.values()),
            'duplicateKeys': duplicate_event_keys,
        },
        'mesReceipts': {'count': len(receipts), 'statusCounts': _status_counts(receipts, 'status')},
        'mesStatusQueries': {'count': len(queries), 'statusCounts': _status_counts(queries, 'query_status'), 'timeoutCount': sum(str(row.get('timeout', '')).lower() in {'true', '1', 'yes'} for row in queries)},
        'mesDeviceEvents': {'count': len(device_events), 'eventTypeCounts': _status_counts(device_events, 'event_type')},
        'tasks': task_results,
    }

def replay(root, *, solve=False, baseline_id=None):
    root=Path(root); validation=validate_dataset(root)
    if not validation['valid']:
        return {'valid':False,'validation':validation,'orders':[]}
    products={r['product_id']:r for r in rows(root,'products.csv')}
    customers={r['customer_id']:r for r in rows(root,'customers.csv')}
    routes={r['route_id']:r for r in rows(root,'routes.csv')}
    processes=rows(root,'processes.csv'); resources=rows(root,'resources.csv'); caps=rows(root,'resource_capabilities.csv')
    cap_by_process={}
    for cap in caps:
        cap_by_process.setdefault((cap['process_code'],cap.get('product_id','')),set()).add(cap['resource_id'])
    process_by_route={}
    for process in processes: process_by_route.setdefault(process['route_id'],[]).append(process)
    readiness={r['order_id']:r for r in rows(root,'material_readiness.csv')}
    result=[]
    for order in rows(root,'orders.csv'):
        route=next((r for r in routes.values() if r['product_id']==order['product_id'] and r['route_status']=='active'),None)
        steps=sorted(process_by_route.get(route['route_id'],[]) if route else [], key=lambda x:int(x['sequence_no'] or 0))
        candidate_counts=[]; missing=[]
        for step in steps:
            ids=cap_by_process.get((step['process_code'],order['product_id'])) or cap_by_process.get((step['process_code'],''),set())
            candidate_counts.append(len(ids))
            if not ids: missing.append(step['process_code'])
        material=readiness.get(order['order_id'],{}).get('material_ready_status') or order.get('material_ready_status')
        total_minutes=sum(float(s['standard_duration']) for s in steps if s.get('standard_duration'))
        result.append({'orderId':order['order_id'],'customerKnown':order['customer_id'] in customers,'productKnown':order['product_id'] in products,'routeId':route['route_id'] if route else None,'processCount':len(steps),'standardMinutes':total_minutes,'candidateResourceCounts':candidate_counts,'missingProcessCodes':missing,'materialStatus':material,'replayStatus':'blocked' if not route or missing else ('conditional' if material not in ('READY','齐套','已齐套') else 'ready')})
    report = {
        'valid': True,
        'validation': validation,
        'orderCount': len(result),
        'orders': result,
        'orders_by_id': {item['orderId']: item for item in result},
        'summary': {
            'ready': sum(x['replayStatus'] == 'ready' for x in result),
            'conditional': sum(x['replayStatus'] == 'conditional' for x in result),
            'blocked': sum(x['replayStatus'] == 'blocked' for x in result),
        },
    }
    report['execution'] = _execution_baseline(root)
    if solve:
        from app.db.session import SessionLocal
        from app.scheduling.unified_model import UnifiedCPSATSolver
        from app.scheduling.planning_models import scenario_policy

        if not report['execution']['consistent']:
            report['solver'] = {
                'status': 'blocked_by_execution_integrity',
                'solverStatus': 'blocked_by_execution_integrity',
                'taskCount': 0,
                'tasks': [],
                'conflicts': report['execution']['errors'],
            }
            report.pop('orders_by_id', None)
            return report
        started = datetime.now(timezone.utc)
        snapshot = _build_solver_snapshot(
            root,
            report,
            baseline_id=baseline_id or f"csv:{root.resolve()}",
        )
        with SessionLocal() as db:
            horizon = max(1440, sum(task.duration_minutes for task in snapshot.tasks) * 4)
            solved = UnifiedCPSATSolver(db, started, horizon).solve(snapshot, scenario_policy('primary'))
        report['solver'] = {
            'snapshotId': snapshot.snapshot_id,
            'status': solved.status,
            'solverStatus': solved.solver_status,
            'taskCount': len(solved.tasks),
            'tasks': solved.tasks,
            'conflicts': solved.conflicts,
            'objectiveValue': solved.objective_value,
            'durationMs': solved.duration_ms,
        }
        report.pop('orders_by_id', None)
    else:
        report.pop('orders_by_id', None)
    return report

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('directory')
    parser.add_argument('--report',default='production_replay_report.json')
    parser.add_argument('--solve',action='store_true',help='在已导入隔离数据库的前提下调用统一 CP-SAT')
    parser.add_argument('--baseline-id',default=None)
    args=parser.parse_args()
    report=replay(args.directory, solve=args.solve, baseline_id=args.baseline_id)
    Path(args.report).write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False,indent=2,default=str))
    solver_status = report.get('solver', {}).get('status') if args.solve else None
    replay_valid = report['valid'] and report.get('execution', {}).get('consistent', True)
    raise SystemExit(0 if replay_valid and (not args.solve or solver_status in {'optimal','feasible'}) else 2)
if __name__=='__main__': main()
