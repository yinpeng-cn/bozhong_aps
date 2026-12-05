"""Durable MES dispatch reservations and monotonic execution acknowledgements."""
import hashlib
import json
import logging
from datetime import datetime, timezone
from functools import lru_cache
from math import ceil

import httpx
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.config.settings import get_settings
from app.scheduling.outsource_inputs import dispatch_blocks
from app.scheduling.constraint_model import ConstraintService
from app.services.dispatch_boundary import DISPATCH_FACT
from app.services.ids import new_id

ACCEPTED = {'success', 'accepted', 'received'}
REJECTED = {'failed', 'rejected', 'not_received'}
DEFAULT_MES_INTERFACE = 'IF-MES-003'


def _interface_no(payload):
    """Resolve the interface identity persisted with a compensation row."""
    if isinstance(payload, dict):
        value = payload.get('interfaceNo') or payload.get('interface') or payload.get('interfaceCode')
        if value:
            return str(value)[:64]
    return DEFAULT_MES_INTERFACE


def _json(value):
    return value if isinstance(value, (dict, list)) else json.loads(value or '{}')


def _lock_dispatch(db, version):
    # Push and compensation share one lock, including the no-dispatch-row case.
    db.execute(text('select pg_advisory_xact_lock(hashtext(:key))'), {'key': f'aps:mes-dispatch:{version}'})


def refresh_order_execution(db, version, order_ids):
    """Aggregate the entire order in this version, preserving advanced states."""
    for order in sorted(set(order_ids)):
        db.execute(text('''with facts as (
            select count(*) total,
              count(*) filter (where t.c_task_status='running') running,
              count(*) filter (where t.c_task_status in ('dispatched','running','paused','completed') or d.c_status='success') accepted,
              count(*) filter (where d.c_status='failed') failed
            from v_aps_effective_schedule_task t left join t_int_mes_dispatch_task d
              on d.c_schedule_version_id=t.c_schedule_version_id and d.c_task_id=t.c_task_id
            where t.c_schedule_version_id=:version and t.c_order_id=:order
        ) update t_ord_base_production_order o set c_order_status=case
            when o.c_order_status in ('completed','cancelled','source_excluded') then o.c_order_status
            when f.running>0 then 'running'
            when o.c_order_status='running' then o.c_order_status
            when f.total>0 and f.accepted=f.total then 'dispatched'
            when f.accepted>0 then 'partially_dispatched'
            when f.failed>0 and o.c_order_status not in ('dispatched','partially_dispatched') then 'dispatch_failed'
            else o.c_order_status end, d_update_time=now()
            from facts f where o.c_order_id=:order and f.total>0 and exists (
              select 1 from t_aps_version_schedule_version v
              where v.c_schedule_version_id=:version and v.c_schedule_status='formal')'''),
            {'version': version, 'order': order})


def acknowledge_tasks(db, version, accepted, rejected=(), batch=None):
    """Positive acceptance is permanent; delivery never rewinds execution."""
    ids=sorted(set(accepted))
    if ids:
        db.execute(text('''update t_aps_task_schedule_task set c_task_status='dispatched',
            n_expected_version=n_expected_version+1,d_update_time=now()
            where c_schedule_version_id=:version and c_task_id=any(:ids)
              and c_task_status in ('planned','ready')'''), {'version':version,'ids':ids})
        db.execute(text('''update t_int_mes_dispatch_task set c_status='success',
            d_confirmed_time=coalesce(d_confirmed_time,now()),c_last_error=null,d_update_time=now()
            where c_schedule_version_id=:version and c_task_id=any(:ids) and c_status<>'success' '''),
            {'version':version,'ids':ids})
    rejected=sorted(set(rejected)-set(ids))
    if rejected:
        db.execute(text('''update t_int_mes_dispatch_task set c_status='failed',
            c_last_error='MES明确拒绝接收',d_update_time=now()
            where c_schedule_version_id=:version and c_task_id=any(:ids) and c_status<>'success'
              and (cast(:batch as text) is null or c_last_batch_id=cast(:batch as text) or (c_last_batch_id is null and c_first_batch_id=:batch))'''),
            {'version':version,'ids':rejected,'batch':batch})
    changed=sorted(set(ids+rejected))
    if changed:
        orders=db.execute(text('''select distinct c_order_id from t_aps_task_schedule_task
            where c_schedule_version_id=:version and c_task_id=any(:ids)'''), {'version':version,'ids':changed}).scalars().all()
        refresh_order_execution(db,version,orders)
    if ids:
        # A receipt or execution event may arrive after this unchanged task was carried forward.
        inherited = db.execute(text("""update t_aps_task_schedule_task t set
            c_task_status=src.c_task_status, b_frozen=t.b_frozen or src.b_frozen,
            c_freeze_reason=coalesce(t.c_freeze_reason,src.c_freeze_reason),
            c_resource_id=case when t.j_schedule_details ? 'mesRevision'
                and t.j_schedule_details->'mesRevision' is distinct from src.j_schedule_details->'mesRevision'
                then src.c_resource_id else t.c_resource_id end,
            d_plan_start_time=case when t.j_schedule_details ? 'mesRevision'
                and t.j_schedule_details->'mesRevision' is distinct from src.j_schedule_details->'mesRevision'
                then src.d_plan_start_time else t.d_plan_start_time end,
            d_plan_end_time=case when t.j_schedule_details ? 'mesRevision'
                and t.j_schedule_details->'mesRevision' is distinct from src.j_schedule_details->'mesRevision'
                then src.d_plan_end_time else t.d_plan_end_time end,
            j_schedule_details=case when t.j_schedule_details ? 'mesRevision'
                and t.j_schedule_details->'mesRevision' is distinct from src.j_schedule_details->'mesRevision'
                then coalesce(src.j_schedule_details,'{}'::jsonb) ||
                    jsonb_build_object('executionSourceTaskIds',t.j_schedule_details->'executionSourceTaskIds')
                else t.j_schedule_details end,
            n_expected_version=t.n_expected_version+1,d_update_time=now()
            from t_aps_task_schedule_task src,t_aps_version_schedule_version v
            where v.c_schedule_status='formal' and t.c_schedule_version_id=v.c_schedule_version_id
              and src.c_task_id=any(:ids) and src.c_schedule_version_id<>t.c_schedule_version_id
              and t.c_order_id=src.c_order_id and t.c_order_process_id=src.c_order_process_id
              and jsonb_exists(t.j_schedule_details->'executionSourceTaskIds',src.c_task_id)
              and t.c_task_status not in ('cancelled','completed') and t.c_task_status<>src.c_task_status
              and (src.c_task_status in ('running','completed','paused') or
                   (src.c_task_status='dispatched' and t.c_task_status in ('planned','ready')
                    and (not (t.j_schedule_details ? 'mesRevision')
                         or t.j_schedule_details->'mesRevision'=src.j_schedule_details->'mesRevision')))
            returning t.c_schedule_version_id,t.c_order_id"""), {'ids':ids}).all()
        for current in {row[0] for row in inherited}:
            refresh_order_execution(db,current,[oid for vid,oid in inherited if vid==current])


