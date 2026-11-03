from uuid import uuid4
from fastapi.testclient import TestClient

from app.main import app


def auth_client() -> tuple[TestClient, dict[str, str]]:
    client = TestClient(app)
    result = client.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'admin'})
    assert result.status_code == 200
    from app.db.session import SessionLocal
    from sqlalchemy import text
    from datetime import date, timedelta
    with SessionLocal() as db:
        for workshop in ('前道车间','前道'):
            for offset in range(0, 14):
                day=date.today()+timedelta(days=offset)
                db.execute(text("""insert into t_res_calendar_work_calendar
                    (c_calendar_id,c_workshop_code,d_calendar_date,b_working_day,j_work_periods,c_timezone)
                    values (:id,:shop,:day,true,cast(:periods as jsonb),'Asia/Shanghai')
                    on conflict (c_workshop_code,d_calendar_date) do update set b_working_day=true,j_work_periods=excluded.j_work_periods"""), {'id':f'TEST-CAL-{workshop}-{day.isoformat()}','shop':workshop,'day':day,'periods':'[{"start":"00:00","end":"23:59"}]'})
        db.commit()
    return client, {'Authorization': f"Bearer {result.json()['accessToken']}"}


def test_order_schedule_flow() -> None:
    client, headers = auth_client()
    created = client.post('/api/v1/aps/orders', headers=headers, json={
        'order_no': f'TEST-{uuid4().hex[:8]}',
        'customer_id': 'C-TEST',
        'product_id': 'P-TEST',
        'order_quantity': 10,
        'quantity_unit': '件',
        'material_ready_status': 'READY',
    })
    assert created.status_code == 200
    locked = client.post(f"/api/v1/aps/orders/{created.json()['orderId']}/lock", headers=headers)
    assert locked.status_code == 200
    result = client.post('/api/v1/aps/schedule-runs', headers=headers, json={
        'order_ids': [created.json()['orderId']],
        'rule_version_id': 'rule-default',
        'algorithm_mode': 'quick',
    })
    assert result.status_code == 200
    assert result.json()['solverStatus'] in {'feasible', 'optimal'}
    assert result.json()['algorithmPipeline'] == ['UNIFIED_CPSAT']
    version_id = result.json()['scheduleVersionId']
    adopted = client.post(f'/api/v1/aps/schedule-versions/{version_id}/adopt', headers=headers, json={'expected_version': 1})
    assert adopted.status_code == 200
    tasks = client.get(f'/api/v1/aps/schedule-versions/{version_id}/tasks', headers=headers)
    assert tasks.status_code == 200
    assert tasks.json()['items']


def test_resource_master_create_update_and_reload() -> None:
    client, headers = auth_client()
    code = f'RES-MASTER-{uuid4().hex[:8]}'
    created = client.post('/api/v1/aps/resources', headers=headers, json={
        'resourceId': code,
        'resourceCode': code,
        'resourceName': '可写设备台账测试',
        'workshopCode': '前道车间',
        'status': 'available',
        'capability': {'process': ['工序A'], 'workArea': '区域一', 'concurrentAllowed': True},
    })
    assert created.status_code == 200, created.text
    updated = client.put(f'/api/v1/aps/resources/{code}', headers=headers, json={
        'resourceName': '可写设备台账测试-更新',
        'status': 'maintenance',
        'capability': {'process': ['工序A', '工序B'], 'workArea': '区域二', 'concurrentAllowed': False},
    })
    assert updated.status_code == 200, updated.text
    rows = client.get('/api/v1/aps/resources', headers=headers)
    assert rows.status_code == 200
    item = next(row for row in rows.json()['items'] if row['c_resource_code'] == code)
    assert item['c_resource_name'] == '可写设备台账测试-更新'
    assert item['c_resource_status'] == 'maintenance'
    assert item['j_capability_data']['workArea'] == '区域二'
    assert item['j_capability_data']['concurrentAllowed'] is False


def test_device_debug_time_master_crud_and_validation() -> None:
    from app.db.session import SessionLocal
    from sqlalchemy import text
    client, headers = auth_client()
    suffix = uuid4().hex[:8]
    resource = f'SIM-DEBUG-RES-{suffix}'
    created_resource = client.post('/api/v1/aps/resources', headers=headers, json={
        'resourceCode': resource, 'resourceName': 'SIM-调试时间设备', 'workshopCode': '前道车间',
        'capability': {'processCodes': ['PRINT']},
    })
    assert created_resource.status_code == 200, created_resource.text
    with SessionLocal() as db:
        product = db.execute(text("select c_product_id from t_mst_product_product where b_enabled=true limit 1")).scalar()
        process = db.execute(text("select c_process_code from t_mst_route_process where c_process_code='PRINT' limit 1")).scalar() or db.execute(text("select c_process_code from t_mst_route_process limit 1")).scalar()
    assert product and process
    try:
        payload = {'productId': product, 'processCode': process, 'resourceCode': resource, 'debugMinutes': 35, 'status': 'enabled', 'note': 'SIM-产品参数调试'}
        created = client.post('/api/v1/aps/debug-times', headers=headers, json=payload)
        assert created.status_code == 200, created.text
        debug_id = created.json()['debugTimeId']
        listed = client.get('/api/v1/aps/debug-times', headers=headers, params={'resource': resource})
        assert listed.status_code == 200 and listed.json()['items'][0]['debugMinutes'] == 35
        updated = client.put(f'/api/v1/aps/debug-times/{debug_id}', headers=headers, json={'debugMinutes': 50})
        assert updated.status_code == 200, updated.text
        invalid = client.put(f'/api/v1/aps/debug-times/{debug_id}', headers=headers, json={'debugMinutes': -1})
        assert invalid.status_code == 422
        disabled = client.delete(f'/api/v1/aps/debug-times/{debug_id}', headers=headers)
        assert disabled.status_code == 200
        assert client.get('/api/v1/aps/debug-times', headers=headers, params={'status': 'enabled'}).status_code == 200
    finally:
        with SessionLocal() as db:
            db.execute(text("delete from t_mst_device_debug_time where c_resource_code=:resource"), {'resource': resource})
            db.execute(text("delete from t_res_base_resource where c_resource_code=:resource"), {'resource': resource})
            db.commit()


