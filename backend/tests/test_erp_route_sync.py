from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db.session import SessionLocal
from app.main import app


def test_erp_route_sync_reports_created_updated_ignored_and_keeps_newest_source():
    client = TestClient(app)
    login = client.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'admin'})
    assert login.status_code == 200
    headers = {'Authorization': f"Bearer {login.json()['accessToken']}"}
    suffix = uuid4().hex[:10]
    route_id, process_id = f'ERP-ROUTE-{suffix}', f'ERP-PROCESS-{suffix}'

    def payload(source_time, duration):
        return {
            'batchId': f'ROUTE-BATCH-{uuid4().hex[:8]}',
            'items': [{
                'routeId': route_id,
                'routeCode': route_id,
                'routeVersion': '1',
                'productId': f'ERP-PRODUCT-{suffix}',
                'sourceUpdateTime': source_time,
                'processes': [{
                    'processId': process_id,
                    'processCode': f'ERP-PROC-{suffix}',
                    'processName': '同步测试工序',
                    'sequenceNo': 1,
                    'standardDuration': duration,
                }],
            }],
        }

    try:
        created = client.post('/api/v1/integration/erp/routes/sync', headers=headers,
                              json=payload('2026-10-20T10:00:00+08:00', 30))
        assert created.status_code == 200
        assert created.json()['created'] == 2

        old = client.post('/api/v1/integration/erp/routes/sync', headers=headers,
                          json=payload('2026-10-19T10:00:00+08:00', 99))
        assert old.status_code == 200
        assert old.json()['ignored'] == 2
        assert old.json()['updated'] == 0

        new = client.post('/api/v1/integration/erp/routes/sync', headers=headers,
                          json=payload('2026-10-21T10:00:00+08:00', 45))
        assert new.status_code == 200
        assert new.json()['updated'] == 2

        with SessionLocal() as db:
            route = db.execute(text("select d_source_update_time from t_mst_route_process_route where c_route_id=:id"), {'id': route_id}).scalar()
            duration = db.execute(text("select n_standard_duration from t_mst_route_process where c_process_id=:id"), {'id': process_id}).scalar()
        assert route.isoformat().startswith('2026-10-21T10:00:00')
        assert float(duration) == 45
    finally:
        with SessionLocal() as db:
            db.execute(text('delete from t_mst_route_process where c_process_id=:id'), {'id': process_id})
            db.execute(text('delete from t_mst_route_process_route where c_route_id=:id'), {'id': route_id})
            db.commit()
