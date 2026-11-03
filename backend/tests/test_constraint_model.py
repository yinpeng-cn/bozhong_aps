from app.scheduling.constraint_model import transition_minutes, matrix_transition_minutes, debug_time_minutes, calendar_block_intervals, tooling_requirements, ConstraintService, COMBINATION_TRANSITION_MODE, mes_fault_intervals, tooling_unavailable_intervals


class _MatrixResult:
    def __init__(self, row): self._row = row
    def mappings(self): return self
    def first(self): return self._row


class _MatrixDb:
    def __init__(self, rows): self.rows = rows; self.params = []
    def execute(self, _query, params):
        self.params.append(params)
        for row in self.rows:
            if (row.get('from') in (params.get('from_tool'), None)
                    and row.get('to') in (params.get('to_tool'), None)
                    and row.get('resource') in (params.get('resource'), None)):
                return _MatrixResult(row['value'])
        return _MatrixResult(None)


class _ToolUnavailableDb:
    def execute(self, _query, _params):
        return _MatrixResult({'j_extra_data': {'unavailablePeriods': [
            {'start': '2026-10-24T10:00:00+08:00', 'end': '2026-10-24T11:30:00+08:00'},
            {'start': '2026-10-24 12:00', 'end': '2026-10-24 12:20'},
        ]}})


class _DebugDb:
    def execute(self, _query, _params):
        return _MatrixResult({'c_debug_time_id': 'SIM-DEBUG-MATRIX', 'n_debug_minutes': 37})


def test_same_product_and_tool_has_no_transition():
    a = {'product_id': 'P1', 'constraints': {'toolIds': ['T1'], 'changeoverMinutes': 20}}
    b = {'product_id': 'P1', 'constraints': {'toolIds': ['T1'], 'changeoverMinutes': 20}}
    assert transition_minutes(a, b) == 0


def test_tooling_unavailable_periods_are_relative_cp_sat_blocks():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    started = datetime(2026, 10, 24, 9, 0, tzinfo=ZoneInfo('Asia/Shanghai'))
    blocks = tooling_unavailable_intervals(_ToolUnavailableDb(), 'I-1', started, 240)
    assert blocks == [(60, 150), (180, 200)]


def test_cross_order_product_change_has_sequence_gap():
    a = {'product_id': 'P1', 'constraints': {'toolIds': ['T1'], 'changeoverMinutes': 20, 'cleaningMinutes': 5}}
    b = {'product_id': 'P2', 'constraints': {'toolIds': ['T1'], 'changeoverMinutes': 10, 'cleaningMinutes': 2}}
    assert transition_minutes(a, b) == 12


def test_tool_change_uses_target_transition_parameters():
    a = {'product_id': 'P1', 'constraints': {'toolIds': ['T1']}}
    b = {'product_id': 'P1', 'constraints': {'toolIds': ['T2'], 'changeMoldMinutes': 7}}
    assert transition_minutes(a, b) == 7


def test_process_change_reserves_parameter_adjustment_time_even_when_product_and_tool_match():
    a = {'product_id': 'P1', 'process_code': 'PRINT', 'constraints': {'toolIds': ['T1']}}
    b = {'product_id': 'P1', 'process_code': 'LAMINATE', 'constraints': {'toolIds': ['T1'], 'setupMinutes': 9}}
    assert transition_minutes(a, b) == 9


def test_device_debug_time_uses_target_product_and_skips_same_product_process():
    db = _DebugDb()
    changed, debug_id = debug_time_minutes(db, {'product_id': 'P-OLD', 'process_code': 'PRINT'}, {'product_id': 'P-NEW', 'process_code': 'PRINT'}, 'R-1')
    assert changed == 37 and debug_id == 'SIM-DEBUG-MATRIX'
    same, same_id = debug_time_minutes(db, {'product_id': 'P-NEW', 'process_code': 'PRINT'}, {'product_id': 'P-NEW', 'process_code': 'PRINT'}, 'R-1')
    assert same == 0 and same_id is None