def test_resource_area_sync_persists_area_and_device_link() -> None:
    client, headers = auth_client()
    code = f'RES-AREA-{uuid4().hex[:8]}'
    created = client.post('/api/v1/aps/resources', headers=headers, json={
        'resourceCode': code, 'resourceName': '区域同步设备', 'workshopCode': '前道车间',
        'capability': {'process': ['工序A'], 'workArea': '旧区域'},
    })
    assert created.status_code == 200, created.text
    saved = client.post('/api/v1/aps/resource-areas/sync', headers=headers, json={
        'items': [{'id': 'AREA-TEST', 'code': 'AREA-TEST', 'name': '新区域', 'status': '启用'}],
        'resourceUpdates': [{'resourceCode': code, 'workArea': '新区域'}],
    })
    assert saved.status_code == 200, saved.text
    areas = client.get('/api/v1/aps/resource-areas', headers=headers)
    assert any(row['c_work_area_code'] == 'AREA-TEST' for row in areas.json()['items'])
    resource = next(row for row in client.get('/api/v1/aps/resources', headers=headers).json()['items'] if row['c_resource_code'] == code)
    assert resource['j_capability_data']['workArea'] == '新区域'


def test_tooling_extra_data_updates_are_merged() -> None:
    client, headers = auth_client()
    code = f'TOOL-UI-{uuid4().hex[:8]}'
    created = client.post('/api/v1/aps/tooling', headers=headers, json={
        'code': code, 'name': '工装页面持久化测试', 'processes': ['工序A'],
        'extra': {'products': [{'code': 'P-A'}], 'unavailablePeriods': []},
    })
    assert created.status_code == 200, created.text
    tool_id = created.json()['id']
    first = client.put(f'/api/v1/aps/tooling/{tool_id}', headers=headers, json={
        'extra': {'products': [{'code': 'P-A'}], 'unavailablePeriods': [{'start': '2026-10-24 08:00', 'end': '2026-10-24 09:00'}]},
    })
    assert first.status_code == 200, first.text
    second = client.put(f'/api/v1/aps/tooling/{tool_id}', headers=headers, json={'processes': ['工序A', '工序B']})
    assert second.status_code == 200, second.text
    item = next(row for row in client.get('/api/v1/aps/tooling', headers=headers).json()['items'] if row['c_tool_id'] == tool_id)
    assert item['j_extra_data']['products'] == [{'code': 'P-A'}]
    assert item['j_extra_data']['unavailablePeriods'][0]['start'] == '2026-10-24 08:00'


def test_order_material_status_is_computed_from_route_bom() -> None:
    client, headers = auth_client()
    created = client.post('/api/v1/aps/orders', headers=headers, json={
        'order_no': f'BOM-CHECK-{uuid4().hex[:8]}',
        'customer_id': 'C-TEST',
        'product_id': 'P-DEMO',
        'order_quantity': 10000000000,
        'quantity_unit': '件',
        # 恶意/过期前端值不能覆盖数据库计算结果。
        'material_ready_status': 'READY',
    })
    assert created.status_code == 200
    assert created.json()['materialReadyStatus'] == 'SHORTAGE'
    detail = client.get(f"/api/v1/aps/orders/{created.json()['orderId']}/material-readiness", headers=headers)
    assert detail.status_code == 200
    payload = detail.json()
    assert payload['routeCode'] == 'RT-DEMO-STD'
    assert {item['processName'] for item in payload['items']} == {'覆膜', '成型'}
    assert all(float(item['shortage']) > 0 for item in payload['items'])


def test_cp_sat_respects_precedence() -> None:
    from sqlalchemy import text
    from app.db.session import SessionLocal
    client, headers = auth_client()
    created = client.post('/api/v1/aps/orders', headers=headers, json={
        'order_no': f'TEST-CHAIN-{uuid4().hex[:8]}',
        'customer_id': 'C-TEST',
        'product_id': 'P-TEST',
        'order_quantity': 1,
        'quantity_unit': '件',
        'material_ready_status': 'READY',
    })
    order_id = created.json()['orderId']
    assert client.post(f'/api/v1/aps/orders/{order_id}/lock', headers=headers).status_code == 200
    with SessionLocal() as db:
        db.execute(text("insert into t_mst_route_process (c_process_id,c_route_id,c_process_code,c_process_name,n_sequence_no,n_standard_duration) values ('process-1','route-test','P1','工序1',1,30),('process-2','route-test','P2','工序2',2,30) on conflict (c_process_id) do nothing"))
        db.execute(text("insert into t_ord_route_order_process (c_order_process_id,c_order_id,c_route_id,c_process_id,n_sequence_no,n_planned_quantity) values (:p1,:o,'route-test','process-1',1,1),(:p2,:o,'route-test','process-2',2,1)"), {'p1': f'op-{uuid4().hex[:8]}', 'p2': f'op-{uuid4().hex[:8]}', 'o': order_id})
        db.commit()
    result = client.post('/api/v1/aps/schedule-runs', headers=headers, json={'order_ids': [order_id], 'rule_version_id': 'rule-default', 'algorithm_mode': 'optimize'})
    assert result.status_code == 200
    version_id = result.json()['scheduleVersionId']
    rows = [row for row in client.get(f'/api/v1/aps/schedule-versions/{version_id}/tasks', headers=headers).json()['items'] if row['c_order_id'] == order_id]
    rows.sort(key=lambda row: row['d_plan_start_time'])
    assert len(rows) == 2
    assert rows[0]['d_plan_end_time'] <= rows[1]['d_plan_start_time']