def _validated_results(items, expected):
    """Ambiguous, duplicate and unknown responses never authorize a retry."""
    if not isinstance(items,list):
        return {},[{'reason':'MES items 必须是数组'}]
    counts={}; errors=[]
    for item in items:
        if isinstance(item,dict) and isinstance(item.get('taskId'),str):
            tid=item['taskId'];counts[tid]=counts.get(tid,0)+1
        else:
            errors.append({'reason':'MES任务结果格式错误'})
    result={}
    for item in items:
        if not isinstance(item,dict) or not isinstance(item.get('taskId'),str):continue
        tid=item['taskId'];status=item.get('status')
        if tid not in expected:
            errors.append({'taskId':tid,'reason':'MES返回未知任务'});continue
        if counts[tid]!=1:
            errors.append({'taskId':tid,'reason':'MES重复返回任务结果'});continue
        if status not in ACCEPTED|REJECTED:
            errors.append({'taskId':tid,'reason':'MES返回非法任务状态'});continue
        result[tid]='success' if status in ACCEPTED else 'failed'
    return result,errors


def _call_mes(dispatch, settings, *, query_first=False, known=(), blocked=None):
    """One POST at most. An uncertain result must be queried, never reposted."""
    headers={'Authorization':f'Bearer {settings.mes_api_token}'} if settings.mes_api_token else {}
    base=settings.mes_base_url.rstrip('/')
    expected={t['taskId'] for t in dispatch['tasks']}
    local_ids={task['externalTaskId']:task['taskId'] for task in dispatch['tasks'] if task.get('externalTaskId')}
    def wire_payload(payload):
        tasks = []
        for task in payload['tasks']:
            item = dict(task)
            if external_id := item.pop('externalTaskId', None):
                item['taskId'] = external_id
            tasks.append(item)
        return {**payload, 'tasks':tasks}

    def results(body, task_ids):
        items = body.get('items') if isinstance(body,dict) else None
        if isinstance(items,list) and local_ids:
            items = [{**item, 'taskId':local_ids.get(item['taskId'],item['taskId'])}
                     if isinstance(item,dict) and isinstance(item.get('taskId'),str) else item for item in items]
        return _validated_results(items, task_ids)
    query_attempted=query_first;query_failed=False;errors=[];reason=''
    result={tid:'success' for tid in known}
    try:
        with httpx.Client(timeout=settings.integration_timeout_seconds) as client:
            if query_first:
                response=client.get(settings.mes_status_url or base+'/api/v1/dispatch/status',params={'batchId':dispatch['batchId']},headers=headers)
                response.raise_for_status()
                body=response.json()
                queried,errors=results(body,expected)
                result.update({tid:status for tid,status in queried.items() if tid not in known})
                # Only an explicit per-task refusal permits sending it again.
                retry={tid for tid,status in result.items() if status=='failed'}-set(known)
                for tid in retry.intersection(blocked or {}):
                    errors.append({'taskId':tid,'reason':blocked[tid]})
                retry.difference_update(blocked or {})
                if retry:
                    resend={**dispatch,'tasks':[t for t in dispatch['tasks'] if t['taskId'] in retry]}
                    # Preserve the original task idempotency key and payload.
                    for tid in retry:result.pop(tid,None)
                    response=client.post(base+'/api/v1/dispatch',json=wire_payload(resend),headers=headers)
                    response.raise_for_status();body=response.json()
                    received,more=results(body,retry)
                    result.update(received);errors.extend(more)
            else:
                response=client.post(base+'/api/v1/dispatch',json=wire_payload(dispatch),headers=headers)
                response.raise_for_status();body=response.json()
                result,errors=results(body,expected)
    except Exception as exc:
        reason=f'MES调用结果未确认：{exc.__class__.__name__}'
        # Never repeat POST after timeout, 5xx, malformed JSON or lost response.
        query_attempted=True
        try:
            with httpx.Client(timeout=settings.integration_timeout_seconds) as client:
                response=client.get(settings.mes_status_url or base+'/api/v1/dispatch/status',params={'batchId':dispatch['batchId']},headers=headers)
                response.raise_for_status();body=response.json()
                queried,more=results(body,expected)
                # A known acceptance survives a later empty or failed query.
                for tid,status in queried.items():
                    if result.get(tid)!='success':result[tid]=status
                errors.extend(more)
        except Exception:
            query_failed=True
    unknown=expected-set(result)
    return result,errors,{'statusQueryAttempted':query_attempted,'statusQueryFailed':query_failed,
        'statusQueryUnconfirmed':bool(unknown),'reason':reason or ('MES未确认全部任务' if unknown else '')}


