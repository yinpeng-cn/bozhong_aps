import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.api import scheduling
from app.api.integration import sync_orders
from app.api.orders import list_orders
from app.schemas.api import AdoptRequest, RollingReplanRequest, ScheduleRunRequest
from app.scheduling import engine
from app.services.operation_quantity import operation_plan_quantity


@pytest.mark.parametrize(('layout', 'count', 'checked', 'factors', 'expected'), [
    ('1', '4', True, [], 751),
    ('2', '4', True, ['3'], 2251),
    ('2', '4', True, ['3', '3.0'], 2251),
    ('2', '4', False, [], 3001),
    ('2', None, True, [], 3001),
    ('2', '4', True, ['2','3'], None),
    ('2', '4', True, [], None),
    ('1', '4', None, [], None),
])
def test_imposition_quantity(layout, count, checked, factors, expected):
    quantity, issue = operation_plan_quantity(3001, {'type':layout,'count':count,
        'processFlags':{'print':checked},'denominators':factors}, 'print')
    assert quantity == expected and bool(issue) == (expected is None)


def test_plan_pool_primary_and_rolling_share_operation_quantities(db, monkeypatch):
    key = 'impose-' + uuid4().hex[:12]
    now = datetime.now(timezone.utc)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=2)
    user = {'sub':'user-admin'}

    class ScheduleClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return start.astimezone(tz) if tz else start.replace(tzinfo=None)

    monkeypatch.setattr(engine, 'datetime', ScheduleClock)
    monkeypatch.setattr(scheduling, 'datetime', ScheduleClock)
    db.execute(text("update t_aps_version_schedule_version set c_schedule_status='archived' where c_schedule_status='formal'"))
    db.execute(text("""insert into t_mst_product_product(c_product_id,c_product_code,c_product_name,c_unit)
        values (:key,:key,:key,'件')"""), {'key': key})
    db.execute(text("""insert into t_mst_route_process_route(c_route_id,c_route_code,c_route_version,c_product_id)
        values (:key,:key,'V1',:key)"""), {'key': key})
    codes = [key+'-P', key+'-K']
    db.execute(text("""insert into t_res_base_resource
        (c_resource_id,c_resource_code,c_resource_name,c_workshop_code,c_timezone,j_capability_data)
        values (:key,:key,:key,'制袋车间','Asia/Shanghai',cast(:capability as jsonb))"""),
        {'key':key,'capability':json.dumps({'processCodes':codes})})
    for sequence, (code, name) in enumerate(zip(codes, ['印刷','包装']), 1):
        db.execute(text("""insert into t_mst_route_process
            (c_process_id,c_route_id,c_process_code,c_process_name,n_sequence_no,n_standard_duration,j_process_constraints)
            values (:code,:key,:code,:name,:seq,1,cast(:cfg as jsonb))"""),
            {'code':code,'key':key,'name':name,'seq':sequence,'cfg':json.dumps({
                'resourceCandidates':[key], 'resourceListRequired':True, 'ratePerHour':6000})})
    for i in range(5):
        db.execute(text("""insert into t_res_calendar_work_calendar
            (c_calendar_id,c_workshop_code,d_calendar_date,j_work_periods,b_working_day,j_exception_data)
            values (:id,'制袋车间',:day,'[{"start":"09:00","end":"17:00"}]',true,'{"type":"special"}')
            on conflict(c_workshop_code,d_calendar_date) do update set j_work_periods=excluded.j_work_periods,
            b_working_day=true,j_exception_data=excluded.j_exception_data"""),
            {'id':key+str(i), 'day':start.date()+timedelta(days=i)})

    order = {'orderId':key,'orderNo':key,'productId':key,'routeId':key,'orderQuantity':3001,'quantityUnit':'件',
             'orderTime':now.isoformat(),'customerDueTime':(start+timedelta(days=6)).isoformat(),
             'materialReadyStatus':'READY','businessStatus':'4','sourceUpdateTime':now.isoformat(),
             'imposition':{'type':'1','count':'4','processFlags':{codes[0]:True,codes[1]:False}}}
    assert sync_orders({'batchId':key,'items':[order]}, db, user)['created'] == 1
    db.execute(text("update t_ord_base_production_order set b_locked=true where c_order_id=:id"), {'id':key})

    def pool_quantities():
        result = list_orders(order_ids=[key], stage_status=None, page=1, page_size=20,
                             include_readiness=False, db=db, user=user)
        item, = result['items']
        assert item['n_order_quantity'] == 3001
        return [step['quantity'] for step in item['operationPlanQuantities']]

    def scheduled_quantities(version):
        return [(row['n_plan_quantity'], row['j_schedule_details']['processingMinutes'])
            for row in db.execute(text("""select t.* from t_aps_task_schedule_task t
            join t_ord_route_order_process op using(c_order_process_id)
            where c_schedule_version_id=:v and t.c_order_id=:id order by op.n_sequence_no"""),
            {'v':version,'id':key}).mappings()]

    assert pool_quantities() == [751,3001]
    primary = scheduling.schedule(ScheduleRunRequest(order_ids=[key]), db, user)
    assert primary['scheduledOrderIds'] == [key], primary['conflicts']
    formal = primary['scheduleVersionId']
    assert scheduled_quantities(formal) == [(751,8),(3001,31)]
    adopt = scheduling.adopt(formal, AdoptRequest(expected_version=1), db, user)
    assert adopt['status'] == 'formal'

    order['sourceUpdateTime'] = (now+timedelta(seconds=1)).isoformat()
    order['imposition'].update(type='2', denominators=['3'])
    assert sync_orders({'batchId':key+'-mixed','items':[order]}, db, user)['updated'] == 1
    assert pool_quantities() == [2251,3001]
    preview = scheduling.replan_rolling(RollingReplanRequest(schedule_version_id=formal, preview=True), db, user)
    assert preview['remainingQuantity'] == 5252
    rolled = scheduling.replan_rolling(RollingReplanRequest(schedule_version_id=formal,
        selection_token=preview['selectionToken']), db, user)
    assert scheduled_quantities(rolled['scheduleVersionId']) == [(2251,23),(3001,31)]
    assert scheduled_quantities(formal) == [(751,8),(3001,31)]