def test_same_process_code_does_not_use_order_specific_process_id_as_change():
    a = {'product_id': 'P1', 'process_code': 'PRINT', 'process_id': 'OP-1', 'constraints': {'toolIds': ['T1'], 'setupMinutes': 9}}
    b = {'product_id': 'P1', 'process_code': 'PRINT', 'process_id': 'OP-2', 'constraints': {'toolIds': ['T1'], 'setupMinutes': 9}}
    assert transition_minutes(a, b) == 0


def test_matrix_product_change_without_tools_is_resolved():
    db = _MatrixDb([{'from': None, 'to': None, 'resource': 'R-A', 'value': {
        'c_matrix_id': 'M-P', 'n_changeover_minutes': 8,
        'n_change_mold_minutes': 0, 'n_trial_minutes': 0,
        'n_cleaning_minutes': 0, 'n_line_clear_minutes': 0}}])
    gap, matrix_id = matrix_transition_minutes(db, {'product_id': 'P1'}, {'product_id': 'P2'}, 'R-A')
    assert gap == 8 and matrix_id == 'M-P'


def test_matrix_combined_tooling_uses_changed_pair():
    db = _MatrixDb([{'from': 'X', 'to': 'Y', 'resource': 'R-A', 'value': {
        'c_matrix_id': 'M-X-Y', 'n_changeover_minutes': 11,
        'n_change_mold_minutes': 0, 'n_trial_minutes': 0,
        'n_cleaning_minutes': 0, 'n_line_clear_minutes': 0}}])
    previous = {'product_id': 'P1', 'constraints': {'toolIds': ['A', 'X']}}
    current = {'product_id': 'P2', 'constraints': {'toolIds': ['A', 'Y']}}
    gap, matrix_id = matrix_transition_minutes(db, previous, current, 'R-A')
    assert gap == 11 and matrix_id == 'M-X-Y'


def test_selected_or_tool_instances_override_tool_group_definition():
    db = _MatrixDb([{'from': 'T-A#0', 'to': 'T-B#0', 'resource': 'R-A', 'value': {
        'c_matrix_id': 'M-INSTANCE', 'n_changeover_minutes': 23}}])
    previous = {'product_id': 'P1', 'constraints': {'toolGroups': [{'mode': 'OR', 'tools': ['T-A', 'T-X']}], 'selectedToolInstances': ['T-A#0']}}
    current = {'product_id': 'P2', 'constraints': {'toolGroups': [{'mode': 'OR', 'tools': ['T-B', 'T-Y']}], 'selectedToolInstances': ['T-B#0']}}
    gap, matrix_id = matrix_transition_minutes(db, previous, current, 'R-A')
    assert gap == 23 and matrix_id == 'M-INSTANCE'


def test_matrix_transition_uses_solver_selected_tool_instances_at_operation_level():
    db = _MatrixDb([{'from': 'INSTANCE-A', 'to': 'INSTANCE-B', 'resource': 'R-A', 'value': {
        'c_matrix_id': 'M-TOP-LEVEL', 'n_changeover_minutes': 31,
        'n_change_mold_minutes': 0, 'n_trial_minutes': 0,
        'n_cleaning_minutes': 0, 'n_line_clear_minutes': 0}}])
    previous = {'product_id': 'P1', 'constraints': {'toolIds': ['T-A']}, 'selectedToolInstances': ['INSTANCE-A']}
    current = {'product_id': 'P2', 'constraints': {'toolIds': ['T-B']}, 'selectedToolInstances': ['INSTANCE-B']}
    gap, matrix_id = matrix_transition_minutes(db, previous, current, 'R-A')
    assert gap == 31 and matrix_id == 'M-TOP-LEVEL'


def test_tool_changeover_sync_rejects_invalid_input_before_write():
    from fastapi.testclient import TestClient
    from app.main import app
    client = TestClient(app)
    token = client.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'admin'}).json()['accessToken']
    response = client.post('/api/v1/integration/erp/tool-changeover/sync',
        headers={'Authorization': f'Bearer {token}'}, json={'batchId': 'MATRIX-INVALID-TEST', 'items': [{
            'matrixId': 'MATRIX-INVALID', 'fromToolInstance': 'T1', 'toToolInstance': 'T2',
            'fromProduct': 'P1', 'toProduct': 'P2', 'changeoverMinutes': -1,
            'sourceUpdateTime': '2026-10-19T10:00:00+08:00'}]})
    assert response.status_code == 422


