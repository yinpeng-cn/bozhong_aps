"""Compare a candidate with the formal plan and execution facts it used."""
import json
from fastapi import Depends, HTTPException
from sqlalchemy import text
from app.db.session import get_db

# A single SQL statement reads all components from one PostgreSQL snapshot.
# Candidate inserts and their transient order status ('scheduling') are excluded.
BASELINE_SQL = '''select jsonb_build_object(
    'formal', (select coalesce(jsonb_agg(to_jsonb(v) order by v.c_schedule_version_id),'[]'::jsonb)
        from (select c_schedule_version_id,n_expected_version from t_aps_version_schedule_version
              where c_schedule_status='formal') v),
    'tasks', (select md5(coalesce(jsonb_agg(to_jsonb(t) order by t.c_task_id)::text,'[]'))
        from t_aps_task_schedule_task t join t_aps_version_schedule_version v
          on v.c_schedule_version_id=t.c_schedule_version_id where v.c_schedule_status='formal'),
    'outsourcing', (select md5(jsonb_agg(to_jsonb(x) order by x.c_task_id)::text)
        from t_aps_outsource_task x where x.c_task_status in ('已确认待发出','已回厂验收','已完成')),
    'events', (select md5(coalesce(jsonb_agg(to_jsonb(e) order by e.c_event_id)::text,'[]'))
        from t_mes_actual_execution e where e.c_task_id is not null
          or e.j_event_data->>'source' is distinct from 'mes-report-openapi'),
    'dispatch', (select md5(coalesce(jsonb_agg(to_jsonb(d) order by d.c_schedule_version_id,d.c_task_id)::text,'[]'))
        from t_int_mes_dispatch_task d),
    'receipts', (select md5(coalesce(jsonb_agg(to_jsonb(r) order by r.c_receipt_id)::text,'[]'))
        from t_int_mes_receipt_fact r),
    'orders', (select md5(coalesce(jsonb_agg(jsonb_build_array(
        o.c_order_id,o.c_product_id,o.n_order_quantity,o.d_customer_due_time,
        o.c_route_id,o.c_route_code,o.b_locked,o.n_expected_version,o.b_urgent,
        o.c_material_ready_status,o.d_expected_arrival_time,o.b_source_excluded,o.d_source_update_time)
        order by o.c_order_id)::text,'[]')) from t_ord_base_production_order o)
)'''


def current_adoption_baseline(db):
    return db.execute(text(BASELINE_SQL)).scalar_one()


def save_adoption_baseline(db, version_id, baseline):
    db.execute(text('''update t_aps_version_schedule_version
        set j_adoption_baseline=cast(:baseline as jsonb) where c_schedule_version_id=:id'''),
        {'id': version_id, 'baseline': json.dumps(baseline, ensure_ascii=False, default=str)})


def lock_adoption_state(db):
    # Serializes two adopters, including when there is no formal row yet.
    db.execute(text("select pg_advisory_xact_lock(hashtext('aps:schedule-adopt'))"))


def lock_plan_writer(db=Depends(get_db)):
    # Writers can run concurrently. Promotion waits for their transactions,
    # then excludes new writers until baseline comparison and adoption commit.
    # Acquire before any row lock, so the lock order cannot invert at promotion.
    db.execute(text("select pg_advisory_xact_lock_shared(hashtext('aps:schedule-adopt'))"))


def require_current_baseline(db, saved):
    if isinstance(saved, str):
        saved = json.loads(saved)
    if not saved:
        raise HTTPException(409, detail={'code': 'CANDIDATE_BASELINE_MISSING',
            'message': '该候选缺少生成时的执行基线，请重新预排；原预排结果仍可查看'})
    current = current_adoption_baseline(db)
    if 'mesScheduleReports' in saved:
        from app.scheduling.mes_intake import approved_mes_reports, mes_reports_fingerprint
        current['mesScheduleReports'] = mes_reports_fingerprint(approved_mes_reports(db, saved['mesScheduleReports']))
    if 'outsourcing' not in saved:
        # Earlier candidates have no outsourcing decisions. Current routing and
        # any newly committed work are checked when validating their tasks.
        if current['outsourcing'] is None:
            current.pop('outsourcing')
    if saved != current:
        raise HTTPException(409, detail={'code': 'CANDIDATE_BASELINE_STALE',
            'message': '正式计划、订单或执行数据已变化，请重新预排后采纳'})
