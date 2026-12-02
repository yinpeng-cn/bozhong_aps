"""Match active tooling outages against saved preparation and production times."""
from sqlalchemy import text
from app.services.execution_completion import REPORT_PROGRESS_SQL

from .constraint_model import AVAILABLE_TOOL_MASTER_SQL, AVAILABLE_TOOL_SQL, TOOL_BINDINGS_SQL, tooling_requirements


def editable_inherited_tooling(db, rows):
    """Only change assignments whose execution has not been committed."""
    candidates = {row['c_task_id'] for row in rows if row.get('c_task_status') in ('planned', 'ready')
                  and row.get('c_resource_id') and not row.get('b_frozen') and row.get('c_freeze_reason') is None
                  and not row.get('report_event_count')
                  and (row.get('j_schedule_details') or {}).get('processingMode') != 'outsource'}
    if not candidates:
        return set()
    protected = db.execute(text(f"""
        select t.c_task_id from t_aps_task_schedule_task t
        cross join lateral ({REPORT_PROGRESS_SQL}) progress
        where t.c_task_id=any(:tasks) and (progress.report_event_count > 0 or exists(
            select 1 from t_int_mes_dispatch_task d
            where d.c_status in ('success','pending')
              and d.c_task_id=any(array_prepend(t.c_task_id::text, array(select jsonb_array_elements_text(
                  coalesce(t.j_schedule_details->'executionSourceTaskIds','[]'::jsonb))))))
        )
    """), {'tasks': sorted(candidates)}).scalars()
    return candidates.difference(protected)


def tooling_outage_impacts(db, *, tool_id=None, proposed=None, version_id=None, task_ids=None):
    """Return one impact per task and period, including possible legacy assignments."""
    if task_ids is not None and not task_ids:
        return []
    params = {}
    if proposed is not None:
        periods = """select '' as c_unavailable_id, cast(:tool as text) as c_tool_id,
            cast(:instance as text) as c_tool_instance_id, cast(:start as timestamptz) as d_start_time,
            cast(:end as timestamptz) as d_end_time"""
        params.update(tool=tool_id, **proposed)
    else:
        periods = "select * from t_mst_tooling_unavailability where c_status='active'"
        if tool_id is not None:
            periods += " and c_tool_id=:tool"
            params['tool'] = tool_id
    filters = ["v.c_schedule_status in ('formal','candidate')", "t.c_task_status not in ('completed','cancelled')",
               "t.c_resource_id is not null", "(t.j_schedule_details->>'processingMode') is distinct from 'outsource'"]
    if version_id is not None:
        filters.append('v.c_schedule_version_id=:version')
        params['version'] = version_id
    if task_ids is not None:
        filters.append('t.c_task_id=any(:tasks)')
        params['tasks'] = list(task_ids)
    rows = db.execute(text(f"""
        with periods as ({periods}), bindings as ({TOOL_BINDINGS_SQL})
        select u.c_unavailable_id, r.c_tool_id,r.c_tool_code,i.c_tool_instance_id,i.c_instance_code,
            to_char(u.d_start_time at time zone 'Asia/Shanghai','YYYY-MM-DD HH24:MI') as period_start,
            to_char(u.d_end_time at time zone 'Asia/Shanghai','YYYY-MM-DD HH24:MI') as period_end,
            t.c_task_id,t.c_task_status,o.c_order_no,p.c_process_name,p.j_process_constraints,
            v.c_schedule_version_no,v.c_schedule_status,
            jsonb_exists(t.j_schedule_details->'toolInstanceIds',i.c_tool_instance_id) as assigned,
            exists(select 1 from bindings b where b.c_tool_id=r.c_tool_id and b.c_process_code=p.c_process_code) as bound
        from periods u join t_mst_tooling_resource r on r.c_tool_id=u.c_tool_id
        join t_mst_tooling_instance i on i.c_tool_id=r.c_tool_id
            and (u.c_tool_instance_id is null or i.c_tool_instance_id=u.c_tool_instance_id)
        join t_aps_task_schedule_task t on t.d_plan_end_time>u.d_start_time
            and least(t.d_plan_start_time,cast(nullif(t.j_schedule_details->>'setupStart','') as timestamptz))<u.d_end_time
        join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
        left join t_ord_base_production_order o on o.c_order_id=t.c_order_id
        left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
        left join t_mst_route_process p on p.c_process_id=op.c_process_id
        left join t_res_base_resource m on m.c_resource_id=t.c_resource_id
        where {' and '.join(filters)}
            and (jsonb_exists(t.j_schedule_details->'toolInstanceIds',i.c_tool_instance_id)
            or (coalesce(t.j_schedule_details->'toolInstanceIds','[]'::jsonb)='[]'::jsonb
                and not jsonb_exists(coalesce(t.j_schedule_details,'{{}}'::jsonb),'routeConstraints')
                and coalesce(t.j_schedule_details->>'toolingOptional','false') <> 'true'
                and coalesce(p.j_process_constraints->>'explicitTooling','false') <> 'true'
                and coalesce(p.j_process_constraints->>'toolingOptional','false') <> 'true'
                and (i.c_resource_code is null or i.c_resource_code in (m.c_resource_code,m.c_resource_id))
                and (r.c_workshop_code=m.c_workshop_code or (r.c_workshop_code='全厂共享'
                    and jsonb_exists(r.j_extra_data->'allowedWorkshops',m.c_workshop_code)))
                and (coalesce(i.j_product_ids,'[]'::jsonb)='[]'::jsonb or jsonb_exists(i.j_product_ids,o.c_product_id))
                and (coalesce(i.j_process_codes,'[]'::jsonb)='[]'::jsonb or jsonb_exists(i.j_process_codes,p.c_process_code))))
        order by v.c_schedule_status desc,t.d_plan_start_time,t.c_task_id
    """), params).mappings()
    impacts = {}
    for row in rows:
        if not row['assigned']:
            required, groups = tooling_requirements({'constraints': row['j_process_constraints']})
            aliases = {row[k] for k in ('c_tool_id','c_tool_code','c_tool_instance_id','c_instance_code')}
            if required or groups:
                if not aliases.intersection(required.union(*groups)):
                    continue
            elif not row['bound']:
                continue
        key = (row['c_unavailable_id'],row['c_task_id'])
        if key not in impacts:
            impacts[key] = {'unavailableId':key[0], 'taskId':key[1], 'orderNo':row['c_order_no'],
                            'processName':row['c_process_name'], 'versionNo':row['c_schedule_version_no'],
                            'versionStatus':row['c_schedule_status'], 'taskStatus':row['c_task_status'],
                            'toolCode':row['c_tool_code'], 'toolId':row['c_tool_id'], 'possible':not row['assigned'],
                            'periodStart': row['period_start'], 'periodEnd': row['period_end']}
    return list(impacts.values())