def _dispatch_payload(version,batch,rows):
    return {'batchId':batch,'scheduleVersionId':version,'tasks':[
        {'taskId':r['c_task_id'],'scheduleVersionId':version,'orderNo':r['c_order_no'],
         'orderId':r['c_order_id'],'productId':r['c_product_id'],'processId':r['c_order_process_id'],
         'processCode':r['c_process_code'],'sequence':r['n_sequence_no'],'resourceId':r['c_resource_id'],
         'quantity':float(r['n_plan_quantity'] or 0),
         'startTime':r['d_plan_start_time'].isoformat() if r['d_plan_start_time'] else None,
         'endTime':r['d_plan_end_time'].isoformat() if r['d_plan_end_time'] else None,
         'operation':'dispatch','idempotencyKey':f'{batch}:{r["c_task_id"]}',
         **({'externalTaskId':revision['externalTaskId']} if
             (revision := (r.get('j_schedule_details') or {}).get('mesRevision')) else {})} for r in rows]}


def resolve_mes_task_id(db, task_id, version=None, batch=None):
    """Translate the stable outbound identity to the task reserved for this revision."""
    if not isinstance(task_id,str) or not task_id:
        return task_id
    return db.execute(text('''select t.c_task_id from t_aps_task_schedule_task t
        join t_int_mes_dispatch_task d using(c_schedule_version_id,c_task_id)
        join t_aps_version_schedule_version v using(c_schedule_version_id)
        where t.j_schedule_details->'mesRevision'->>'externalTaskId'=:task
          and (cast(:version as text) is null or t.c_schedule_version_id=cast(:version as text))
          and (cast(:batch as text) is null or cast(:batch as text) in (d.c_first_batch_id,d.c_last_batch_id))
          and (cast(:version as text) is not null or cast(:batch as text) is not null
               or d.c_status='success')
        order by v.d_adopted_time desc nulls last,t.c_task_id limit 1'''),
        {'task':task_id,'version':version,'batch':batch}).scalar() or task_id


@lru_cache(maxsize=4)
def _reservation_engine(bind):
    # Waiting dispatch requests can fill the main pool. Recovery must still
    # be able to commit a reservation before the active request sends HTTP.
    return create_engine(bind.url,poolclass=NullPool)


def _reserve(db,version,batch,rows,dispatch,request,signature,previous_results):
    """Commit reservations before HTTP so process failure cannot erase them.

    The caller holds the version dispatch mutex and the plan writer lock on
    its own connection; this short independent transaction only persists the
    reservation and recovery payload, without releasing either caller lock.
    """
    comp=new_id('mescomp')
    pending_items=list(previous_results.values())+[
        {'taskId':r['c_task_id'],'status':'failed','reason':'等待MES确认'} for r in rows]
    confirmed=sum(i['status']=='success' for i in pending_items)
    initial={'batchId':batch,'status':'COMPENSATION_REQUIRED','total':len(pending_items),
        'success':confirmed,'failed':len(pending_items)-confirmed,'items':pending_items,'protocolErrors':[],
        'compensationRequired':True,'compensationId':comp,'inProgress':True,
        'statusQueryAttempted':False,'statusQueryFailed':False,'statusQueryUnconfirmed':True}
    with Session(bind=_reservation_engine(db.get_bind())) as durable:
        for row in rows:
            durable.execute(text('''insert into t_int_mes_dispatch_task
                (c_schedule_version_id,c_task_id,c_first_batch_id,c_last_batch_id,c_status)
                values(:version,:task,:batch,:batch,'reserved')'''),
                {'version':version,'task':row['c_task_id'],'batch':batch})
        durable.execute(text('''insert into t_int_mes_compensation_task
            (c_compensation_id,c_batch_id,c_schedule_version_id,c_interface_no,c_status,c_reason,j_payload,j_requested_task_ids)
            values(:id,:batch,:version,:interface,'pending','已预留，等待MES确认',cast(:payload as jsonb),cast(:ids as jsonb))'''),
            {'id':comp,'batch':batch,'version':version,'payload':json.dumps({'request':request,'dispatch':dispatch},ensure_ascii=False),
             'ids':json.dumps([r['c_task_id'] for r in rows]),'interface':_interface_no(request)})
        durable.execute(text('''insert into t_int_log_interface_log
            (c_log_id,c_interface_no,c_direction,c_idempotency_key,c_business_batch_id,c_request_status,n_http_status,n_retry_count,j_request_summary,j_response_summary)
            values(:log,'IF-MES-003','OUT',:key,:batch,'pending',202,0,cast(:request as jsonb),cast(:response as jsonb))'''),
            {'log':new_id('ilog'),'key':f'{version}:{batch}','batch':batch,
             'request':json.dumps({'payloadHash':signature,'payload':request},ensure_ascii=False),
             'response':json.dumps(initial,ensure_ascii=False)})
        durable.commit()
    return comp


