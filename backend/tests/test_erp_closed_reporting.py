"""Run against a migrated test PostgreSQL database with APS_TEST_DATABASE_URL set."""
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.api.integration import sync_orders
from app.api.integration_sync import mes_report_logs
from app.api.pagination import PublicPage
from app.api.scheduling import adopt, adoption_preview
from app.schemas.api import AdoptRequest
from app.services.mes_execution import receive_mes_event
from app.services.mes_openapi_reports import _source_key, confirm_report, list_reports, report_candidates, stage_reports


def test_closed_line_rejects_new_vouchers_and_events_but_replays_existing_event(db):
    # Archived dispatched tasks remain reportable while their order line is open.
    # The third sibling never had a scheduled task.
    key = uuid4().hex
    user = {'sub': 'user-admin'}
    now = datetime.now(timezone.utc)
    db.execute(text("""insert into t_aps_version_schedule_version
        (c_schedule_version_id,c_schedule_version_no,c_schedule_version_type,c_schedule_status,
         c_data_baseline_id,c_rule_version_id,c_created_by,d_adopted_time)
        values(:key,:key,'candidate','archived',:key,:key,'user-admin',now())"""), {'key': key})
    db.execute(text("""insert into t_mst_route_process_route
        (c_route_id,c_route_code,c_route_version,c_product_id) values(:key,:key,'v1',:key)"""), {'key': key})
    db.execute(text("""insert into t_mst_route_process
        (c_process_id,c_route_id,c_process_code,c_process_name,n_sequence_no) values(:key,:key,:key,'印刷',1)"""), {'key': key})

    def close_line(line):
        sync_orders({'batchId': 'close-' + line, 'items': [{'orderId': line, 'statusOnly': True,
                    'businessStatus': '5', 'sourceUpdateTime': (now + timedelta(seconds=1)).isoformat()}]}, db, user)

    vouchers = []
    for suffix in ('a', 'b', 'c', 'd'):
        line = key + suffix
        params = {'line': line, 'key': key, 'header': key}
        db.execute(text("""insert into t_ord_base_production_order
            (c_order_id,c_order_no,c_customer_id,c_product_id,c_sales_order_no,n_order_quantity,c_quantity_unit,c_erp_source_header)
            values(:line,:key,:key,:key,:line,500,'件',:header)"""), params)
        vouchers.append({'reportCode': line, 'manufactureOrderId': key, 'itemId': key, 'processId': key,
                         'manufactureOrderCode': key, 'itemCode': key, 'processCode': key, 'saleOrderCode': line,
                         'qty':'10', 'qualifiedQty':'10', 'unqualifiedQty':'0', 'voucherDate':now.date().isoformat()})
        if suffix == 'c':
            close_line(line)
        if suffix in ('c','d'):
            continue
        db.execute(text("""insert into t_ord_route_order_process
            (c_order_process_id,c_order_id,c_route_id,c_process_id,n_sequence_no) values(:line,:line,:key,:key,1)"""), params)
        db.execute(text("""insert into t_aps_task_schedule_task
            (c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_task_status,n_plan_quantity)
            values(:line,:key,:line,:line,'dispatched',500)"""), params)
        db.execute(text("""insert into t_int_mes_dispatch_task
            (c_task_id,c_schedule_version_id,c_first_batch_id,c_status) values(:line,:key,:key,'success')"""), params)

    vouchers.append({**vouchers[1], 'reportCode':'wrong-'+key, 'manufactureOrderId':'wrong-'+key})
    stage_reports(db, vouchers, complete=False)
    closed, active, unscheduled, pending, mismatched = map(_source_key, vouchers)
    assert mes_report_logs(PublicPage(search=key), db, user)['total'] == 0
    event = {'eventType':'report', 'eventId':key, 'taskId':key+'a', 'eventTime':now.isoformat(), 'reportQuantity':200}
    assert receive_mes_event(event, db, user)['actualQuantity'] == 200
    close_line(key + 'a')
    assert receive_mes_event(event, db, user)['duplicate']
    with pytest.raises(HTTPException) as late:
        receive_mes_event({**event, 'eventId':'late-'+key, 'reportQuantity':10}, db, user)
    assert late.value.status_code == 409 and late.value.detail['code'] == 'REPORT_PLAN_CHANGED'
    assert report_candidates(db, closed, user['sub'])['items'] == []
    assert report_candidates(db, unscheduled, user['sub'])['items'] == []
    assert report_candidates(db, pending, user['sub'])['items'] == []
    assert report_candidates(db, mismatched, user['sub'])['items'] == []
    assert [r['taskId'] for r in report_candidates(db, active, user['sub'])['items']] == [key+'b']
    with pytest.raises(HTTPException) as stale:
        confirm_report(db, closed, key+'a', None, user)
    assert stale.value.detail['code'] == 'REPORT_PLAN_CHANGED'
    assert confirm_report(db, active, key+'b', None, user)['actualQuantity'] == 10
    assert confirm_report(db, active, key+'b', None, user)['duplicate']
    total = list_reports(db, 1, 1, user['sub'])['total']
    inbox_total = list_reports(db, 1, 1, user['sub'], inbox_only=True)['total']
    listed = {r['sourceKey']:r for r in list_reports(db, 1, max(total, 1), user['sub'])['items']}
    assert active in listed and not {closed, unscheduled} & listed.keys()
    assert listed[pending]['reportableTaskCount'] == 0
    assert listed[pending]['report']['manufactureOrderId'] == key
    assert listed[pending]['matchIssue'] == '工单明细在 APS 尚无正式排产任务'
    assert listed[mismatched]['matchIssue'] == 'APS 未找到对应的生产工单明细'
    assert db.scalar(text('select sum(n_report_quantity) from t_mes_actual_execution where c_task_id=:line'),
                     {'line':key+'a'}) == 200

    late_time = (now - timedelta(seconds=1)).isoformat()
    completion = receive_mes_event({**event, 'eventType':'completed', 'eventId':'finish-'+key,
        'taskId':key+'b', 'eventTime':late_time, 'reportQuantity':20}, db, user)
    receive_mes_event({'eventType':'started', 'eventId':'start-'+key, 'taskId':key+'b', 'eventTime':late_time}, db, user)
    db.execute(text("""insert into t_aps_task_schedule_task
        (c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_task_status,n_plan_quantity,j_schedule_details)
        values(:copy,:version,:line,:line,'dispatched',500,cast(:details as jsonb))"""),
        {'copy':key+'-copy', 'version':key, 'line':key+'b', 'details':json.dumps({'executionSourceTaskIds':[key+'b']})})
    manual_id = 'manual-'+key
    db.execute(text("""insert into t_mes_actual_execution
        (c_event_id,c_idempotency_key,c_task_id,c_event_type,n_report_quantity,d_event_time,j_event_data)
        values(:event,:event,:task,'report',5,:at,'{"source":"aps-quantity-report"}')"""),
        {'event':manual_id, 'task':key+'b', 'at':now-timedelta(seconds=2)})
    assert list_reports(db, 1, 1, user['sub'])['total'] == total + 1
    assert list_reports(db, 1, 1, user['sub'], inbox_only=True)['total'] == inbox_total
    answer = mes_report_logs(PublicPage(1, 2, key), db, user)
    later_page = mes_report_logs(PublicPage(2, 2, key), db, user)
    assert (answer['total'], later_page['totalPages']) == (4, 2)
    imported, closed_report = answer['items']
    assert (imported['reportQuantity'], imported['reportCode'], imported['source'], imported['timeBasis']) == (
        10, key+'b', 'mes-report-openapi', 'booking')
    assert closed_report['reportQuantity'] == 200 and closed_report['eventType'] == 'report'
    assert [row['eventId'] for row in later_page['items']] == [completion['eventId'], manual_id]
    assert [row['eventType'] for row in later_page['items']] == ['completed', 'report']



