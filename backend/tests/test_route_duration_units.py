from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db.session import SessionLocal
from app.main import app
from app.services.duration import duration_to_minutes


def test_duration_conversion_is_explicit_and_canonical():
    assert duration_to_minutes(30, "minute") == 30
    assert duration_to_minutes(2, "hour") == 120
    assert duration_to_minutes(60, "piece/hour") == 1


def test_route_sync_converts_external_unit_to_minutes():
    client = TestClient(app)
    login = client.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'admin'})
    assert login.status_code == 200
    headers = {'Authorization': f"Bearer {login.json()['accessToken']}"}
    suffix = uuid4().hex[:10]
    route_id, process_id = f'UNIT-ROUTE-{suffix}', f'UNIT-PROCESS-{suffix}'
    try:
        response = client.post('/api/v1/integration/erp/routes/sync', headers=headers, json={
            'batchId': f'UNIT-BATCH-{suffix}',
            'items': [{
                'routeId': route_id,
                'routeCode': route_id,
                'routeVersion': '1',
                'productId': f'UNIT-PRODUCT-{suffix}',
                'sourceUpdateTime': '2026-10-26T10:00:00+08:00',
                'processes': [{
                    'processId': process_id,
                    'processCode': 'UNIT-PROC',
                    'processName': '小时单位测试',
                    'sequenceNo': 1,
                    'standardDuration': 2,
                    'durationUnit': 'hour',
                    'resourceCandidates': ['WC-01'],
                }],
            }],
        })
        assert response.status_code == 200, response.text
        with SessionLocal() as db:
            row = db.execute(text('select n_standard_duration,c_duration_unit,j_process_constraints from t_mst_route_process where c_process_id=:id'), {'id': process_id}).mappings().one()
        assert float(row['n_standard_duration']) == 120
        assert row['c_duration_unit'] == 'minute'
        assert row['j_process_constraints']['durationSourceUnit'] == 'hour'
        assert row['j_process_constraints']['resourceCandidates'] == ['WC-01']
    finally:
        with SessionLocal() as db:
            db.execute(text('delete from t_mst_route_process where c_process_id=:id'), {'id': process_id})
            db.execute(text('delete from t_mst_route_process_route where c_route_id=:id'), {'id': route_id})
            db.commit()


def test_manual_route_save_converts_ui_rate_before_scheduler_reads_it():
    client = TestClient(app)
    login = client.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'admin'})
    assert login.status_code == 200
    headers = {'Authorization': f"Bearer {login.json()['accessToken']}"}
    suffix = uuid4().hex[:10]
    route_id = f'UI-UNIT-ROUTE-{suffix}'
    try:
        response = client.post('/api/v1/aps/routes', headers=headers, json={
            'routeId': route_id,
            'routeCode': route_id,
            'productId': f'UI-UNIT-PRODUCT-{suffix}',
            'routeData': {'structure': ['印刷'], 'processes': [{
                'processId': f'{route_id}-OP-001', 'processCode': 'OP-001',
                'processName': '印刷', 'sequenceNo': 1,
                'standardDuration': 60, 'durationUnit': 'piece/hour',
            }]},
        })
        assert response.status_code == 200, response.text
        with SessionLocal() as db:
            row = db.execute(text('select n_standard_duration,c_duration_unit,j_process_constraints from t_mst_route_process where c_route_id=:id'), {'id': route_id}).mappings().one()
        assert float(row['n_standard_duration']) == 1
        assert row['c_duration_unit'] == 'minute'
        assert row['j_process_constraints']['durationSourceUnit'] == 'piece/hour'
    finally:
        with SessionLocal() as db:
            db.execute(text('delete from t_mst_route_process where c_route_id=:id'), {'id': route_id})
            db.execute(text('delete from t_mst_route_process_route where c_route_id=:id'), {'id': route_id})
            db.commit()