def test_manual_adjustment_preview_save_and_rollback() -> None:
    from app.db.session import SessionLocal
    from sqlalchemy import text
    client, headers = auth_client()
    created = client.post('/api/v1/aps/orders', headers=headers, json={
        'order_no': f'ADJUST-ROUNDTRIP-{uuid4().hex[:8]}',
        'customer_id': 'C-TEST',
        'product_id': 'P-TEST',
        'order_quantity': 1,
        'quantity_unit': '件',
        'material_ready_status': 'READY',
    })
    assert created.status_code == 200, created.text
    order_id = created.json()['orderId']
    assert client.post(f'/api/v1/aps/orders/{order_id}/lock', headers=headers).status_code == 200
    scheduled = client.post('/api/v1/aps/schedule-runs', headers=headers, json={
        'order_ids': [order_id], 'rule_version_id': 'rule-default', 'algorithm_mode': 'quick',
    })
    assert scheduled.status_code == 200, scheduled.text
    version_id = scheduled.json()['scheduleVersionId']
    adopted = client.post(f'/api/v1/aps/schedule-versions/{version_id}/adopt', headers=headers, json={'expected_version': 1})
    assert adopted.status_code == 200, adopted.text
    with SessionLocal() as db:
        task_row = db.execute(text("""
            select c_task_id,n_expected_version
            from t_aps_task_schedule_task
            where c_schedule_version_id=:version and c_task_status='planned' and b_frozen=false
            order by d_plan_start_time
            limit 1
        """), {'version': version_id}).mappings().first()
        task = task_row['c_task_id'] if task_row else None
    assert task
    preview = client.post(f'/api/v1/aps/tasks/{task}/adjust', headers=headers, json={'preview': True})
    assert preview.status_code == 200 and preview.json()['valid'] is True
    saved = client.post(f'/api/v1/aps/tasks/{task}/adjust', headers=headers, json={'preview': False, 'expectedVersion': task_row['n_expected_version']})
    assert saved.status_code == 200 and saved.json()['saved'] is True
    rolled = client.post(f'/api/v1/aps/tasks/{task}/rollback', headers=headers)
    assert rolled.status_code == 200


def test_manual_adjustment_rejects_overlap_with_non_frozen_task() -> None:
    from app.db.session import SessionLocal
    from sqlalchemy import text
    client, headers = auth_client()
    order_ids = []
    for index in range(2):
        created = client.post('/api/v1/aps/orders', headers=headers, json={
            'order_no': f'ADJUST-OVERLAP-{uuid4().hex[:8]}',
            'customer_id': 'C-TEST', 'product_id': 'P-TEST', 'order_quantity': 1,
            'quantity_unit': '件', 'material_ready_status': 'READY',
        })
        assert created.status_code == 200
        order_id = created.json()['orderId']
        assert client.post(f'/api/v1/aps/orders/{order_id}/lock', headers=headers).status_code == 200
        order_ids.append(order_id)
    scheduled = client.post('/api/v1/aps/schedule-runs', headers=headers, json={
        'order_ids': order_ids, 'rule_version_id': 'rule-default', 'algorithm_mode': 'quick',
    })
    assert scheduled.status_code == 200
    version_id = scheduled.json()['scheduleVersionId']
    adopted = client.post(f'/api/v1/aps/schedule-versions/{version_id}/adopt', headers=headers, json={'expected_version': 1})
    assert adopted.status_code == 200
    with SessionLocal() as db:
        rows = db.execute(text("""
            select t.c_task_id,t.c_resource_id,t.d_plan_start_time,t.d_plan_end_time
            from t_aps_task_schedule_task t
            join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
            where v.c_schedule_status='formal' and t.c_task_status='planned' and t.b_frozen=false
            order by t.d_plan_start_time limit 2
        """)).mappings().all()
    assert len(rows) == 2
    target, occupied = rows
    response = client.post(f"/api/v1/aps/tasks/{target['c_task_id']}/adjust", headers=headers, json={
        'preview': True,
        'planStartTime': occupied['d_plan_start_time'].isoformat(),
        'planEndTime': occupied['d_plan_end_time'].isoformat(),
        'resourceId': occupied['c_resource_id'],
    })
    assert response.status_code == 200
    assert response.json()['valid'] is False
    assert response.json()['conflict']['code'] == 'RESOURCE_OVERLAP'


