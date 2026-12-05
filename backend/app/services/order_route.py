"""Keep the effective order route separate from operations referenced by old plans."""
from sqlalchemy import text

from app.services.ids import new_id


def select_order_variant(variants, order_id, display_no):
    if not variants:
        return {}
    for key in (order_id, display_no):
        for variant in variants[1:]:
            if key and key in (variant.get('orders') or []):
                return variant
    return variants[0]


def order_route_locked_sql(order_id_sql):
    return f"""(exists (
        select 1 from t_aps_task_schedule_task t join t_aps_version_schedule_version v
          on v.c_schedule_version_id=t.c_schedule_version_id
        where t.c_order_id={order_id_sql} and v.c_schedule_status='formal' and t.c_task_status<>'cancelled'
    ) or exists (
        select 1 from t_ord_route_order_process op where op.c_order_id={order_id_sql}
          and (op.n_completed_quantity>0 or op.c_process_status in ('running','in_progress','completed','dispatched'))
    ) or exists (
        select 1 from t_mes_actual_execution e
        left join t_aps_task_schedule_task t on t.c_task_id=e.c_task_id
        left join t_ord_route_order_process op on op.c_order_process_id=e.c_order_process_id
        where coalesce(e.c_order_id,t.c_order_id,op.c_order_id)={order_id_sql}
    ))"""


def ensure_order_route(db, order_id, route_id, effective_rows):
    """Materialize only the steps used by this run. Preserve historical task identities."""
    quantity = db.execute(text("""select n_order_quantity from t_ord_base_production_order
        where c_order_id=:id for update"""), {'id': order_id}).scalar_one()
    if db.execute(text(f"select {order_route_locked_sql(':id')}"), {'id': order_id}).scalar():
        return
    existing = db.execute(text("""select c_order_process_id,c_process_id,n_sequence_no
        from t_ord_route_order_process where c_order_id=:id and c_process_status<>'superseded'"""),
        {'id': order_id}).mappings().all()
    desired = {(row['n_sequence_no'], row['c_process_id']) for row in effective_rows}
    quantities = {(row['n_sequence_no'], row['c_process_id']): row.get('n_planned_quantity')
                  for row in effective_rows}
    current = {(row['n_sequence_no'], row['c_process_id']) for row in existing}
    retired = [row['c_order_process_id'] for row in existing if (row['n_sequence_no'], row['c_process_id']) not in desired]
    if retired:
        db.execute(text("""update t_ord_route_order_process set c_process_status='superseded',d_update_time=now()
            where c_order_process_id=any(:ids)"""), {'ids': retired})
    for seq, pid in sorted(desired-current):
        db.execute(text("""insert into t_ord_route_order_process
            (c_order_process_id,c_order_id,c_route_id,c_process_id,n_sequence_no,n_planned_quantity)
            values (:id,:order,:route,:process,:seq,:qty)"""),
            {'id': new_id('op'), 'order': order_id, 'route': route_id, 'process': pid, 'seq': seq,
             'qty': quantities[seq, pid] if quantities[seq, pid] is not None else quantity})
