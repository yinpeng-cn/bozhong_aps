from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.api import integration_sync, scheduling
from app.api.pagination import PublicPage
from app.schemas.api import AdoptRequest, RollingReplanRequest, ScheduleRunRequest
from app.scheduling import engine
from app.scheduling.mes_intake import confirm_mes_intake, intake_candidates
from app.services import mes_openapi_reports
from app.services.mes_openapi_reports import _source_key, confirm_report, list_reports, report_candidates, stage_reports


def test_mes_intake_skips_prior_operations_and_protects_the_estimated_handoff(db, monkeypatch):
    key = 'intake-' + uuid4().hex[:12]
    order = f'{key}-line'
    user = {'sub':'user-admin'}
    now = datetime(2026, 12, 5, 1, 30, tzinfo=timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(scheduling, 'datetime', Clock)
    monkeypatch.setattr(engine, 'datetime', Clock)
    monkeypatch.setattr(mes_openapi_reports, 'datetime', Clock)
    db.execute(text("update t_aps_version_schedule_version set c_schedule_status='archived' where c_schedule_status='formal'"))
    db.execute(text("""insert into t_mst_product_product(c_product_id,c_product_code,c_product_name,c_unit)
        values (:id,:id,:id,'件')"""), {'id':key})
    db.execute(text("""insert into t_mst_route_process_route(c_route_id,c_route_code,c_route_version,c_product_id)
        values (:id,:id,'V1',:id)"""), {'id':key})
    for seq in range(1, 4):
        process = f'{key}-{seq}'
        db.execute(text("""insert into t_mst_route_process
            (c_process_id,c_route_id,c_process_code,c_process_name,n_sequence_no,n_standard_duration,j_process_constraints)
            values (:process,:route,:process,:process,:seq,:minutes,jsonb_build_object('toolingOptional',true))"""),
            {'process':process,'route':key,'seq':seq,'minutes':0 if seq==1 else 100})
        if seq>1:
            db.execute(text("""insert into t_res_base_resource
                (c_resource_id,c_resource_code,c_resource_name,c_workshop_code,j_capability_data)
                values (:process,:process,:process,'制袋车间',jsonb_build_object('processCodes',array[cast(:code as text)]))"""),
                {'process':process,'code':process})
    for offset in range(3):
        db.execute(text("""insert into t_res_calendar_work_calendar
            (c_calendar_id,c_workshop_code,d_calendar_date,j_work_periods,b_working_day,j_exception_data)
            values (:id,'制袋车间',:date,'[{"start":"08:00","end":"10:00"}]',true,'{"type":"special"}')
            on conflict(c_workshop_code,d_calendar_date) do update set j_work_periods=excluded.j_work_periods,
                b_working_day=true,j_exception_data=excluded.j_exception_data"""),
            {'id':f'{key}-{offset}','date':now.date()+timedelta(days=offset)})
    db.execute(text("""insert into t_ord_base_production_order
        (c_order_id,c_order_no,c_product_id,c_customer_id,c_order_status,n_order_quantity,c_quantity_unit,
         b_locked,c_material_ready_status,c_route_id,c_erp_source_header)
        values (:order,:key,:key,'','pending_schedule',1000,'件',false,'READY',:key,:header)"""),
        {'order':order,'key':key,'header':key})
    report = {'reportCode':key,'manufactureOrderId':key,'manufactureOrderCode':key,
              'itemId':key,'itemCode':key,'processId':key+'-2','processCode':key+'-2',
              'saleOrderCode':'现货','voucherDate':now.date().isoformat(),'qty':'400'}
    stage_reports(db, [report], complete=False)
    source = _source_key(report)
    assert not report_candidates(db, source, user['sub'])['intakeTarget']
    assert [row['orderId'] for row in intake_candidates(db,user['sub'],[order])] == [order]
    assert confirm_mes_intake(db,user['sub'],[order]) == {'orderIds':[order]}
    db.commit()
    assert order not in {row['orderId'] for row in intake_candidates(db,user['sub'])}
    assert not report_candidates(db, source, 'no-report-grant')['intakeTarget']
    assert report_candidates(db, source, user['sub'])['intakeTarget']['orderId'] == order
    booked = confirm_report(db, source, None, None, user, order_id=order)
    assert not booked['duplicate'] and booked['orderProcessId']
    assert confirm_report(db, source, None, None, user, order_id=order)['duplicate']
    readiness = scheduling.schedule_readiness([order],db,user,formal_task_ids=None)['items'][0]
    assert readiness['ready'], readiness
    progress = readiness['mesInProgress']
    assert progress['completedBefore'] == [key+'-1']
    assert (progress['sequence'],progress['actualQuantity'],progress['remainingQuantity'],progress['remainingMinutes']) == (2,400,600,60)
    finish = now + timedelta(hours=1)
    assert datetime.fromisoformat(progress['estimatedFinishAt']) == finish

    first = scheduling.schedule(ScheduleRunRequest(order_ids=[order],require_ready=True),db,user)
    assert first['scheduledOrderIds'] == [order], first['conflicts']
    second = {**report,'reportCode':key+'-second','qty':'100'}
    third = {**report,'reportCode':key+'-third','qty':'50'}
    stage_reports(db, [second, third], complete=False)
    db.commit()
    with pytest.raises(HTTPException) as stale, db.begin_nested():
        scheduling.adopt(first['scheduleVersionId'],AdoptRequest(expected_version=1),db,user)
    assert stale.value.detail['code'] == 'CANDIDATE_BASELINE_STALE'

    result = scheduling.schedule(ScheduleRunRequest(source_version_id=first['scheduleVersionId'],require_ready=True),db,user)
    assert result['scheduledOrderIds'] == [order], result['conflicts']
    version = result['scheduleVersionId']
    sequence, start, details = db.execute(text("""select p.n_sequence_no,t.d_plan_start_time,t.j_schedule_details
        from t_aps_task_schedule_task t join t_ord_route_order_process p using(c_order_process_id)
        where t.c_schedule_version_id=:version and t.c_order_id=:order"""),
        {'version':version,'order':order}).one()
    assert sequence == 3
    finish -= timedelta(minutes=15)
    assert start >= finish
    assert datetime.fromisoformat(details['routeHandoffAt']) == finish
    assert details['mesInProgress']['actualQuantity'] == 550
    assert not confirm_report(db, _source_key(third), None, None, user, order_id=order)['duplicate']
    scheduling.adopt(version,AdoptRequest(expected_version=1),db,user)
    assert not intake_candidates(db,user['sub'],[order])
    total = list_reports(db,1,1,user['sub'],inbox_only=True)['total']
    used = [item for item in list_reports(db,1,total,user['sub'],inbox_only=True)['items']
            if item['report'].get('manufactureOrderId') == key]
    assert len(used) == 3 and {item['status'] for item in used} == {'scheduled','imported'}
    source2 = _source_key(second)
    target = report_candidates(db, source2, user['sub'])['intakeTarget']
    assert target['orderProcessId'] == booked['orderProcessId']
    assert not confirm_report(db, source2, None, None, user, order_id=order)['duplicate']
    logs = integration_sync.mes_report_logs(PublicPage(search=key), db, user)
    assert logs['total'] == 3 and sum(row['reportQuantity'] for row in logs['items']) == 550
    assert all(row['processCode'] == key+'-2' and row['versionNo'] is None for row in logs['items'])
    assert not integration_sync.mes_report_logs(PublicPage(search=key), db, {'sub':'no-report-grant'})['total']

    rolled = scheduling.replan_rolling(RollingReplanRequest(schedule_version_id=version),db,user)
    next_start, next_progress = db.execute(text("""select d_plan_start_time,j_schedule_details->'mesInProgress' from t_aps_task_schedule_task
        where c_schedule_version_id=:version and c_order_id=:order"""),
        {'version':rolled['scheduleVersionId'],'order':order}).one()
    assert next_start >= finish
    assert next_progress['actualQuantity'] == 550
