"""Readiness respects device prerequisites and separates optional route tools from hard requirements."""
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.scheduling import configuration_diagnostics as diagnostics, constraint_model


@pytest.fixture
def bagging(monkeypatch):
    devices = [{'c_resource_id': code, 'c_resource_code': code, 'c_resource_name': f'制袋机 {code}',
                'c_workshop_code': '制袋车间', 'j_capability_data': {'processCodes': ['BAG']},
                'c_resource_status': 'available', 'b_enabled': True} for code in ('016', '017', '018')]
    bindings = [{**r, 'c_process_code': 'BAG', 'n_standard_takt': None, 'c_takt_unit': 'piece/hour',
                 'n_setup_minutes': 0} for r in devices]
    instance = {'c_tool_instance_id': 'bag-die-1', 'master_workshop': '制袋车间',
                'c_workshop_code': '制袋车间', 'j_process_codes': ['BAG'], 'bound_processes': ['BAG']}
    db = Mock()
    db.execute.return_value.mappings.return_value.all.return_value = devices
    monkeypatch.setattr(diagnostics, 'device_bindings', lambda db: {'BAG': bindings})
    monkeypatch.setattr(constraint_model, 'load_tool_process_bindings', lambda db: {'BAG': {'die'}})
    monkeypatch.setattr(constraint_model, 'load_tool_instances', lambda db: {'die': ['bag-die-1']})
    monkeypatch.setattr(constraint_model, 'load_tool_eligibility_rows', lambda db, ids: [instance])

    def check(constraints=None, standard_minutes=0):
        return diagnostics.ConfigurationDiagnostics(db).process_issues(
            {'c_process_code': 'BAG', 'c_process_name': '制袋'}, {'c_product_id': 'bag'},
            constraints or {}, standard_minutes)
    return bindings, instance, check


def test_other_missing_machine_takts_remain_visible_after_a_viable_alternative_is_saved(bagging):
    bindings, _, check = bagging
    for configured in range(4):
        issues, tools = check()
        assert not tools
        assert [i['targets'][0]['id'] for i in issues] == ['016', '017', '018'][configured:]
        assert all(i['required'] == (configured == 0) for i in issues)
        if configured < 3:
            bindings[configured]['n_standard_takt'] = 4000


def test_takt_and_tooling_on_different_machines_leave_the_matching_machine_actionable(bagging):
    bindings, instance, check = bagging
    instance['c_resource_code'] = '018'
    bindings[0]['n_standard_takt'] = 4000
    issues, tools = check()
    assert not tools
    assert {i['targets'][0]['id']: i['required'] for i in issues} == {'017': False, '018': False}
    bindings[2]['n_standard_takt'] = 4000
    issues, tools = check()
    assert not tools
    assert [i['targets'][0]['id'] for i in issues] == ['017'] and not issues[0]['required']


@pytest.mark.parametrize('route_tools', [
    {'toolingOptional': True},  # no editor selection, with an existing global process binding
    {'explicitTooling': True, 'toolIds': ['die']},  # older saved product route
    {'toolingOptional': True, 'toolIds': ['die', 'not-registered']},
    {'toolingOptional': True, 'toolGroups': [{'mode': 'AND', 'tools': ['missing-a', 'missing-b']}]},
])
def test_optional_route_tools_do_not_restrict_a_machine_that_has_takt(bagging, route_tools):
    bindings, instance, check = bagging
    instance['c_resource_code'] = '018'
    bindings[0]['n_standard_takt'] = 4000
    issues, tools = check(route_tools)
    assert not tools
    assert {i['targets'][0]['id']: i['required'] for i in issues} == {'017': False, '018': False}


def test_optional_route_tools_preserve_hard_takt_and_equipment_requirements(bagging):
    _, _, check = bagging
    route_tools = {'toolingOptional': True, 'toolIds': ['not-registered']}
    issues, tools = check(route_tools)
    assert not tools
    assert [i['code'] for i in issues if i['required']] == ['ROUTE_DURATION_MISSING'] * 3
    assert check(route_tools, standard_minutes=30) == ([], [])
    issues, tools = check({**route_tools, 'resourceListRequired': True}, standard_minutes=30)
    assert not tools and [i['code'] for i in issues] == ['RESOURCE_CAPABILITY_MISMATCH']


def test_reports_matching_disabled_machine_without_an_active_takt_binding(monkeypatch):
    db = Mock()
    db.execute.return_value.mappings.return_value.all.return_value = [
        {'c_resource_id': 'powder', 'c_resource_code': 'SIM-EQ-1100', 'c_resource_name': '印粉设备',
         'c_workshop_code': '待配置', 'j_capability_data': {'processCodes': ['1100']},
         'c_resource_status': 'available', 'b_enabled': False},
        {'c_resource_id': 'other', 'c_resource_code': 'OTHER', 'c_resource_name': '其他设备',
         'c_workshop_code': '制袋车间', 'j_capability_data': {'processCodes': ['0082']},
         'c_resource_status': 'available', 'b_enabled': False},
    ]
    monkeypatch.setattr(diagnostics, 'device_bindings', lambda db: {})
    issues, _ = diagnostics.ConfigurationDiagnostics(db).process_issues(
        {'c_process_code': '1100', 'c_process_name': '印粉'}, {'c_product_id': 'bag'}, {}, 5)
    assert len(issues) == 1
    assert issues[0]['code'] == 'RESOURCE_CAPABILITY_MISMATCH'
    assert issues[0]['required']
    assert issues[0]['message'] == '机台 SIM-EQ-1100 已停用、未配置所属车间'