def test_manual_adjustment_preview_rejects_non_formal_version() -> None:
    from app.db.session import SessionLocal
    from sqlalchemy import text
    client, headers = auth_client()
    created = client.post('/api/v1/aps/orders', headers=headers, json={
        'order_no': f'ADJUST-VERSION-{uuid4().hex[:8]}',
        'customer_id': 'C-TEST', 'product_id': 'P-TEST', 'order_quantity': 1,
        'quantity_unit': '件', 'material_ready_status': 'READY',
    })
    assert created.status_code == 200
    order_id = created.json()['orderId']
    assert client.post(f'/api/v1/aps/orders/{order_id}/lock', headers=headers).status_code == 200
    scheduled = client.post('/api/v1/aps/schedule-runs', headers=headers, json={
        'order_ids': [order_id], 'rule_version_id': 'rule-default', 'algorithm_mode': 'quick',
    })
    assert scheduled.status_code == 200
    candidate_id = scheduled.json()['scheduleVersionId']
    with SessionLocal() as db:
        candidate_task = db.execute(text("select c_task_id from t_aps_task_schedule_task where c_schedule_version_id=:version limit 1"), {'version': candidate_id}).scalar()
    assert candidate_task
    response = client.post(f'/api/v1/aps/tasks/{candidate_task}/adjust', headers=headers, json={'preview': True})
    assert response.status_code == 409
    assert response.json()['detail']['code'] == 'SOURCE_VERSION_NOT_EDITABLE'


def test_erp_mes_sync_and_version_compare() -> None:
    client, headers = auth_client()
    from app.db.session import SessionLocal
    from sqlalchemy import text
    device_event = {'eventId': f'EV-IDEMP-{uuid4().hex[:8]}', 'eventType': 'device_recovered', 'eventTime': '2026-10-24T10:00:00+08:00', 'equipmentStatus': 'recovered'}
    first_event = client.post('/api/v1/integration/mes/device-events', headers=headers, json=device_event)
    assert first_event.status_code == 200 and first_event.json()['duplicate'] is False
    replay_event = client.post('/api/v1/integration/mes/device-events', headers=headers, json=device_event)
    assert replay_event.status_code == 200 and replay_event.json()['duplicate'] is True
    changed_event = client.post('/api/v1/integration/mes/device-events', headers=headers, json={**device_event, 'equipmentStatus': 'fault'})
    assert changed_event.status_code == 409
    assert changed_event.json()['detail']['code'] == 'MES_IDEMPOTENCY_PAYLOAD_CONFLICT'
    invalid_time = client.post('/api/v1/integration/mes/device-events', headers=headers, json={**device_event, 'eventId': f'EV-TZ-{uuid4().hex[:8]}', 'eventTime': '2026-10-24T10:00:00'})
    assert invalid_time.status_code == 422
    assert invalid_time.json()['detail']['code'] == 'EVENT_TIME_INVALID'
    checks = [
        ('/api/v1/integration/erp/customers/sync', {'batchId': f'B-{uuid4().hex[:6]}', 'items': [{'customerId': 'C-AUTO', 'customerCode': 'C-AUTO', 'customerName': '自动化客户', 'customerGrade': 'A'}]}),
        ('/api/v1/integration/erp/products/sync', {'items': [{'productId': 'P-AUTO', 'productCode': 'P-AUTO', 'productName': '自动化产品', 'unit': '件'}]}),
        ('/api/v1/integration/erp/resources/sync', {'items': [{'resourceId': 'R-AUTO', 'resourceCode': 'R-AUTO', 'resourceName': '自动化设备', 'status': 'available'}]}),
        ('/api/v1/integration/erp/material-readiness/sync', {'items': []}),
        ('/api/v1/integration/erp/calendar/sync', {'items': [{'calendarId': f'CAL-{uuid4().hex[:6]}', 'workshopCode': '前道', 'calendarDate': '2026-10-15', 'workPeriods': [{'start': '08:00', 'end': '17:00'}]}]}),
        ('/api/v1/integration/mes/device-events', {'eventId': f'EV-{uuid4().hex[:6]}', 'eventType': 'device_recovered'}),
        ('/api/v1/integration/aps/risk-writeback', {'items': []}),
    ]
    for path, body in checks:
        response = client.post(path, headers=headers, json=body)
        assert response.status_code == 200, (path, response.text)
    calendar_body={'batchId': f'CAL-SOURCE-{uuid4().hex[:8]}', 'items': [{'calendarId': f'CAL-SOURCE-{uuid4().hex[:8]}', 'workshopCode': '前道', 'calendarDate': '2099-10-24', 'sourceUpdateTime': '2026-10-20T10:00:00+08:00', 'workPeriods': [{'start': '08:00', 'end': '17:00'}]}]}
    first_calendar=client.post('/api/v1/integration/erp/calendar/sync', headers=headers, json=calendar_body)
    assert first_calendar.status_code == 200 and first_calendar.json()['updated'] == 1
    old_calendar={**calendar_body, 'batchId': f"{calendar_body['batchId']}-OLD", 'items': [{**calendar_body['items'][0], 'workPeriods': [{'start': '09:00', 'end': '16:00'}], 'sourceUpdateTime': '2026-10-19T10:00:00+08:00'}]}
    old_response=client.post('/api/v1/integration/erp/calendar/sync', headers=headers, json=old_calendar)
    assert old_response.status_code == 200 and old_response.json()['updated'] == 0 and old_response.json()['ignored'] == 1
    with SessionLocal() as db:
        periods=db.execute(text("select j_work_periods from t_res_calendar_work_calendar where c_workshop_code='前道' and d_calendar_date='2099-10-24'")).scalar()
    assert periods == [{'start':'08:00','end':'17:00'}]
    with SessionLocal() as db:
        db.execute(text("delete from t_res_calendar_work_calendar where c_workshop_code='前道' and d_calendar_date='2099-10-24'"))
        db.execute(text("delete from t_int_log_interface_log where c_business_batch_id in (:first,:old)"), {'first': calendar_body['batchId'], 'old': old_calendar['batchId']})
        db.commit()
    versions = client.get('/api/v1/aps/schedule-versions', headers=headers).json()['items']
    if len(versions) >= 2:
        response = client.post('/api/v1/aps/schedule-versions/compare', headers=headers, json={'versionIds': [versions[0]['c_schedule_version_id'], versions[1]['c_schedule_version_id']]})
        assert response.status_code == 200