def test_adoption_preview_compares_task_facts_across_versions(db):
    key = uuid4().hex
    formal, candidate, line = key+'-formal', key+'-candidate', key+'-line'
    db.execute(text("update t_aps_version_schedule_version set c_schedule_status='archived' where c_schedule_status='formal'"))
    for version, status in ((formal, 'formal'), (candidate, 'candidate')):
        db.execute(text("""insert into t_aps_version_schedule_version
            (c_schedule_version_id,c_schedule_version_no,c_schedule_version_type,c_schedule_status,
             c_rule_version_id,c_data_baseline_id,c_created_by)
            values(:id,:id,'candidate',:status,:id,:id,'user-admin')"""), {'id': version, 'status': status})
    db.execute(text("""insert into t_ord_base_production_order
        (c_order_id,c_order_no,c_customer_id,c_product_id,n_order_quantity,c_quantity_unit)
        values(:line,:key,:key,:key,500,'件')"""), {'line': line, 'key': key})
    for version, steps in ((formal, [('same', 500), ('changed', 500), ('removed', 500)]),
                           (candidate, [('same', 500), ('changed', 250), ('added', 500)])):
        for step, quantity in steps:
            db.execute(text("""insert into t_aps_task_schedule_task
                (c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_task_status,n_plan_quantity)
                values(:task,:version,:line,:step,'planned',:quantity)"""),
                {'task':version+'-'+step, 'version':version, 'line':line, 'step':step, 'quantity':quantity})

    preview = adoption_preview(candidate, db, {'sub': 'user-admin'})
    assert preview['currentVersionNo'] == formal
    assert preview['candidateVersionNo'] == candidate
    assert [preview[field] for field in ('addedTaskCount','changedTaskCount','inheritedTaskCount','removedTaskCount')] == [1, 1, 1, 1]
    assert db.scalar(text('select c_schedule_status from t_aps_version_schedule_version where c_schedule_version_id=:id'),
                     {'id':candidate}) == 'candidate'


