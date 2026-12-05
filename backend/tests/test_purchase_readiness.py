from datetime import datetime, timedelta, timezone
from uuid import uuid4

import json

import pytest
from sqlalchemy import text

from app.api.integration_sync import full_sync
from app.api.orders import material_exception, material_readiness
from app.api.scheduling import schedule_readiness
from app.services.material_status import material_allows_schedule, purchase_readiness


def supply(requested, received, date):
    return dict(requestedQuantity=requested, receivedQuantity=received,
                availableQuantity=received, expectedQuantity=requested, arrivalTime=date)


def material(code, required, *supplies):
    return dict(materialCode=code, requiredQuantity=required, purchases=list(supplies))


def test_multiple_arrivals_only_count_the_unreceived_balance():
    first, second, last = (f'2026-12-{day}T09:30:00+08:00' for day in (10, 11, 12))
    parts = [material('M', 100, supply(80, 60, first), supply(30, 0, second), supply(50, 0, last)),
             material('N', 10, supply(10, 0, last))]
    result = purchase_readiness(parts, as_of=datetime.fromisoformat('2026-12-04T00:00:00+08:00'))
    row = result['items'][0]
    assert (row['availableQuantity'], row['expectedQuantity'], row['shortage']) == (60, 160, 40)
    assert row['arrivalTimes'] == [first, second, last] and row['coveredAt'] == second
    assert result['status'] == 'EXPECTED' and result['expectedArrivalTime'] == last
    assert material_allows_schedule(dict(c_material_ready_status='EXPECTED', d_expected_arrival_time=last))
    assert not material_allows_schedule(dict(c_material_ready_status='EXPECTED', d_expected_arrival_time=None))


@pytest.mark.parametrize(('parts','status'), [
    ([], 'UNKNOWN'),
    ([material('M', 100)], 'SHORTAGE'),
    ([material('M', 100, supply(90, 80, '2026-12-11T09:00:00+08:00'))], 'SHORTAGE'),
    ([material('M', 100, supply(100, 80, None))], 'SHORTAGE'),
    ([material('M', 100, supply(100, 0, '2026-12-11T09:00:00+08:00')), material('N', 10)], 'SHORTAGE'),
    ([material('M', 100, supply(120, 105, '2026-12-11T09:00:00+08:00'))], 'READY'),
])
def test_only_a_fully_covered_shortage_has_a_release_time(parts, status):
    result = purchase_readiness(parts)
    assert result['status'] == status and result['expectedArrivalTime'] is None


def test_order_sync_refresh_and_release_use_the_same_purchase_facts(db):
    user = {'sub':'user-admin'}
    oid = uuid4().hex
    now = datetime.now(timezone.utc)
    eta = (now + timedelta(days=2)).replace(microsecond=0).isoformat()
    def refresh(i, parts):
        source = (now + timedelta(seconds=i)).isoformat()
        order = dict(orderId=oid, orderNo=oid, orderLineNo='1', productId=oid, customerId=oid,
                     orderQuantity=500, quantityUnit='件', plannedFinishTime=eta,
                     materialReadyStatus='UNKNOWN', sourceUpdateTime=source, businessStatus='3',
                     purchaseMaterials=parts)
        payload = dict(batchId=f'{oid}-{i}', ordersComplete=True, syncScope='orders',
                       sourceUpdatedAt=source, entities={'orders':[order]})
        full_sync(payload, db, user)
        assert full_sync(payload, db, user)['duplicate']
        # The fixture's outer transaction keeps ON COMMIT DROP tables across requests.
        db.execute(text('drop table pg_temp.erp_prior_materials'))
        return material_readiness(oid, db, user)

    expected = [material('M', 500, supply(500, 120, eta))]
    result = refresh(10, expected)
    assert result['status'] == result['systemStatus'] == 'EXPECTED'
    assert result['expectedArrivalTime'] == datetime.fromisoformat(eta)
    result = refresh(11, [material('M', 500, supply(500, 500, eta))])
    assert result['status'] == 'READY' and result['expectedArrivalTime'] is None
    result = refresh(12, [])
    assert result['status'] == 'UNKNOWN' and result['items'] == []
    manual_eta = (now + timedelta(days=1)).isoformat()
    material_exception(oid, dict(reason='现场备料', expectedArrivalTime=manual_eta), db, user)
    result = refresh(13, expected)
    assert result['manualRelease'] and result['status'] == 'READY' and result['systemStatus'] == 'EXPECTED'
    assert result['expectedArrivalTime'] == datetime.fromisoformat(manual_eta)
    material_exception(oid, {'enabled':False}, db, user)
    saved = db.execute(text('select * from t_ord_base_production_order where c_order_id=:id'), {'id':oid}).mappings().one()
    assert saved['c_material_ready_status'] == 'EXPECTED' and saved['d_expected_arrival_time'] == datetime.fromisoformat(eta)