def test_rolling_comparison_and_pause_resume() -> None:
    from app.db.session import SessionLocal
    from sqlalchemy import text
    client, headers = auth_client()
    # 自建最小正式版本，避免从长期回归数据库中随机取大版本导致 CP-SAT
    # 求解时间和任务状态受历史测试数据影响。
    created = client.post('/api/v1/aps/orders', headers=headers, json={
        'order_no': f'ROLLING-{uuid4().hex[:8]}', 'customer_id': 'C-TEST',
        'product_id': 'P-TEST', 'order_quantity': 1, 'quantity_unit': '件',
        'material_ready_status': 'READY',
    })
    assert created.status_code == 200, created.text
    order_id = created.json()['orderId']
    assert client.post(f'/api/v1/aps/orders/{order_id}/lock', headers=headers).status_code == 200
    scheduled = client.post('/api/v1/aps/schedule-runs', headers=headers, json={
        'order_ids': [order_id], 'rule_version_id': 'rule-default', 'algorithm_mode': 'quick',
    })
    assert scheduled.status_code == 200, scheduled.text
    version_id = scheduled.json()['scheduleVersionId']
    adopted = client.post(f'/api/v1/aps/schedule-versions/{version_id}/adopt', headers=headers, json={'expected_version': 1})
    assert adopted.status_code == 200, adopted.text
    comparison = client.get('/api/v1/aps/rolling-comparison', headers=headers)
    assert comparison.status_code == 200
    with SessionLocal() as db:
        task, version_id = db.execute(text("""
            select t.c_task_id, v.c_schedule_version_id
            from t_aps_task_schedule_task t
            join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
            where t.c_order_id=:order_id and t.c_task_status='planned' and t.b_frozen=false and v.c_schedule_status='formal'
            limit 1
        """), {'order_id': order_id}).first()
    assert task
    rolling = client.post('/api/v1/aps/rolling-versions', headers=headers, json={'schedule_version_id': version_id, 'task_ids': [task]})
    assert rolling.status_code == 200, rolling.text
    assert rolling.json()['scheduleVersionId']
    paused = client.post(f'/api/v1/aps/tasks/{task}/pause', headers=headers)
    assert paused.status_code == 200
    resumed = client.post(f'/api/v1/aps/tasks/{task}/resume', headers=headers)
    assert resumed.status_code == 200


def test_high_risk_permissions_are_enforced() -> None:
    from app.security import issue_token
    client = TestClient(app)
    denied = {'Authorization': f'Bearer {issue_token("user-without-role", "readonly") }'}
    # A valid token without an ACL row must not perform a state-changing action.
    response = client.post('/api/v1/aps/schedule-runs', headers=denied, json={
        'order_ids': [], 'rule_version_id': 'rule-default', 'algorithm_mode': 'quick'
    })
    assert response.status_code == 403
    response = client.post('/api/v1/integration/mes/push', headers=denied, json={'scheduleVersionId': 'missing'})
    assert response.status_code == 403


def test_evaluation_scenario_snapshot_and_mes_push_idempotency() -> None:
    client, headers = auth_client()
    from app.db.session import SessionLocal
    from sqlalchemy import text
    with SessionLocal() as db:
        # 评估接口按协议会拒绝缺少工艺路线/标准节拍的订单；测试数据可能
        # 同时包含数据缺口样本，因此只选取确有可用工艺路线的最新订单。
        order_id = db.execute(text("""
            select o.c_order_id
            from t_ord_base_production_order o
            where exists (
                select 1 from t_ord_route_order_process op
                join t_mst_route_process p on p.c_process_id=op.c_process_id
                where op.c_order_id=o.c_order_id and coalesce(p.n_standard_duration,0)>0
            ) or exists (
                select 1 from t_mst_route_process_route rr
                join t_mst_route_process p on p.c_route_id=rr.c_route_id
                where rr.c_product_id=o.c_product_id and rr.c_route_status='active'
                  and coalesce(p.n_standard_duration,0)>0
            )
            order by o.d_create_time desc limit 1
        """)).scalar()
        version_id = db.execute(text("select c_schedule_version_id from t_aps_version_schedule_version where c_schedule_status='formal' order by d_adopted_time desc nulls last limit 1")).scalar()
    evaluation = client.post(f'/api/v1/aps/evaluations/{order_id}/run', headers=headers)
    assert evaluation.status_code == 200
    scenarios = client.post(f"/api/v1/aps/evaluations/{evaluation.json()['evaluationId']}/scenarios", headers=headers, json={'scenarios': [{'code': 'OVERTIME', 'durationHours': -1}]})
    assert scenarios.status_code == 200 and scenarios.json()['items'][0]['scenarioCode'] == 'OVERTIME'
    if version_id:
        first = client.post('/api/v1/integration/mes/push', headers=headers, json={'scheduleVersionId': version_id, 'batchId': f'IDEMP-{uuid4().hex[:8]}'})
        assert first.status_code == 200
        second = client.post('/api/v1/integration/mes/push', headers=headers, json={'scheduleVersionId': version_id, 'batchId': first.json()['batchId']})
        assert second.status_code == 200 and second.json().get('duplicate') is True