def _complete_attempt(db,version,batch,comp,expected,result,reason):
    # Re-read confirmed facts: a callback can have arrived during the HTTP call.
    known=set(db.execute(text('''select c_task_id from t_int_mes_dispatch_task
        where c_schedule_version_id=:version and c_task_id=any(:ids) and c_status='success' '''),
        {'version':version,'ids':sorted(expected)}).scalars())
    accepted={tid for tid,status in result.items() if status=='success'}|known
    rejected={tid for tid,status in result.items() if status=='failed'}-accepted
    acknowledge_tasks(db,version,accepted,rejected,batch)
    # A concurrent receipt may have confirmed a row while the update waited.
    accepted=set(db.execute(text('''select c_task_id from t_int_mes_dispatch_task
        where c_schedule_version_id=:version and c_task_id=any(:ids) and c_status='success' '''),
        {'version':version,'ids':sorted(expected)}).scalars())
    unknown=expected-accepted-rejected
    if unknown:
        db.execute(text('''update t_int_mes_dispatch_task set c_status='pending',c_last_error=:reason,d_update_time=now()
            where c_schedule_version_id=:version and c_task_id=any(:ids) and c_status<>'success' '''),
            {'version':version,'ids':sorted(unknown),'reason':reason or 'MES接收状态未确认'})
    status='success' if accepted==expected else ('pending' if unknown else ('partial' if accepted else 'failed'))
    db.execute(text('''update t_int_mes_compensation_task set c_status=cast(:status as text),c_reason=:reason,
        n_retry_count=n_retry_count+1,d_last_attempt_time=now(),
        d_completed_time=case when cast(:status as text)='success' then now() else null end,d_update_time=now()
        where c_compensation_id=:id and c_status<>'closed' '''),
        {'id':comp,'status':status,'reason':('MES已确认全部接收' if status=='success' else reason or '部分任务待确认或已拒绝')[:500]})
    return accepted,rejected,unknown,status


def _dispatch_calendar_issue(db, row):
    if row.get('resource_enabled') is False:
        return '原设备已停用，请重新安排设备'
    details=row.get('j_schedule_details') or {}
    revision = details.get('mesRevision')
    if revision and db.execute(text('''select 1 from t_aps_task_schedule_task src
        where src.c_task_id=:source and (src.c_task_status<>'dispatched' or src.b_frozen or exists (
            select 1 from t_mes_actual_execution e where e.c_event_type in ('started','report','completed','paused','scrap')
            and (e.c_task_id=src.c_task_id or (src.j_schedule_details->'executionSourceTaskIds') ? e.c_task_id::text)))'''),
        {'source':revision['sourceTaskId']}).scalar():
        return '原 MES 派工已进入执行，请核对实际生产位置后重排'
    start,end=row['d_plan_start_time'],row['d_plan_end_time']
    setup=datetime.fromisoformat(details['setupStart']) if details.get('setupStart') else start
    service=ConstraintService(db,setup,max(1,ceil((end-setup).total_seconds()/60)))
    if service.unavailable_blocks(row['c_resource_id']):
        return '派工时段与当前检修或设备故障重叠'
    blocks=service.calendar_blocks(row)
    segments=[(datetime.fromisoformat(s['start']),datetime.fromisoformat(s['end']))
              for s in details.get('workSegments') or []]
    # Older tasks lack stored segments. Their endpoints still have to be on shift.
    if not segments:
        segments=[(start,start),(end,end)]
    for left,right in segments:
        a=(left-setup).total_seconds()/60
        b=(right-setup).total_seconds()/60
        if any((begin<b and a<finish) or (a==b and begin<a<finish) for begin,finish in blocks):
            return '任务加工时段与当前设备班次不符，请重新排程'
    return None