def test_unresolved_legacy_order_never_inherits_other_lines_receipts(db):
    from app.api.integration import sync_orders
    oid = uuid4().hex
    user = {'sub':'user-admin'}
    now = datetime.now(timezone.utc)
    order = dict(orderId=oid, orderNo=oid, orderLineNo='1', productId=oid, customerId='',
                 orderQuantity=500, quantityUnit='件', customerDueTime=now.isoformat(),
                 materialReadyStatus='READY', sourceUpdateTime=now.isoformat())
    sync_orders({'batchId':oid, 'items':[order]}, db, user)
    review = dict(orderId=oid, orderNo=oid, membershipOnly=True, identityReview=['1','2'],
                  purchaseIdentityUnresolved=True, sourceUpdateTime=(now+timedelta(seconds=1)).isoformat())
    sync_orders({'batchId':oid+'-review', 'items':[review]}, db, user)
    result = material_readiness(oid, db, user)
    assert result['identityUnresolved'] and result['status'] == 'UNKNOWN' and not result['items']


def test_arrival_expires_without_a_receipt_and_future_supply_can_still_cover(db):
    order = 'K3-' + uuid4().hex
    user = {'sub':'user-admin'}
    now = datetime.now(timezone.utc)
    past, later = (now - timedelta(days=2)).isoformat(), (now + timedelta(days=2)).isoformat()
    parts = [material('M', 500, supply(500, 0, past), supply(500, 0, later))]
    for as_of, expected in ((now - timedelta(days=3), past), (now, later), (now + timedelta(days=3), None)):
        summary = purchase_readiness(parts, as_of=as_of)
        assert summary['expectedArrivalTime'] == expected
        sql_eta = db.execute(text('select aps_future_purchase_eta(cast(:parts as jsonb), :as_of)'),
                             {'parts':json.dumps(parts), 'as_of':as_of}).scalar()
        assert sql_eta == (datetime.fromisoformat(expected) if expected else None)

    parts[0]['purchases'].pop()
    db.execute(text("""insert into t_ord_base_production_order
        (c_order_id,c_order_no,c_order_line_no,c_customer_id,c_product_id,n_order_quantity,c_quantity_unit,
         c_material_ready_status,d_expected_arrival_time,j_purchase_materials,b_locked,c_order_status)
        values (:id,:id,'1','',:id,500,'件','EXPECTED',:old,cast(:parts as jsonb),true,'locked')"""),
        {'id':order, 'old':past, 'parts':json.dumps(parts)})
    facts = material_readiness(order, db, user)
    assert facts['status'] == 'SHORTAGE' and facts['expectedArrivalTime'] is None
    row, = facts['items']
    assert (row['availableQuantity'], row['shortage'], row['overdueQuantity']) == (0, 500, 500)
    preflight, = schedule_readiness([order], db, user)['items']
    assert not preflight['ready'] and preflight['reasonCode'] == 'MATERIAL_NOT_READY'

    parts[0]['purchases'][0] = supply(500, 500, past)
    db.execute(text("""update t_ord_base_production_order set
        c_material_ready_status='READY',d_expected_arrival_time=null,j_purchase_materials=cast(:parts as jsonb)
        where c_order_id=:id"""), {'id':order, 'parts':json.dumps(parts)})
    facts = material_readiness(order, db, user)
    assert facts['status'] == 'READY' and facts['expectedArrivalTime'] is None
    assert facts['items'][0]['overdueQuantity'] == facts['items'][0]['shortage'] == 0
