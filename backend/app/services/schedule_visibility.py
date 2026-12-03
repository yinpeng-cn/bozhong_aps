"""Task rows visible for plan reads, shared by lists, comparisons and totals."""
from app.security import get_scope_types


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
    grants = get_scope_types(db, user_id, permission_code, action)
    kinds = {g['c_scope_type'] for g in grants}
    if kinds & {'all', 'business'}:
        return f'with visible_tasks as not materialized (select * from {source} t)', {}, False
    conditions = []
    params = {}
    for dimension, column in [('workshop',"coalesce(nullif(t.j_schedule_details->>'workshopCode',''),r.c_workshop_code)"),
                              ('customer','o.c_customer_id')]:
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
            params[dimension] = sorted(values)
            conditions.append(f'{column}=any(:{dimension})')
    if 'self' in kinds:
        params['plan_reader'] = user_id
        conditions.append("""exists(select 1 from t_ord_order_business_owner owner where owner.b_enabled
            and owner.c_order_id=t.c_order_id and owner.c_user_id=:plan_reader)""")
    predicate = ' or '.join(conditions) or 'false'
    return f"""with visible_tasks as not materialized (select t.* from {source} t
        left join t_ord_base_production_order o using(c_order_id)
        left join t_res_base_resource r using(c_resource_id) where {predicate})""", params, True