def test_tool_changeover_sync_rejects_timezone_less_source_time():
    from fastapi.testclient import TestClient
    from app.main import app
    client = TestClient(app)
    token = client.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'admin'}).json()['accessToken']
    response = client.post('/api/v1/integration/erp/tool-changeover/sync',
        headers={'Authorization': f'Bearer {token}'}, json={'batchId': 'MATRIX-TZ-TEST', 'items': [{
            'matrixId': 'MATRIX-TZ', 'fromToolInstance': 'T1', 'toToolInstance': 'T2',
            'fromProduct': 'P1', 'toProduct': 'P2', 'changeoverMinutes': 1,
            'sourceUpdateTime': '2026-10-19T10:00:00'}]})
    assert response.status_code == 422


def test_missing_calendar_is_full_day_block_and_cross_midnight_is_split():
    assert calendar_block_intervals(None, 0, 1440) == [(0, 1440)]
    calendar={'b_working_day': True, 'j_work_periods': [{'start':'22:00','end':'06:00'}]}
    blocks=calendar_block_intervals(calendar, 0, 1440)
    assert blocks == [(0, 1320)]


def test_split_shift_periods_keep_machine_running_through_lunch():
    calendar={'b_working_day': True, 'j_work_periods': [
        {'start':'08:00','end':'12:00'}, {'start':'13:00','end':'18:00'},
    ]}
    # The crew has two periods, but the machine remains powered from the
    # earliest start through the latest end; lunch is not a machine block.
    assert calendar_block_intervals(calendar, 0, 1440) == [(0, 480), (1080, 1440)]


def test_tooling_requirements_normalizes_and_or_groups():
    required, groups = tooling_requirements({'constraints': {'toolIds':['M1'], 'toolGroups': [
        {'mode':'AND','tools':['J1']}, {'mode':'OR','tools':['J2','J3']} ]}})
    assert required == {'M1','J1'} and groups == [['J2','J3']]


def test_combination_transition_policy_is_explicit_and_shared():
    # 组合工装当前按并行切换规则取单项最大值；该规则必须是显式版本化事实，
    # 不能由三个模型各自隐式求和或取最大。
    assert COMBINATION_TRANSITION_MODE == 'max_parallel'
    db = _MatrixDb([
        {'from': 'X', 'to': 'Y', 'resource': 'R-A', 'value': {'c_matrix_id': 'M1', 'n_changeover_minutes': 10}},
        {'from': 'A', 'to': 'B', 'resource': 'R-A', 'value': {'c_matrix_id': 'M2', 'n_changeover_minutes': 60}},
    ])
    previous = {'product_id': 'P1', 'constraints': {'toolIds': ['A', 'X']}}
    current = {'product_id': 'P2', 'constraints': {'toolIds': ['B', 'Y']}}
    gap, _ = matrix_transition_minutes(db, previous, current, 'R-A')
    assert gap == 60


def test_constraint_service_exposes_common_candidate_and_transition_contract():
    assert hasattr(ConstraintService, 'candidate_resources')
    assert hasattr(ConstraintService, 'calendar_blocks')
    assert hasattr(ConstraintService, 'unavailable_blocks')
    assert hasattr(ConstraintService, 'transition')


def test_constraint_service_honors_snapshot_resource_candidates():
    service=ConstraintService(None, None, 120)
    resources=[
        {'c_resource_id':'R-1','c_resource_code':'M-1','j_capability_data':{}},
        {'c_resource_id':'R-2','c_resource_code':'M-2','j_capability_data':{}},
    ]
    operation={'process_code':'P-1','resourceCandidates':['M-2']}
    selected=service.candidate_resources(operation, resources=resources)
    assert [row['c_resource_id'] for row in selected] == ['R-2']