def push_mes(payload,db,user):
    db.execute(text("select pg_advisory_xact_lock_shared(hashtext('aps:erp-order-lines'))"))
    version=payload.get('scheduleVersionId')
    if not isinstance(version,str) or not version:
        raise HTTPException(422,detail={'code':'VERSION_REQUIRED','message':'必须指定排产版本'})
    batch=payload.get('batchId',new_id('mesbatch'))
    requested=payload.get('taskIds',[])
    if requested is None:requested=[]
    if not isinstance(batch,str) or not batch or len(batch)>128 or not isinstance(requested,list) or any(not isinstance(t,str) or not t for t in requested):
        raise HTTPException(422,detail={'code':'MES_REQUEST_INVALID','message':'batchId 和 taskIds 格式错误'})
    requested=sorted(set(requested))
    signature=hashlib.sha256(json.dumps({'version':version,'taskIds':requested},sort_keys=True).encode()).hexdigest()
    _lock_dispatch(db,version)
    prior=db.execute(text("select j_request_summary,j_response_summary from t_int_log_interface_log where c_interface_no='IF-MES-003' and c_idempotency_key=:key"),{'key':f'{version}:{batch}'}).mappings().first()
    if prior:
        original=_json(prior['j_request_summary']);stored=_json(prior['j_response_summary'])
        original_payload=original.get('payload',original)
        old_signature=original.get('payloadHash') or hashlib.sha256(json.dumps({'version':version,'taskIds':sorted(set(original_payload.get('taskIds') or []))},sort_keys=True).encode()).hexdigest()
        if signature!=old_signature:
            raise HTTPException(409,detail={'code':'MES_BATCH_PAYLOAD_CONFLICT','message':'同一batchId不能更换下发任务集合'})
        if stored.get('inProgress'):
            ids=[i['taskId'] for i in stored.get('items',[])]
            accepted=set(db.execute(text('''select t.c_task_id from t_aps_task_schedule_task t
                left join t_int_mes_dispatch_task d on d.c_schedule_version_id=t.c_schedule_version_id and d.c_task_id=t.c_task_id
                where t.c_schedule_version_id=:version and t.c_task_id=any(:ids)
                  and (d.c_status='success' or t.c_task_status in ('dispatched','running','completed'))'''),
                {'version':version,'ids':ids}).scalars())
            items=[{'taskId':tid,'status':'success' if tid in accepted else 'failed','replayed':True} for tid in ids]
            stored={**stored,'items':items,'total':len(ids),'success':len(accepted),'failed':len(ids)-len(accepted),
                'status':'success' if len(accepted)==len(ids) else 'COMPENSATION_REQUIRED',
                'compensationRequired':len(accepted)!=len(ids),'inProgress':len(accepted)!=len(ids)}
        return {**stored,'batchId':batch,'duplicate':True}
    if db.execute(text('select c_schedule_status from t_aps_version_schedule_version where c_schedule_version_id=:id'),{'id':version}).scalar()!='formal':
        raise HTTPException(409,detail={'code':'VERSION_NOT_FORMAL','message':'只有当前正式版本允许首次推送MES'})
    rows=db.execute(text(f'''select t.*,o.c_order_no,o.c_product_id,op.n_sequence_no,p.c_process_code,p.c_process_name,
        d.c_status as dispatch_status,d.c_first_batch_id,r.c_resource_code,r.c_workshop_code,r.c_timezone,r.j_capability_data,r.b_enabled as resource_enabled
        from v_aps_effective_schedule_task t join t_ord_base_production_order o on o.c_order_id=t.c_order_id
        left join t_res_base_resource r on r.c_resource_id=t.c_resource_id
        left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
        left join t_mst_route_process p on p.c_process_id=op.c_process_id
        left join lateral ({DISPATCH_FACT}) d on true
        where t.c_schedule_version_id=:version order by t.c_task_id'''),{'version':version}).mappings().all()
    if requested and set(requested)-{r['c_task_id'] for r in rows}:
        raise HTTPException(422,detail={'code':'MES_TASK_BOUNDARY_INVALID','message':'任务不存在或不属于指定排产版本'})
    dispatch_blocked = dispatch_blocks(db, rows)
    selected=[r for r in rows if not requested or r['c_task_id'] in requested]
    fresh=[];results={};unresolved=False
    for row in selected:
        tid=row['c_task_id']
        if row['dispatch_status']=='success' or row['c_task_status'] in ('dispatched','running','completed'):
            results[tid]={'taskId':tid,'status':'success','replayed':True}
        elif row['dispatch_status']:
            unresolved=True
            results[tid]={'taskId':tid,'status':'failed','batchId':row['c_first_batch_id'],'reason':'已有下发记录，请从原批次补偿核对，禁止换批次重复下发'}
        elif tid in dispatch_blocked:
            if requested or (row.get('j_schedule_details') or {}).get('processingMode') != 'outsource':
                results[tid]={'taskId':tid,'status':'failed','reason':dispatch_blocked[tid]}
        elif row.get('resource_enabled') is False and row['c_task_status'] in ('planned','ready'):
            results[tid]={'taskId':tid,'status':'failed','reason':'原设备已停用，请重新安排设备'}
        elif row['c_task_status'] in ('planned','ready'):
            calendar_issue=_dispatch_calendar_issue(db,row)
            if calendar_issue:
                results[tid]={'taskId':tid,'status':'failed','reason':calendar_issue}
            else:
                fresh.append(row)
        elif requested:
            results[tid]={'taskId':tid,'status':'failed','reason':'任务当前状态不可下发'}
    flags={'statusQueryAttempted':False,'statusQueryFailed':False,'statusQueryUnconfirmed':False}
    errors=[];comp=None
    settings=get_settings()
    if fresh and not settings.mes_base_url:
        raise HTTPException(503,detail={'code':'MES_NOT_CONFIGURED','message':'MES未配置，未执行下发'})
    if fresh:
        dispatch=_dispatch_payload(version,batch,fresh)
        comp=_reserve(db,version,batch,fresh,dispatch,payload,signature,results)
        outcomes,errors,flags=_call_mes(dispatch,settings)
        accepted,rejected,unknown,_=_complete_attempt(db,version,batch,comp,{r['c_task_id'] for r in fresh},outcomes,flags.get('reason'))
        unresolved=unresolved or bool(unknown) or bool(rejected)
        for row in fresh:
            tid=row['c_task_id'];results[tid]={'taskId':tid,'status':'success' if tid in accepted else 'failed'}
            if tid not in accepted:results[tid]['reason']='MES明确拒绝接收' if tid in rejected else flags.get('reason') or 'MES接收状态未确认'
    items=[results[t] for t in sorted(results)]
    success=sum(i['status']=='success' for i in items);failed=len(items)-success
    status='empty' if not items else ('success' if not failed else ('COMPENSATION_REQUIRED' if unresolved else ('partial' if success else 'failed')))
    result={'batchId':batch,'status':status,'total':len(items),'success':success,'failed':failed,'items':items,
        'protocolErrors':errors,'compensationRequired':unresolved,**{k:v for k,v in flags.items() if k!='reason'}}
    if comp:result['compensationId']=comp
    if fresh:
        db.execute(text("update t_int_log_interface_log set c_request_status=:status,n_http_status=200,j_response_summary=cast(:result as jsonb) where c_interface_no='IF-MES-003' and c_idempotency_key=:key"),{'status':status,'result':json.dumps(result,ensure_ascii=False),'key':f'{version}:{batch}'})
    else:
        db.execute(text('''insert into t_int_log_interface_log
            (c_log_id,c_interface_no,c_direction,c_idempotency_key,c_business_batch_id,c_request_status,n_http_status,n_retry_count,j_request_summary,j_response_summary)
            values(:log,'IF-MES-003','OUT',:key,:batch,:status,200,0,cast(:request as jsonb),cast(:result as jsonb))'''),
            {'log':new_id('ilog'),'key':f'{version}:{batch}','batch':batch,'status':status,'request':json.dumps({'payloadHash':signature,'payload':payload},ensure_ascii=False),'result':json.dumps(result,ensure_ascii=False)})
    db.execute(text('''insert into t_aud_log_operation_log
        (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status)
        values(:log,:user,'MES_PUSH','schedule_version',:version,cast(:data as jsonb),:status)'''),
        {'log':new_id('audit'),'user':user['sub'],'version':version,'data':json.dumps(result,ensure_ascii=False),'status':status})
    db.commit()
    return result