def test_master_data_grade_and_pool_edit_are_persisted() -> None:
    client, headers = auth_client()
    grade = client.post('/api/v1/aps/customers/C-UI-TEST/grade', headers=headers, json={'grade': 'S', 'customerName': '界面测试客户'})
    assert grade.status_code == 200
    from app.db.session import SessionLocal
    from sqlalchemy import text
    with SessionLocal() as db:
        order_row = db.execute(text("select c_order_no,n_expected_version from t_ord_base_production_order where b_locked=false order by d_create_time desc limit 1")).mappings().first()
    if order_row:
        edited = client.post('/api/v1/aps/orders/pool-edit', headers=headers, json={'items': [{'orderId': order_row['c_order_no'], 'sequence': 1, 'urgent': True, 'expectedVersion': order_row['n_expected_version']}]})
        assert edited.status_code == 200 and edited.json()['updated'] == 1

def test_auth_logout_revokes_token_and_erp_sync_is_idempotent():
    client, headers = auth_client()
    batch=f'IDEMP-ERP-{uuid4().hex[:8]}'
    body={'batchId':batch,'items':[{'customerId':f'C-IDEMP-{uuid4().hex[:5]}','customerCode':f'IDEMP-{uuid4().hex[:6]}','customerName':'幂等客户'}]}
    first=client.post('/api/v1/integration/erp/customers/sync',headers=headers,json=body)
    second=client.post('/api/v1/integration/erp/customers/sync',headers=headers,json=body)
    assert first.status_code==200 and second.status_code==200
    assert second.json()==first.json()
    conflict_body={**body,'items':[{**body['items'][0],'customerName':'幂等客户-内容变化'}]}
    conflict=client.post('/api/v1/integration/erp/customers/sync',headers=headers,json=conflict_body)
    assert conflict.status_code==409
    assert conflict.json()['detail']['code']=='INTEGRATION_BATCH_PAYLOAD_CONFLICT'
    assert client.post('/api/v1/auth/logout',headers=headers).status_code==200
    assert client.get('/api/v1/aps/orders',headers=headers).status_code==401


def test_audit_endpoint_returns_persisted_order_action():
    client, headers = auth_client()
    order_no=f'AUDIT-{uuid4().hex[:8]}'
    created=client.post('/api/v1/aps/orders',headers=headers,json={
        'order_no': order_no, 'customer_id':'C-AUDIT', 'product_id':'P-TEST',
        'order_quantity':1, 'quantity_unit':'件', 'material_ready_status':'READY'})
    assert created.status_code == 200
    order_id=created.json()['orderId']
    assert client.post(f'/api/v1/aps/orders/{order_id}/lock',headers=headers).status_code == 200
    audit=client.get('/api/v1/aps/audit',headers=headers)
    assert audit.status_code == 200
    assert any(row.get('c_action_code') == 'ORDER_LOCK' and row.get('c_business_id') == order_id for row in audit.json()['items'])


def test_tool_changeover_sync_business_key_source_time_and_batch_idempotency():
    from app.db.session import SessionLocal
    from sqlalchemy import text
    client, headers = auth_client()
    suffix=uuid4().hex[:8]; product=f'P-MATRIX-{suffix}'; tool_a=f'T-MATRIX-A-{suffix}'; tool_b=f'T-MATRIX-B-{suffix}'; resource=f'R-MATRIX-{suffix}'
    with SessionLocal() as db:
        db.execute(text("""insert into t_mst_product_product(c_product_id,c_product_code,c_product_name,c_unit)
            values (:id,:code,'矩阵测试产品','件') on conflict (c_product_id) do nothing"""), {'id':product,'code':product})
        db.execute(text("""insert into t_mst_tooling_resource(c_tool_id,c_tool_code,c_tool_name,n_available_quantity,c_tool_status,b_enabled)
            values (:a,:a,'矩阵工装A',1,'available',true),(:b,:b,'矩阵工装B',1,'available',true)
            on conflict (c_tool_id) do nothing"""), {'a':tool_a,'b':tool_b})
        db.execute(text("""insert into t_res_base_resource(c_resource_id,c_resource_code,c_resource_name,c_workshop_code,c_resource_status,b_enabled)
            values (:id,:code,'矩阵测试设备','前道','available',true) on conflict (c_resource_id) do nothing"""), {'id':resource,'code':resource})
        db.commit()
    batch=f'MATRIX-TX-{uuid4().hex[:8]}'
    item={'fromToolInstance':tool_a,'toToolInstance':tool_b,'fromProduct':product,'toProduct':product,'resourceCode':resource,'changeoverMinutes':12,'sourceUpdateTime':'2026-10-19T10:00:00+08:00'}
    first=client.post('/api/v1/integration/erp/tool-changeover/sync',headers=headers,json={'batchId':batch,'items':[{**item,'matrixId':f'MATRIX-A-{suffix}'},{**item,'matrixId':f'MATRIX-B-{suffix}'}]})
    assert first.status_code==200, first.text
    assert first.json()['created']==1 and first.json()['ignored']==1
    second=client.post('/api/v1/integration/erp/tool-changeover/sync',headers=headers,json={'batchId':batch,'items':[{**item,'matrixId':f'MATRIX-C-{suffix}'}]})
    assert second.status_code==409
    assert second.json()['detail']['code']=='INTEGRATION_BATCH_PAYLOAD_CONFLICT'
    old=client.post('/api/v1/integration/erp/tool-changeover/sync',headers=headers,json={'batchId':batch+'-OLD','items':[{**item,'matrixId':f'MATRIX-OLD-{suffix}','sourceUpdateTime':'2026-10-18T10:00:00+08:00'}]})
    assert old.status_code==200 and old.json()['ignored']==1
    new=client.post('/api/v1/integration/erp/tool-changeover/sync',headers=headers,json={'batchId':batch+'-NEW','items':[{**item,'matrixId':f'MATRIX-NEW-{suffix}','changeoverMinutes':15,'sourceUpdateTime':'2026-10-20T10:00:00+08:00'}]})
    assert new.status_code==200 and new.json()['updated']==1
    rollback_item={**item,'matrixId':f'MATRIX-ROLLBACK-{suffix}','fromToolInstance':tool_b,'toToolInstance':tool_a,'changeoverMinutes':15}
    rollback_bad={**item,'matrixId':f'MATRIX-ROLLBACK-BAD-{suffix}','fromToolInstance':tool_a,'toToolInstance':tool_b,'changeoverMinutes':-2}
    failed=client.post('/api/v1/integration/erp/tool-changeover/sync',headers=headers,json={'batchId':batch+'-ROLLBACK','items':[rollback_item,rollback_bad]})
    assert failed.status_code==422
    with SessionLocal() as db:
        rows,minutes=db.execute(text("select count(*),max(n_changeover_minutes) from t_mst_tooling_changeover_matrix where c_from_tool_instance=:a and c_to_tool_instance=:b and c_resource_code=:r"), {'a':tool_a,'b':tool_b,'r':resource}).one()
        rolled=db.execute(text("select count(*) from t_mst_tooling_changeover_matrix where c_matrix_id=:id"), {'id':f'MATRIX-ROLLBACK-{suffix}'}).scalar()
    assert rows==1 and float(minutes)==15 and rolled==0