def test_timezone_columns_and_dispatch_task_idempotency_table_exist():
    from sqlalchemy import text
    from app.db.session import SessionLocal
    with SessionLocal() as db:
        timezone_column = db.execute(text("select 1 from information_schema.columns where table_name='t_res_base_resource' and column_name='c_timezone'")).scalar()
        dispatch_table = db.execute(text("select to_regclass('t_int_mes_dispatch_task')")).scalar()
        tooling_instance_table = db.execute(text("select to_regclass('t_mst_tooling_instance')")).scalar()
        baseline_table = db.execute(text("select to_regclass('t_int_production_baseline_row')")).scalar()
    assert timezone_column == 1
    assert dispatch_table == 't_int_mes_dispatch_task'
    assert tooling_instance_table == 't_mst_tooling_instance'
    assert baseline_table == 't_int_production_baseline_row'


def test_mes_push_pure_unknown_task_is_counted_as_failed():
    from fastapi.testclient import TestClient
    from app.main import app
    from sqlalchemy import text
    from app.db.session import SessionLocal
    client=TestClient(app)
    token=client.post('/api/v1/auth/login',json={'username':'admin','password':'admin'}).json()['accessToken']
    with SessionLocal() as db:
        version=db.execute(text("select c_schedule_version_id from t_aps_version_schedule_version where c_schedule_status='formal' order by d_adopted_time desc nulls last limit 1")).scalar()
    if not version:
        return
    response=client.post('/api/v1/integration/mes/push',headers={'Authorization':f'Bearer {token}'},json={'scheduleVersionId':version,'batchId':'PURE-UNKNOWN-TEST','taskIds':['UNKNOWN-001']})
    assert response.status_code==200
    body=response.json()
    assert body['total']==1 and body['success']==0 and body['failed']==1
    assert body['items'][0]['taskId']=='UNKNOWN-001' and body['items'][0]['status']=='failed'


def test_mes_fault_event_matches_resource_code_and_blocks_capacity():
    from datetime import datetime, timezone, timedelta
    from uuid import uuid4
    from sqlalchemy import text
    from app.db.session import SessionLocal

    suffix=uuid4().hex[:8]
    resource_id=f'FAULT-RESOURCE-{suffix}'
    resource_code=f'FAULT-CODE-{suffix}'
    fault_id=f'FAULT-EVENT-{suffix}'
    recovery_id=f'RECOVERY-EVENT-{suffix}'
    started=datetime(2026, 10, 24, 8, 0, tzinfo=timezone.utc)
    try:
        with SessionLocal() as db:
            db.execute(text("""insert into t_res_base_resource
                (c_resource_id,c_resource_code,c_resource_name,c_workshop_code,c_resource_status,b_enabled)
                values (:id,:code,'故障匹配测试设备','前道','available',true)
                on conflict(c_resource_id) do update set c_resource_code=excluded.c_resource_code"""),
                       {'id':resource_id,'code':resource_code})
            db.execute(text("""insert into t_mes_actual_execution
                (c_event_id,c_event_type,d_event_time,c_equipment_status,j_event_data,c_idempotency_key)
                values (:fault,'device_fault',:fault_time,'fault',cast(:fault_data as jsonb),:fault_key),
                       (:recovery,'device_recovered',:recovery_time,'recovered',cast(:recovery_data as jsonb),:recovery_key)
                on conflict(c_event_id) do nothing"""), {
                'fault':fault_id,'fault_time':started+timedelta(minutes=10),'fault_data':'{"resourceCode":"'+resource_code+'"}','fault_key':fault_id,
                'recovery':recovery_id,'recovery_time':started+timedelta(minutes=40),'recovery_data':'{"resourceCode":"'+resource_code+'"}','recovery_key':recovery_id,
            })
            db.commit()
            blocks=mes_fault_intervals(db, resource_id, started, 120)
        assert blocks == [(10,40)]
    finally:
        with SessionLocal() as db:
            db.execute(text('delete from t_mes_actual_execution where c_event_id in (:fault,:recovery)'), {'fault':fault_id,'recovery':recovery_id})
            db.execute(text('delete from t_res_base_resource where c_resource_id=:id'), {'id':resource_id})
            db.commit()