def repush_schedule_revisions(db, version, user):
    from app.security import has_permission, scope_allows
    from app.services.adoption_baseline import lock_plan_writer

    task_ids = db.execute(text('''select c_task_id from v_aps_effective_schedule_task
        where c_schedule_version_id=:version and c_task_status in ('planned','ready')
          and j_schedule_details ? 'mesRevision' order by c_task_id'''), {'version':version}).scalars().all()
    if not task_ids:
        return {}
    try:
        if not has_permission(db,user['sub'],'MES_PUSH','write') or not scope_allows(
                db,user['sub'],'MES_PUSH',action='write',scope_type='interface',scope_value=DEFAULT_MES_INTERFACE):
            db.rollback()
            return {'mesRevisionPush':{'status':'pending','total':len(task_ids),'message':'请由有派工权限的人员推送更新'}}
        lock_plan_writer(db)
        result = push_mes({'scheduleVersionId':version,'batchId':f'plan-update:{version}',
                           'taskIds':task_ids},db,user)
        return {'mesRevisionPush':result}
    except HTTPException as error:
        db.rollback()
        return {'mesRevisionPush':{'status':'pending','total':len(task_ids),'message':error.detail.get('message')}}
    except Exception:
        logging.getLogger(__name__).exception('Failed to repush revisions for adopted schedule %s',version)
        db.rollback()
        return {'mesRevisionPush':{'status':'pending','total':len(task_ids),'message':'MES 更新未完成，请核对下发记录'}}