def test_mes_push_local_http_adapter_success_receipt():
    from app.config.settings import get_settings
    from app.db.session import SessionLocal
    from sqlalchemy import text
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import json, threading
    client, headers = auth_client()
    with SessionLocal() as db:
        row=db.execute(text("""select v.c_schedule_version_id,t.c_task_id
            from t_aps_version_schedule_version v join t_aps_task_schedule_task t on t.c_schedule_version_id=v.c_schedule_version_id
            where v.c_schedule_status='formal' and t.c_task_status in ('planned','ready') limit 1""")).first()
    if not row:
        return
    received=[]
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length=int(self.headers.get('Content-Length','0')); received.append(json.loads(self.rfile.read(length)))
            tasks=received[-1].get('tasks') or []
            payload={'items':[{'taskId':task['taskId'],'status':'success'} for task in tasks]}
            raw=json.dumps(payload).encode(); self.send_response(200); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def log_message(self,*args): return
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler); thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
    settings=get_settings(); old_url,old_token=settings.mes_base_url,settings.mes_api_token; settings.mes_base_url=f'http://127.0.0.1:{server.server_port}'; settings.mes_api_token='local-test-token'
    try:
        response=client.post('/api/v1/integration/mes/push',headers=headers,json={'scheduleVersionId':row[0],'batchId':f'LOCAL-MES-{uuid4().hex[:8]}','taskIds':[row[1]]})
        assert response.status_code==200, response.text
        body=response.json(); assert body['status']=='success' and body['success']==1 and received
    finally:
        settings.mes_base_url,settings.mes_api_token=old_url,old_token; server.shutdown(); server.server_close(); thread.join(timeout=2)


def test_mes_push_local_http_adapter_partial_receipt():
    from app.config.settings import get_settings
    from app.db.session import SessionLocal
    from sqlalchemy import text
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import json, threading
    client, headers = auth_client()
    with SessionLocal() as db:
        rows=db.execute(text("""select v.c_schedule_version_id,t.c_task_id
            from t_aps_version_schedule_version v join t_aps_task_schedule_task t on t.c_schedule_version_id=v.c_schedule_version_id
            where v.c_schedule_status='formal' and t.c_task_status in ('planned','ready') limit 2""")).all()
    if len(rows)<2:
        return
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length=int(self.headers.get('Content-Length','0')); request=json.loads(self.rfile.read(length)); tasks=request.get('tasks') or []
            items=[{'taskId':tasks[0]['taskId'],'status':'success'},{'taskId':tasks[1]['taskId'],'status':'rejected','reason':'设备拒绝'}]
            raw=json.dumps({'items':items}).encode(); self.send_response(200); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def log_message(self,*args): return
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler); thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
    settings=get_settings(); old_url,old_token=settings.mes_base_url,settings.mes_api_token; settings.mes_base_url=f'http://127.0.0.1:{server.server_port}'; settings.mes_api_token='local-test-token'
    try:
        response=client.post('/api/v1/integration/mes/push',headers=headers,json={'scheduleVersionId':rows[0][0],'batchId':f'LOCAL-MES-PARTIAL-{uuid4().hex[:8]}','taskIds':[rows[0][1],rows[1][1]]})
        assert response.status_code==200, response.text
        body=response.json(); assert body['status']=='partial' and body['success']==1 and body['failed']==1
        assert {item['status'] for item in body['items']}=={'success','failed'}
    finally:
        settings.mes_base_url,settings.mes_api_token=old_url,old_token; server.shutdown(); server.server_close(); thread.join(timeout=2)


