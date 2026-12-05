"""Task rows visible for plan reads, shared by lists, comparisons and totals."""
from app.security import get_scope_types, has_permission


def _scope_predicate(db, user_id, permission_code, action, dimensions, order_column, prefix):
    grants = get_scope_types(db, user_id, permission_code, action)
    kinds = {g['c_scope_type'] for g in grants}
    if kinds & {'all', 'business'}:
        return 'true', {}, False
    conditions = []
    params = {}
    for dimension, column in dimensions:
        matching = [g for g in grants if g['c_scope_type'] == dimension]
        if not matching:
            continue
        from sqlalchemy import text
        values = set(db.execute(text("""select c_scope_value from t_sys_acl_scope_binding
            where b_enabled and c_scope_type=:dimension and ((c_principal_type='user' and c_principal_id=:uid)
            or (c_principal_type='role' and c_principal_id=any(:roles)))"""),
            {'dimension':dimension,'uid':user_id,'roles':[g['c_role_id'] for g in matching]}).scalars())
        for grant in matching:
            values.update((grant.get('j_scope_config') or {}).get('values') or [])
        if '*' in values:
            conditions.append(f'{column} is not null')
        elif values:
            key = prefix + dimension
            params[key] = sorted(values)
            conditions.append(f'{column}=any(:{key})')
    if 'self' in kinds:
        key = prefix + 'plan_reader'
        params[key] = user_id
        conditions.append(f"""exists(select 1 from t_ord_order_business_owner owner where owner.b_enabled
            and owner.c_order_id={order_column} and owner.c_user_id=:{key})""")
    return ' or '.join(conditions) or 'false', params, True


def visible_tasks(db, user_id, *, current_formal=False, effective_only=False,
                  permission_code='SCHEDULE_VERSION_VIEW', action='read'):
    source = 't_aps_task_schedule_task'
    if effective_only:
        source = 'v_aps_effective_schedule_task'
    elif current_formal:
        source = """(select t.* from t_aps_task_schedule_task t join t_aps_version_schedule_version v using(c_schedule_version_id)
                        where v.c_schedule_status not in ('candidate','formal')
                     union all select t.* from v_aps_effective_schedule_task t join t_aps_version_schedule_version v using(c_schedule_version_id)
                        where v.c_schedule_status in ('candidate','formal'))"""
    predicate, params, restricted = _scope_predicate(db, user_id, permission_code, action,
        [('workshop', "coalesce(nullif(t.j_schedule_details->>'workshopCode',''),r.c_workshop_code)"),
         ('customer', 'o.c_customer_id')], 't.c_order_id', '')
    if not restricted:
        return f'with visible_tasks as not materialized (select * from {source} t)', {}, False
    return f"""with visible_tasks as not materialized (select t.* from {source} t
        left join t_ord_base_production_order o using(c_order_id)
        left join t_res_base_resource r using(c_resource_id) where {predicate})""", params, True


def visible_report_orders(db, user_id, *, action='read'):
    """Scope MES facts that belong to an order and have no APS task/workshop."""
    if not all(has_permission(db, user_id, permission, mode)
               for permission, mode in (('ORDER_POOL_VIEW', 'read'), ('MES_PUSH', action))):
        return 'visible_report_orders as (select null::varchar as c_order_id where false)', {}
    dimensions = [('customer', 'o.c_customer_id')]
    pool, pool_params, _ = _scope_predicate(db, user_id, 'ORDER_POOL_VIEW', 'read',
                                            dimensions, 'o.c_order_id', 'report_pool_')
    mes, mes_params, _ = _scope_predicate(db, user_id, 'MES_PUSH', action,
                                         dimensions, 'o.c_order_id', 'report_mes_')
    return f"""visible_report_orders as not materialized (select o.c_order_id from t_ord_base_production_order o
        where ({pool}) and ({mes}))""", {**pool_params, **mes_params}