def saved_tooling_conflicts(db, task_ids):
    """Identify every incompatible instance or outage on an existing assignment."""
    if not task_ids:
        return []
    rows = db.execute(text(f"""
        select t.c_task_id,used.id as instance_id,coalesce(i.c_instance_code,used.id) as instance,
            (({AVAILABLE_TOOL_SQL}) is true) as available,
            (({AVAILABLE_TOOL_MASTER_SQL}) is true) as master_available
        from t_aps_task_schedule_task t
        cross join lateral jsonb_array_elements_text(case when jsonb_typeof(t.j_schedule_details->'toolInstanceIds')='array'
            then t.j_schedule_details->'toolInstanceIds' else '[]'::jsonb end) used(id)
        left join t_mst_tooling_instance i on i.c_tool_instance_id=used.id
        left join t_mst_tooling_resource r on r.c_tool_id=i.c_tool_id
        where t.c_task_id=any(:tasks) and t.c_resource_id is not null
          and (({AVAILABLE_TOOL_SQL}) is not true or i.d_calibration_due_time<t.d_plan_end_time)
        """), {'tasks':list(task_ids)}).mappings()
    blocked = []
    for row in rows:
        reason = '在正式任务完成前到达校准期限' if row['available'] else '当前状态不可排产'
        blocked.append({'taskId': row['c_task_id'], 'toolIds': [row['instance_id']],
                        'tab': 'quantity' if row['master_available'] else 'basic',
                        'message': f"工装实例 {row['instance']} {reason}"})
    for item in tooling_outage_impacts(db, task_ids=task_ids):
        reason = '旧计划缺少工装实例记录，可能与停用时段冲突' if item['possible'] else '与工装不可用时段重叠'
        period = f"{item['periodStart']} 至 {item['periodEnd']}"
        blocked.append({'taskId': item['taskId'], 'toolIds': [item['toolId']], 'tab': 'availability',
                        'unavailableId': item['unavailableId'],
                        'message': f"工装 {item['toolCode']} · {reason}（{period}）"})
    return blocked


def saved_tooling_blocks(db, task_ids):
    """Return the existing task-to-message contract used by dispatch and version validation."""
    return {issue['taskId']: issue['message'] for issue in saved_tooling_conflicts(db, task_ids)}