def test_mes_push_timeout_status_query_failure_enters_compensation_once():
    from app.config.settings import get_settings
    from app.db.session import SessionLocal
    from sqlalchemy import text
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import time, threading
    client, headers = auth_client()
    with SessionLocal() as db:
        row=db.execute(text("""select v.c_schedule_version_id,t.c_task_id
            from t_aps_version_schedule_version v join t_aps_task_schedule_task t on t.c_schedule_version_id=v.c_schedule_version_id
            where v.c_schedule_status='formal' and t.c_task_status in ('planned','ready') limit 1""")).first()
    if not row:
        return
    calls={'post':0,'get':0}
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            calls['post']+=1; time.sleep(1.3)
        def do_GET(self):
            calls['get']+=1; self.send_response(500); self.end_headers()
        def log_message(self,*args): return
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler); thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
    settings=get_settings(); old=(settings.mes_base_url,settings.mes_api_token,settings.integration_timeout_seconds); settings.mes_base_url=f'http://127.0.0.1:{server.server_port}'; settings.mes_api_token='local-test-token'; settings.integration_timeout_seconds=1
    batch=f'LOCAL-MES-TIMEOUT-{uuid4().hex[:8]}'
    try:
        response=client.post('/api/v1/integration/mes/push',headers=headers,json={'scheduleVersionId':row[0],'batchId':batch,'taskIds':[row[1]]})
        assert response.status_code==200, response.text
        body=response.json(); assert body['status']=='COMPENSATION_REQUIRED' and body['compensationRequired'] is True
        assert calls['post']==1 and calls['get']==1
        with SessionLocal() as db:
            status=db.execute(text("select c_status from t_int_mes_compensation_task where c_batch_id=:batch"), {'batch':batch}).scalar()
        assert status=='pending'
    finally:
        settings.mes_base_url,settings.mes_api_token,settings.integration_timeout_seconds=old; server.shutdown(); server.server_close(); thread.join(timeout=2)


def test_mes_push_timeout_empty_status_stops_before_second_post():
    from app.config.settings import get_settings
    from app.db.session import SessionLocal
    from sqlalchemy import text
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import time, threading
    client, headers = auth_client()
    with SessionLocal() as db:
        row=db.execute(text("""select v.c_schedule_version_id,t.c_task_id
            from t_aps_version_schedule_version v join t_aps_task_schedule_task t on t.c_schedule_version_id=v.c_schedule_version_id
            where v.c_schedule_status='formal' and t.c_task_status in ('planned','ready') limit 1""")).first()
    if not row:
        return
    calls={'post':0,'get':0}
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            calls['post']+=1; time.sleep(1.3)
        def do_GET(self):
            calls['get']+=1; raw=b'{"items":[]}'; self.send_response(200); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def log_message(self,*args): return
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler); thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
    settings=get_settings(); old=(settings.mes_base_url,settings.mes_api_token,settings.integration_timeout_seconds); settings.mes_base_url=f'http://127.0.0.1:{server.server_port}'; settings.mes_api_token='local-test-token'; settings.integration_timeout_seconds=1
    batch=f'LOCAL-MES-TIMEOUT-EMPTY-{uuid4().hex[:8]}'
    try:
        response=client.post('/api/v1/integration/mes/push',headers=headers,json={'scheduleVersionId':row[0],'batchId':batch,'taskIds':[row[1]]})
        assert response.status_code==200, response.text
        body=response.json(); assert body['status']=='COMPENSATION_REQUIRED' and body['statusQueryUnconfirmed'] is True
        assert calls['post']==1 and calls['get']==1
    finally:
        settings.mes_base_url,settings.mes_api_token,settings.integration_timeout_seconds=old; server.shutdown(); server.server_close(); thread.join(timeout=2)

def test_rolling_rejects_non_formal_source_and_adjustment_creates_candidate_snapshot():
    client, headers = auth_client()
    from app.db.session import SessionLocal
    from sqlalchemy import text
    with SessionLocal() as db:
        candidate=db.execute(text("select c_schedule_version_id from t_aps_version_schedule_version where c_schedule_status='candidate' limit 1")).scalar()
        task=db.execute(text("select t.c_task_id from t_aps_task_schedule_task t join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id where t.c_task_status='planned' and t.b_frozen=false and v.c_schedule_status='formal' limit 1")).scalar()
    if candidate:
        response=client.post('/api/v1/aps/rolling-versions',headers=headers,json={'schedule_version_id':candidate,'task_ids':[]})
        assert response.status_code==409 and response.json()['detail']['code']=='ROLLING_SOURCE_NOT_FORMAL'
    if task:
        response=client.post(f'/api/v1/aps/tasks/{task}/adjust',headers=headers,json={'preview':False,'expectedVersion':1})
        assert response.status_code==200 and response.json().get('scheduleVersionId')

def test_version_contracts_and_calendar_validation():
    client, headers = auth_client()
    from app.db.session import SessionLocal
    from sqlalchemy import text
    with SessionLocal() as db:
        order=db.execute(text("select c_order_no from t_ord_base_production_order where b_locked=false limit 1")).scalar()
    if order:
        missing=client.post('/api/v1/aps/orders/pool-edit',headers=headers,json={'items':[{'orderId':order,'sequence':1,'urgent':False}]})
        assert missing.status_code==422 and missing.json()['detail']['code']=='EXPECTED_VERSION_REQUIRED'
    invalid=client.post('/api/v1/integration/erp/calendar/sync',headers=headers,json={'batchId':'CAL-INVALID-TEST','items':[{'calendarId':'bad','workshopCode':'','calendarDate':'not-a-date','workPeriods':[]}]})
    assert invalid.status_code==422
