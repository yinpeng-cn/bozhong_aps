-- Distinct receipt events may progress from refusal to acceptance. The receipt
-- ID and idempotency key remain unique; task-level acceptance never regresses.
do $$ declare constraint_name text; begin
    for constraint_name in
        select c.conname from pg_constraint c
        where c.conrelid='t_int_mes_receipt_fact'::regclass and c.contype='u'
          and (select array_agg(a.attname::text order by a.attname)
               from unnest(c.conkey) k(attnum)
               join pg_attribute a on a.attrelid=c.conrelid and a.attnum=k.attnum)
              =array['c_batch_id','c_schedule_version_id','c_task_id']::text[]
    loop
        execute format('alter table t_int_mes_receipt_fact drop constraint %I',constraint_name);
    end loop;
end $$;
create index if not exists ix_mes_receipt_boundary
    on t_int_mes_receipt_fact(c_schedule_version_id,c_batch_id,c_task_id);

-- Older direct failures had dispatch facts but no recovery row. Preserve their
-- original batch/key and make them queryable through the existing retry UI.
insert into t_int_mes_compensation_task
    (c_compensation_id,c_batch_id,c_schedule_version_id,c_status,c_reason,
     j_payload,j_requested_task_ids)
select 'meslegacy-'||md5(d.c_schedule_version_id||':'||d.c_first_batch_id),
    d.c_first_batch_id,d.c_schedule_version_id,'pending','历史下发结果待核对，请先查询MES原批次',
    '{}'::jsonb,jsonb_agg(d.c_task_id order by d.c_task_id)
from t_int_mes_dispatch_task d
where d.c_status<>'success'
  and not exists(select 1 from t_int_mes_compensation_task c
      where c.c_schedule_version_id=d.c_schedule_version_id and c.c_batch_id=d.c_first_batch_id)
group by d.c_schedule_version_id,d.c_first_batch_id
on conflict(c_schedule_version_id,c_batch_id) do nothing;