def test_stale_rolling_candidate_recovers_only_original_selection(db):
    key = uuid4().hex
    formal, candidate = key+'-formal', key+'-candidate'
    user = {'sub': 'user-admin'}
    db.execute(text("update t_aps_version_schedule_version set c_schedule_status='archived' where c_schedule_status='formal'"))
    for version, status in ((formal, 'formal'), (candidate, 'candidate')):
        db.execute(text("""insert into t_aps_version_schedule_version
            (c_schedule_version_id,c_schedule_version_no,c_schedule_version_type,c_schedule_status,
             c_rule_version_id,c_data_baseline_id,c_created_by)
            values(:id,:id,'rolling',:status,:id,:id,'user-admin')"""), {'id': version, 'status': status})
    lines = [key+suffix for suffix in ('a', 'b', 'c')]
    for line in lines:
        db.execute(text("""insert into t_ord_base_production_order
            (c_order_id,c_order_no,c_customer_id,c_product_id,n_order_quantity,c_quantity_unit)
            values(:line,:key,:key,:key,500,'件')"""), {'line': line, 'key': key})
        for version in (formal, candidate):
            db.execute(text("""insert into t_aps_task_schedule_task
                (c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_task_status,n_plan_quantity)
                values(:task,:v,:line,:line,'planned',500)"""),
                       {'task': line if version == formal else line+'-next', 'v': version, 'line': line})

    def close(line):
        sync_orders({'batchId': 'close-'+line, 'items': [{'orderId': line, 'statusOnly': True,
                    'businessStatus': '5', 'sourceUpdateTime': datetime.now(timezone.utc).isoformat()}]}, db, user)

    def recovery():
        with pytest.raises(HTTPException) as stale:
            adopt(candidate, AdoptRequest(expected_version=1), db, user)
        assert stale.value.status_code == 409 and stale.value.detail['code'] == 'CANDIDATE_ORDERS_CHANGED'
        return stale.value.detail

    close(lines[0])
    assert recovery()['reselectRolling']  # Older candidates have no selection snapshot.
    db.execute(text("""insert into t_aud_log_operation_log
        (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status)
        values(:id,'user-admin','ROLLING_CREATE','schedule_version',:v,cast(:selection as jsonb),'success')"""),
               {'id': key, 'v': candidate, 'selection': json.dumps({'sourceVersionId': formal, 'taskIds': lines[:2]})})
    remaining = recovery()
    assert remaining['sourceVersionId'] == formal
    assert remaining['remainingTaskIds'] == remaining['remainingOrderIds'] == [lines[1]]
    close(lines[1])
    remaining = recovery()
    assert remaining['remainingTaskIds'] == remaining['remainingOrderIds'] == []
    db.execute(text("update t_aps_version_schedule_version set c_schedule_status='archived' where c_schedule_version_id=:v"),
               {'v': formal})
    assert recovery()['reselectRolling']


@pytest.mark.parametrize('reuse_line', [False, True])
def test_order_pool_refresh_preserves_material_decisions_and_membership(db, reuse_line):
    from app.api.integration_sync import full_sync

    key = uuid4().hex
    ids = [key+'a', key+'b']
    new_id = key+'c'
    now = datetime.now(timezone.utc)
    for oid in ids:
        db.execute(text("""insert into t_ord_base_production_order
            (c_order_id,c_order_no,c_order_line_no,c_customer_id,c_product_id,n_order_quantity,c_quantity_unit,
             c_material_ready_status,d_expected_arrival_time,d_source_update_time)
            values(:id,:id,'1',:key,:key,500,'件','SHORTAGE',:arrival,:previous)"""),
                   {'id':oid,'key':key,'arrival':now,'previous':now-timedelta(days=1)})
    source = (now+timedelta(seconds=10)).isoformat()
    active = {'orderId':ids[0],'orderNo':ids[0],'orderLineNo':'3','customerId':key,'productId':key,
              'orderQuantity':600,'quantityUnit':'件','plannedFinishTime':source,
              'materialReadyStatus':'UNKNOWN','sourceUpdateTime':source,'businessStatus':'3'}
    new_line = '1' if reuse_line else '2'
    new = {**active, 'orderId': new_id, 'orderLineNo': new_line, 'customerId': '',
           'sourceHeaderId': key, 'sourceEntryId': '2'}
    payload = {'batchId':key,'syncScope':'orders','sourceUpdatedAt':source,'ordersComplete':True,
               'entities':{'orders':[active, new]}}
    result = full_sync(payload,db,{'sub':'user-admin'})
    assert result['eligibleOrders'] == 2 and result['syncScope'] == 'orders'
    assert result['entities']['orders']['created'] == result['entities']['orders']['updated'] == 1
    assert full_sync(payload,db,{'sub':'user-admin'})['duplicate']
    rows = db.execute(text("""select b_source_excluded,c_material_ready_status,d_expected_arrival_time,n_order_quantity
        from t_ord_base_production_order where c_order_id=any(:ids) order by c_order_id"""),{'ids':ids}).all()
    assert rows[0] == (False,'SHORTAGE',now,600)
    assert rows[1] == (True,'SHORTAGE',now,500)
    assert db.execute(text("""select c_order_no,c_order_line_no,c_customer_id,c_erp_source_header,c_erp_source_entry
        from t_ord_base_production_order where c_order_id=:id"""), {'id': new_id}).one() == (ids[0], new_line, '', key, '2')
