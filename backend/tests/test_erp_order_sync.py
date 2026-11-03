from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db.session import SessionLocal
from app.main import app


def test_erp_order_sync_is_single_write_and_protects_source_time():
    client = TestClient(app)
    login = client.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'admin'})
    assert login.status_code == 200
    headers = {'Authorization': f"Bearer {login.json()['accessToken']}"}
    order_id = f'ERP-SYNC-{uuid4().hex[:10]}'

    def payload(source_time, quantity):
        return {
            'batchId': f'BATCH-{uuid4().hex[:8]}',
            'items': [{
                'orderId': order_id,
                'orderNo': order_id,
                'orderLineNo': '1',
                'customerId': 'C-ERP-SYNC',
                'productId': 'P-ERP-SYNC',
                'orderQuantity': quantity,
                'quantityUnit': '件',
                'customerDueTime': '2026-11-01T10:00:00+08:00',
                'materialReadyStatus': 'UNKNOWN',
                'sourceUpdateTime': source_time,
            }],
        }

    try:
        created = client.post('/api/v1/integration/erp/orders/sync', headers=headers,
                              json=payload('2026-10-20T10:00:00+08:00', 10))
        assert created.status_code == 200
        assert created.json()['created'] == 1

        old = client.post('/api/v1/integration/erp/orders/sync', headers=headers,
                          json=payload('2026-10-19T10:00:00+08:00', 99))
        assert old.status_code == 200
        assert old.json()['ignored'] == 1

        new = client.post('/api/v1/integration/erp/orders/sync', headers=headers,
                          json=payload('2026-10-21T10:00:00+08:00', 12))
        assert new.status_code == 200
        assert new.json()['updated'] == 1

        with SessionLocal() as db:
            row = db.execute(text("""select count(*) as count, n_order_quantity
                from t_ord_base_production_order where c_order_id=:id group by n_order_quantity"""),
                             {'id': order_id}).mappings().all()
        assert len(row) == 1
        assert row[0]['count'] == 1
        assert float(row[0]['n_order_quantity']) == 12
    finally:
        with SessionLocal() as db:
            db.execute(text('delete from t_ord_material_readiness_detail where c_order_id=:id'), {'id': order_id})
            db.execute(text('delete from t_ord_route_order_process where c_order_id=:id'), {'id': order_id})
            db.execute(text('delete from t_ord_base_production_order where c_order_id=:id'), {'id': order_id})
            db.commit()


def test_erp_order_sync_batch_is_idempotent_and_rejects_payload_change():
    client = TestClient(app)
    login = client.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'admin'})
    assert login.status_code == 200
    headers = {'Authorization': f"Bearer {login.json()['accessToken']}"}
    suffix = uuid4().hex[:10]
    order_id = f'ERP-IDEMP-{suffix}'
    batch_id = f'ERP-IDEMP-BATCH-{suffix}'
    body = {
        'batchId': batch_id,
        'items': [{
            'orderId': order_id,
            'orderNo': order_id,
            'orderLineNo': '1',
            'customerId': f'C-IDEMP-{suffix}',
            'productId': f'P-IDEMP-{suffix}',
            'orderQuantity': 8,
            'quantityUnit': '件',
            'customerDueTime': '2026-11-01T10:00:00+08:00',
            'materialReadyStatus': 'UNKNOWN',
            'sourceUpdateTime': '2026-10-20T10:00:00+08:00',
        }],
    }
    try:
        first = client.post('/api/v1/integration/erp/orders/sync', headers=headers, json=body)
        assert first.status_code == 200
        assert first.json()['created'] == 1 and first.json().get('duplicate') is None

        replay = client.post('/api/v1/integration/erp/orders/sync', headers=headers, json=body)
        assert replay.status_code == 200
        assert replay.json()['duplicate'] is True
        assert replay.json()['created'] == 1

        changed = {**body, 'items': [{**body['items'][0], 'orderQuantity': 99}]}
        conflict = client.post('/api/v1/integration/erp/orders/sync', headers=headers, json=changed)
        assert conflict.status_code == 409
        assert conflict.json()['detail']['code'] == 'ERP_ORDER_IDEMPOTENCY_PAYLOAD_CONFLICT'

        with SessionLocal() as db:
            quantity, count = db.execute(text("""
                select max(n_order_quantity), count(*)
                from t_ord_base_production_order where c_order_id=:id
            """), {'id': order_id}).one()
        assert float(quantity) == 8 and count == 1
    finally:
        with SessionLocal() as db:
            db.execute(text('delete from t_int_log_interface_log where c_business_batch_id=:batch'), {'batch': batch_id})
            db.execute(text('delete from t_ord_material_readiness_detail where c_order_id=:id'), {'id': order_id})
            db.execute(text('delete from t_ord_route_order_process where c_order_id=:id'), {'id': order_id})
            db.execute(text('delete from t_ord_base_production_order where c_order_id=:id'), {'id': order_id})
            db.commit()


def test_erp_order_sync_rejects_invalid_quantity_and_due_time_as_422():
    client = TestClient(app)
    login = client.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'admin'})
    assert login.status_code == 200
    headers = {'Authorization': f"Bearer {login.json()['accessToken']}"}
    base = {
        'batchId': f'ERP-INVALID-{uuid4().hex[:10]}',
        'items': [{
            'orderId': f'ERP-INVALID-ORDER-{uuid4().hex[:10]}',
            'customerId': 'C-INVALID', 'productId': 'P-INVALID',
            'orderQuantity': 1, 'quantityUnit': '件',
            'customerDueTime': '2026-11-01T10:00:00+08:00',
            'materialReadyStatus': 'UNKNOWN',
            'sourceUpdateTime': '2026-10-20T10:00:00+08:00',
        }],
    }
    bad_quantity = {**base, 'items': [{**base['items'][0], 'orderQuantity': 'not-a-number'}]}
    response = client.post('/api/v1/integration/erp/orders/sync', headers=headers, json=bad_quantity)
    assert response.status_code == 422 and response.json()['detail']['code'] == 'ERP_ORDER_INVALID'
    bad_due = {**base, 'batchId': f'ERP-INVALID-DUE-{uuid4().hex[:10]}', 'items': [{**base['items'][0], 'customerDueTime': '2026/11/01'}]}
    response = client.post('/api/v1/integration/erp/orders/sync', headers=headers, json=bad_due)
    assert response.status_code == 422 and response.json()['detail']['code'] == 'ERP_ORDER_DUE_TIME_INVALID'
