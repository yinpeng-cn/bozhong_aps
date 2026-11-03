"""Initialize missing simulated resource defaults; preserve all user-owned workshops."""
import argparse
import hashlib
import json
import os
from datetime import date, timedelta
from pathlib import Path
from sqlalchemy import text
from app.db.session import SessionLocal
from app.services.workshop_binding import process_workshops, WORKSHOPS, as_list
from app.services.ids import new_id

ROOT=Path(__file__).resolve().parents[2]
TABLES=['t_res_base_resource','t_mst_tooling_resource','t_mst_tooling_process_binding',
        't_mst_tooling_instance','t_res_calendar_work_calendar','t_res_shift_template',
        't_mst_process_workshop']


def plan_hash(db):
    rows=db.execute(text('select * from t_aps_task_schedule_task order by c_task_id')).mappings().all()
    return hashlib.sha256(json.dumps([dict(r) for r in rows],default=str,sort_keys=True).encode()).hexdigest()


def apply(db, start):
    mapping=process_workshops(db)
    counts={'equipment':{},'tooling':{},'instances_created':0,'calendar_days_created':0}
    for table,id_col,json_col,kind in [('t_res_base_resource','c_resource_id','j_capability_data','equipment'),
                                       ('t_mst_tooling_resource','c_tool_id','j_extra_data','tooling')]:
        rows=db.execute(text(f"select * from {table} where {json_col}->>'sourceSystem'='APS_SIM' and {json_col}->>'simulated'='true' and b_enabled=true")).mappings().all()
        for row in rows:
            extra=dict(row[json_col] or {})
            codes=as_list(extra.get('processCodes') or extra.get('processCode')) if kind=='equipment' else as_list(row['j_processes'])
            shops={mapping.get(str(c)) for c in codes}
            suggested=next(iter(shops)) if codes and len(shops)==1 and None not in shops else '待配置'
            workshop=row['c_workshop_code'] if row['c_workshop_code'] and row['c_workshop_code']!='待配置' else suggested
            extra.update(workshopBindingStatus='pending' if workshop=='待配置' else 'active')
            db.execute(text(f'update {table} set c_workshop_code=:shop,{json_col}=cast(:extra as jsonb),d_update_time=now() where {id_col}=:id'),
                       {'shop':workshop,'extra':json.dumps(extra,ensure_ascii=False),'id':row[id_col]})
            counts[kind][workshop]=counts[kind].get(workshop,0)+1
            if kind=='tooling':
                # Preserve existing instance identity and quantity. Only top up
                # the explicit simulated ledger, never create solver-only copies.
                db.execute(text("update t_mst_tooling_instance set c_workshop_code=:shop,j_process_codes=cast(:codes as jsonb),d_update_time=now() where c_tool_id=:id and (c_workshop_code is null or c_workshop_code='待配置')"),
                           {'shop':workshop,'codes':json.dumps(codes),'id':row[id_col]})
                existing=db.execute(text('select count(*) from t_mst_tooling_instance where c_tool_id=:id'),{'id':row[id_col]}).scalar_one()
                for i in range(existing,int(row['n_total_quantity'] or 0)):
                    code=f"{row['c_tool_code']}-SIM-{i+1:03d}"
                    result=db.execute(text('''insert into t_mst_tooling_instance(c_tool_instance_id,c_tool_id,c_instance_code,c_tool_status,c_workshop_code,j_process_codes,c_specification)
                        values(:id,:tool,:code,'available',:shop,cast(:codes as jsonb),:spec) on conflict(c_instance_code) do nothing'''),
                        {'id':new_id('sim-inst'),'tool':row[id_col],'code':code,'shop':workshop,'codes':json.dumps(codes),'spec':row['c_specification']})
                    counts['instances_created']+=result.rowcount
    for n,workshop in enumerate(WORKSHOPS):
        db.execute(text('''insert into t_res_shift_template(c_shift_id,c_shift_name,c_scope,j_shifts,n_hours,b_overnight,d_effective_date,b_active)
            values(:id,:name,:shop,cast(:shifts as jsonb),9,false,:day,true)
            on conflict(c_shift_id) do nothing'''),{'shifts':json.dumps([{'name':'模拟白班','start':'08:00','end':'17:00','breakMinutes':0}]),'id':f'SIM-WS-SHIFT-{n}','name':f'{workshop}模拟白班（待现场确认）','shop':workshop,'day':start})
        for i in range(120):
            day=start+timedelta(days=i)
            result=db.execute(text('''insert into t_res_calendar_work_calendar(c_calendar_id,c_workshop_code,d_calendar_date,j_work_periods,b_working_day,j_exception_data,c_timezone)
                select :id,cast(:shop as varchar),cast(:day as date),cast(:periods as jsonb),:working,cast(:extra as jsonb),'Asia/Shanghai'
                where not exists(select 1 from t_res_calendar_work_calendar where c_workshop_code=:shop and d_calendar_date=:day)'''),
                {'id':f'SIM-WS-CAL-{n}-{day:%Y%m%d}','shop':workshop,'day':day,'working':day.weekday()<5,
                 'periods':json.dumps([{'start':'08:00','end':'17:00'}]) if day.weekday()<5 else '[]',
                 'extra':json.dumps({'simulated':True,'sourceSystem':'APS_SIM','assumption':'周一至周五08:00–17:00，周末休息，待现场确认'},ensure_ascii=False)})
            counts['calendar_days_created']+=result.rowcount
    return counts


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--apply',action='store_true');parser.add_argument('--start',default='2026-11-02')
    args=parser.parse_args()
    with SessionLocal() as db:
        before=plan_hash(db)
        backup=Path('/tmp/aps-workshop-binding-before-20261102');backup.mkdir(exist_ok=True,mode=0o700)
        target=backup/'resource-data.json'
        if not target.exists():
            data={}
            for table in TABLES:
                exists=db.execute(text('select to_regclass(:name)'),{'name':table}).scalar()
                data[table]=[dict(r) for r in db.execute(text(f'select * from {table}')).mappings().all()] if exists else []
            data['schedule_task_sha256']=before
            fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,'w') as f:json.dump(data,f,default=str,ensure_ascii=False)
        if not db.execute(text("select to_regclass('t_mst_process_workshop')")).scalar():
            db.execute(text((ROOT/'backend/sql/037_process_workshop_binding.sql').read_text()))
        db.execute(text((ROOT/'backend/sql/038_process_workshop_defaults.sql').read_text()))
        counts=apply(db,date.fromisoformat(args.start))
        assert plan_hash(db)==before,'Unexpected scheduling changes'
        if args.apply:
            db.execute(text('''insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status)
                values(:id,'SYSTEM','SIM_WORKSHOP_BINDING','simulation_setup','20261102',cast(:data as jsonb),'success')'''),
                {'id':new_id('audit'),'data':json.dumps(counts,ensure_ascii=False)})
            db.commit()
        else:db.rollback()
        print(json.dumps({'applied':args.apply,'counts':counts,'schedule_unchanged':True},ensure_ascii=False))

if __name__=='__main__':main()