def retry_mes_compensation(compensation_id,db,user):
    db.execute(text("select pg_advisory_xact_lock_shared(hashtext('aps:erp-order-lines'))"))
    version=db.execute(text('select c_schedule_version_id from t_int_mes_compensation_task where c_compensation_id=:id'),{'id':compensation_id}).scalar()
    if not version:raise HTTPException(404,detail={'code':'COMPENSATION_NOT_FOUND','message':'补偿任务不存在'})
    _lock_dispatch(db,version)
    row=db.execute(text('select * from t_int_mes_compensation_task where c_compensation_id=:id'),{'id':compensation_id}).mappings().one()
    if row['c_status'] in ('success','closed'):
        return {'compensationId':compensation_id,'status':row['c_status'],'duplicate':True}
    requested=set(_json(row['j_requested_task_ids']))
    if not requested:raise HTTPException(409,detail={'code':'COMPENSATION_TASK_SET_MISSING','message':'缺少原始任务集合，禁止重试'})
    saved=_json(row['j_payload']);dispatch=saved.get('dispatch')
    if not dispatch:
        rows=db.execute(text(f'''select t.*,o.c_order_no,o.c_product_id,op.n_sequence_no,p.c_process_code
            from t_aps_task_schedule_task t join t_ord_base_production_order o on o.c_order_id=t.c_order_id
            left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
            left join t_mst_route_process p on p.c_process_id=op.c_process_id
            where t.c_schedule_version_id=:version and t.c_task_id=any(:ids) order by t.c_task_id'''),{'version':version,'ids':sorted(requested)}).mappings().all()
        if {r['c_task_id'] for r in rows}!=requested:raise HTTPException(409,detail={'code':'COMPENSATION_TASK_SET_CHANGED','message':'原任务集合不完整，禁止下发'})
        dispatch=_dispatch_payload(version,row['c_batch_id'],rows)
        first_batches=dict(db.execute(text('select c_task_id,c_first_batch_id from t_int_mes_dispatch_task where c_schedule_version_id=:version and c_task_id=any(:ids)'),{'version':version,'ids':sorted(requested)}).all())
        for task in dispatch['tasks']:task['idempotencyKey']=f"{first_batches.get(task['taskId'],row['c_batch_id'])}:{task['taskId']}"
    # Confirmed tasks and tasks that have entered execution never get POSTed again.
    known=set(db.execute(text('''select t.c_task_id from t_aps_task_schedule_task t
        left join t_int_mes_dispatch_task d on d.c_schedule_version_id=t.c_schedule_version_id and d.c_task_id=t.c_task_id
        where t.c_schedule_version_id=:version and t.c_task_id=any(:ids)
          and (d.c_status='success' or t.c_task_status in ('dispatched','running','completed'))'''),{'version':version,'ids':sorted(requested)}).scalars())
    remaining=requested-known
    settings=get_settings()
    if remaining and not settings.mes_base_url:raise HTTPException(503,detail={'code':'MES_NOT_CONFIGURED','message':'MES未配置'})
    flags={};errors=[];outcomes={tid:'success' for tid in known}
    if remaining:
        # Query the original full boundary; accepted tasks returned by MES are
        # valid even when they no longer need sending. Filter POSTs separately.
        current=db.execute(text("""select t.*,r.b_enabled as resource_enabled,r.c_resource_code,
                r.c_workshop_code,r.c_timezone,r.j_capability_data,original.id as original_id
            from unnest(cast(:ids as text[])) original(id) join v_aps_effective_schedule_task t
            on t.c_task_id=original.id or (t.j_schedule_details->'executionSourceTaskIds') ? original.id
            join t_aps_version_schedule_version v using(c_schedule_version_id)
            join t_res_base_resource r using(c_resource_id) where v.c_schedule_status='formal'"""),
            {'ids':sorted(remaining)}).mappings().all()
        blocked={tid:'任务已移出当前计划，仅核对原派工回执' for tid in remaining}
        steps=db.execute(text("""select t.c_order_id,t.c_task_id,t.c_task_status,t.n_plan_quantity,t.j_schedule_details,
                op.n_sequence_no,p.c_process_name,p.c_process_code
            from v_aps_effective_schedule_task t
            join t_aps_version_schedule_version v using(c_schedule_version_id)
            join t_ord_route_order_process op using(c_order_process_id)
            join t_mst_route_process p using(c_process_id)
            where v.c_schedule_status='formal' and t.c_order_id=any(:orders)"""),
            {'orders':sorted({r['c_order_id'] for r in current})}).mappings().all()
        route_blocks=dispatch_blocks(db,steps)
        for active in current:
            original=active['original_id']
            reason=route_blocks.get(active['c_task_id']) or _dispatch_calendar_issue(db,active)
            if reason:
                blocked[original]=reason
            else:
                blocked.pop(original,None)
        queried,errors,flags=_call_mes(dispatch,settings,query_first=True,known=known,blocked=blocked)
        outcomes.update(queried)
    accepted,rejected,unknown,status=_complete_attempt(db,version,row['c_batch_id'],compensation_id,requested,outcomes,flags.get('reason'))
    result={'compensationId':compensation_id,'status':status,'success':len(accepted),'failed':len(rejected),
        'pending':len(unknown),'protocolErrors':errors,'reason':flags.get('reason') or ('MES已确认全部接收' if status=='success' else '保留原幂等键，仅重试明确拒绝的任务')}
    db.execute(text('''insert into t_aud_log_operation_log
        (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status)
        values(:log,:user,'MES_COMPENSATION_RETRY','mes_compensation',:id,cast(:data as jsonb),:status)'''),
        {'log':new_id('audit'),'user':user['sub'],'id':compensation_id,'data':json.dumps(result,ensure_ascii=False),'status':status})
    db.commit()
    return result


def mes_receipts(payload,db,user):
    version=payload.get('scheduleVersionId');batch=payload.get('batchId');items=payload.get('items',[])
    if not isinstance(version,str) or not version or not isinstance(batch,str) or not batch or not isinstance(items,list) or any(not isinstance(i,dict) for i in items):
        raise HTTPException(422,detail={'code':'MES_RECEIPT_BOUNDARY_REQUIRED','message':'回执必须提供版本、batchId和items数组'})
    if not db.execute(text('select 1 from t_aps_version_schedule_version where c_schedule_version_id=:id'),{'id':version}).scalar():
        raise HTTPException(409,detail={'code':'MES_RECEIPT_VERSION_NOT_FOUND','message':'回执所属版本不存在'})
    prepared=[]
    for item in items:
        task=item.get('taskId');status=item.get('status','accepted')
        if not isinstance(task,str) or not task or not isinstance(status,str):
            raise HTTPException(422,detail={'code':'MES_RECEIPT_INVALID','message':'回执必须提供taskId及有效status'})
        key=str(item.get('idempotencyKey') or item.get('receiptId') or f'{version}/{batch}/{task}/{status}')
        if len(key)>255 or len(str(item.get('receiptId') or ''))>128:
            raise HTTPException(422,detail={'code':'MES_RECEIPT_INVALID','message':'回执编号过长'})
        prepared.append((resolve_mes_task_id(db,task,version,batch),key,item,status))
    # Same keys/receipt IDs serialize before checking uniqueness, avoiding 500s.
    locks={f'aps:mes-receipt:{key}' for _,key,_,_ in prepared}
    locks.update(f'aps:mes-receipt-id:{i["receiptId"]}' for _,_,i,_ in prepared if i.get('receiptId'))
    for key in sorted(locks):db.execute(text('select pg_advisory_xact_lock(hashtext(:key))'),{'key':key})
    success=failed=duplicates=0;errors=[]
    for task,key,item,status in sorted(prepared,key=lambda x:(x[0],x[1])):
        accepted=status in ACCEPTED
        normalized_status='success' if accepted else 'failed'
        existing=db.execute(text('select * from t_int_mes_receipt_fact where c_idempotency_key=:key'),{'key':key}).mappings().first()
        try:
            receipt_time=datetime.fromisoformat(str(item['receiptTime']).replace('Z','+00:00')) if item.get('receiptTime') else datetime.now(timezone.utc)
            http_status=int(item.get('httpStatus') or 0)
        except (TypeError,ValueError):
            raise HTTPException(422,detail={'code':'MES_RECEIPT_INVALID','message':'回执时间或HTTP状态格式错误'})
        if existing:
            same=(existing['c_schedule_version_id']==version and existing['c_batch_id']==batch
                and existing['c_task_id']==task and existing['c_status']==normalized_status
                and str(existing['c_external_task_id'] or '')==str(item.get('externalTaskId') or '')
                and int(existing['n_http_status'] or 0)==http_status
                and str(existing['c_reason'] or '')==str(item.get('reason') or ''))
            log=db.execute(text("select j_request_summary from t_int_log_interface_log where c_interface_no='IF-MES-004' and c_idempotency_key=:key limit 1"),{'key':key}).scalar()
            if log is not None:same=same and _json(log)==item
            if same:duplicates+=1;continue
            errors.append({'taskId':task,'code':'MES_IDEMPOTENCY_PAYLOAD_CONFLICT','reason':'同一幂等键的回执内容发生变化'});failed+=1;continue
        if item.get('receiptId') and db.execute(text('select 1 from t_int_mes_receipt_fact where c_receipt_id=:id'),{'id':str(item['receiptId'])}).scalar():
            errors.append({'taskId':task,'code':'MES_RECEIPT_ID_CONFLICT','reason':'receiptId已用于其他回执'});failed+=1;continue
        boundary=db.execute(text('''select t.c_task_status,d.c_first_batch_id,d.c_last_batch_id
            from t_aps_task_schedule_task t join t_int_mes_dispatch_task d
              on d.c_schedule_version_id=t.c_schedule_version_id and d.c_task_id=t.c_task_id
            where t.c_schedule_version_id=:version and t.c_task_id=:task'''),{'version':version,'task':task}).mappings().first()
        valid=bool(boundary and batch in (boundary['c_first_batch_id'],boundary['c_last_batch_id']) and status in ACCEPTED|REJECTED)
        if not valid:
            errors.append({'taskId':task,'code':'MES_RECEIPT_BOUNDARY_INVALID','reason':'版本、批次、任务或回执状态不合法'});failed+=1;continue
        db.execute(text('''insert into t_int_mes_receipt_fact
            (c_receipt_id,c_schedule_version_id,c_batch_id,c_task_id,c_status,c_external_task_id,n_http_status,c_reason,c_idempotency_key,d_receipt_time)
            values(:id,:version,:batch,:task,:status,:external,:http,:reason,:key,:time)'''),
            {'id':str(item.get('receiptId') or new_id('receipt')),'version':version,'batch':batch,'task':task,
             'status':normalized_status,'external':item.get('externalTaskId'),'http':http_status or None,
             'reason':item.get('reason'),'key':key,'time':receipt_time})
        acknowledge_tasks(db,version,[task] if accepted else [],[] if accepted else [task],batch)
        if accepted:success+=1
        else:failed+=1
        db.execute(text('''insert into t_int_log_interface_log
            (c_log_id,c_interface_no,c_direction,c_idempotency_key,c_business_batch_id,c_request_status,n_http_status,n_retry_count,j_request_summary,j_response_summary)
            values(:log,'IF-MES-004','IN',:key,:batch,:status,200,0,cast(:request as jsonb),cast(:response as jsonb))'''),
            {'log':new_id('ilog'),'key':key,'batch':batch,'status':normalized_status,'request':json.dumps(item,ensure_ascii=False,default=str),'response':json.dumps({'taskId':task,'status':normalized_status})})
    aggregate=db.execute(text('''select count(*) total,count(*) filter(where c_status='success') ok,
        count(*) filter(where c_status='failed') bad from t_int_mes_dispatch_task
        where c_schedule_version_id=:version and (c_first_batch_id=:batch or c_last_batch_id=:batch)'''),{'version':version,'batch':batch}).mappings().one()
    total=int(aggregate['total']);ok=int(aggregate['ok']);bad=int(aggregate['bad'])
    batch_status='success' if total and ok==total else ('pending' if total>ok+bad else ('partial' if ok else 'failed'))
    # A delayed positive receipt can finish compensation without another POST.
    db.execute(text('''update t_int_mes_compensation_task c set c_status='success',
        c_reason='MES回执已确认全部接收',d_completed_time=now(),d_update_time=now()
        where c.c_schedule_version_id=:version and c.c_batch_id=:batch and c.c_status not in ('closed','success')
        and jsonb_array_length(c.j_requested_task_ids)>0 and not exists (
            select 1 from jsonb_array_elements_text(c.j_requested_task_ids) requested(task)
            left join t_int_mes_dispatch_task d on d.c_schedule_version_id=c.c_schedule_version_id and d.c_task_id=requested.task
            where d.c_status is distinct from 'success')'''),{'version':version,'batch':batch})
    db.commit()
    return {'batchId':batch,'scheduleVersionId':version,'status':batch_status,'total':len(items),
        'success':success,'failed':failed,'duplicate':duplicates,'protocolErrors':errors}
