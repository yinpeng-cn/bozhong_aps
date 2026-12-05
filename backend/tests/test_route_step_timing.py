"""The route editor's two timing fields are shared by scheduling and adoption."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.api.master import _route_process_payload
from app.scheduling import constraint_model, unified_model
from app.scheduling.constraint_model import resolve_transition_minutes
from app.scheduling.outsource_inputs import device_bindings, device_changeovers, device_times, process_policy
from app.scheduling.planning_models import scenario_policy
from app.scheduling.snapshot_builder import build_planning_snapshot
from app.services.duration import duration_for_quantity


def test_route_standard_and_order_variant_supply_timing_without_device_takt():
    standard = {'P':{'rate':'18,000 张/小时','prep':10}, 'F':{'rate':'9,000 张/小时','prep':6}}
    variant = {'P':{'rate':'36,000 张/小时','prep':3}}
    processes = [{'processName':'印刷','processCode':code,'standardDuration':99,
                  'constraints':{'setupMinutes':40,'ratePerHour':2}} for code in ('P','F')]
    rows = _route_process_payload('route',{'processes':processes,'variants':[
        {'config':{'takt':standard}}, {'config':{'takt':variant}}]})
    assert [row['constraints']['ratePerHour'] for row in rows] == [18000,9000]
    assert [row['constraints']['processPrepMinutes'] for row in rows] == [10,6]
    for takt,minutes,prep in [(standard,60,10),(variant,30,3)]:
        constraints,_ = process_policy({'takt':takt},'印刷','P',rows[0]['constraints'])
        binding = {'n_standard_takt':None,'c_takt_unit':'piece/hour','n_setup_minutes':45,
                   'c_resource_id':'press','c_resource_code':'P1'}
        assert device_times([binding],18000,constraints) == ({},{})
        assert duration_for_quantity(99,constraints,18000,18000) == minutes
        task = {'product_id':'paper','process_code':'P','specification':'20×30cm','constraints':constraints}
        assert resolve_transition_minutes(None,{},task)[0] == prep
        assert resolve_transition_minutes(None,task,task)[0] == 0
        assert resolve_transition_minutes(None,task,task,opening=True)[0] == 0


def test_unconfigured_step_keeps_device_fallback_and_explicit_zero_prep():
    binding = {'n_standard_takt':300,'c_takt_unit':'piece/hour','n_setup_minutes':20,
               'c_resource_id':'press','c_resource_code':'P1'}
    legacy,_ = process_policy({'takt':{'压痕':{'rate':'按设备能力','prep':0}}},'压痕','C')
    times,setups = device_times([binding],600,legacy)
    assert times['press']==120 and setups['press']==20
    configured,_=process_policy({'takt':{'压痕':{'rate':'600 件/小时','prep':0}}},'压痕','C')
    assert configured['processPrepMinutes']==0
    assert device_times([binding],600,configured)==({'press':120,'P1':120},{})


def test_imported_machine_uses_erp_alias_and_adds_changeover_to_process_preparation():
    db = Mock()
    db.execute.return_value.mappings.return_value.all.return_value = [{
        'c_process_code':'EQ-PRINT', 'aliases':['A2'], 'c_resource_id':'001', 'c_resource_code':'001',
        'n_standard_takt':5000, 'c_takt_unit':'piece/hour', 'n_setup_minutes':90,
    }]
    binding = device_bindings(db, {'A2', 'A1'})
    assert set(binding) == {'A2'}
    constraints = {'ratePerHour':10000, 'processPrepMinutes':10}
    assert device_times(binding['A2'], 5000, constraints) == ({'001':60}, {})
    target = {'product_id':'paper', 'process_code':'A2', 'constraints':constraints,
              'selectedToolInstances':['clamp'], 'reprepare_tooling':True,
              'resource_changeover_minutes':device_changeovers(binding['A2'])}
    assert resolve_transition_minutes(None, {}, target, '001', tool_changeovers={'clamp':15})[0] == 100
    assert resolve_transition_minutes(None, {}, target, '001', tool_changeovers={'clamp':120})[0] == 100
    assert resolve_transition_minutes(None, target, target, '001', opening=True)[0] == 0


def test_physical_tool_history_does_not_add_setup_on_replanning():
    op = {'product_id':'paper','process_code':'P','selectedToolInstances':['clamp'],
          'constraints':{'processPrepMinutes':10},'resource_changeover_minutes':{'R':15}}
    target = {**op,'reprepare_tooling':True}
    assert resolve_transition_minutes(None,op,target,'R',tool_changeovers={'clamp':120})[0] == 10
    assert resolve_transition_minutes(None,{},target,'R',tool_changeovers={'clamp':120})[0] == 25


@pytest.mark.parametrize('scenario', ['primary','rolling','promise'])
def test_solver_exempts_first_opening_only_and_charges_changeover_in_overtime(monkeypatch, scenario):
    start = datetime(2026,11,30,tzinfo=timezone.utc)  # 08:00 Shanghai
    resource = {'c_resource_id':'press','c_resource_code':'R','c_workshop_code':'print',
                'j_capability_data':{'processCodes':['P']}}
    tasks = [
        ('morning','A',0,None,None),
        ('same','A',0,None,'morning'),
        ('daytime','B',180,None,'same'),
        ('overtime','C',745,780,'daytime'),
        ('next-morning','D',1440,1460,'overtime'),
    ]
    snapshot = build_planning_snapshot(data_baseline_id='b', rule_version_id='r', resources=[resource], tasks=[
        {'task_id':key,'order_id':key,'product_id':product,'process_id':'P',
         'quantity':50,'duration_minutes':20,
         'earliest_start':start+timedelta(minutes=earliest),
         'latest_finish':start+timedelta(minutes=latest) if latest else None,
         'predecessor_task_ids':[before] if before else [],
         'metadata':{'process_code':'P','specification':'20×30cm','constraints':{'processPrepMinutes':10,'toolIds':['film']},
                     'resource_changeover_minutes':{'R':15}}}
        for key, product, earliest, latest, before in tasks])
    solver = unified_model.UnifiedCPSATSolver(None, start, 1500, max_time_seconds=5, workers=1)
    monkeypatch.setattr(unified_model, 'device_bindings', lambda db, codes: {
        'P': [{'c_resource_id': 'press', 'j_binding_data': {'processWaitHours': 0}}],
    })
    monkeypatch.setattr(solver.service,'calendar_blocks',lambda resource:[(600,720),(780,1440)])
    monkeypatch.setattr(solver.service,'shift_openings',lambda resource:(0,1440))
    monkeypatch.setattr(solver.service,'unavailable_blocks',lambda resource:[])
    solver.service._tool_changeovers['F1'] = 15
    result = solver.solve(snapshot, scenario_policy(scenario))
    assert result.status == 'optimal', result.conflicts
    actual = {task['task_id']:task for task in result.tasks}
    assert {key:value['setup_minutes'] for key,value in actual.items()} == {
        'morning':0,'same':0,'daytime':25,'overtime':25,'next-morning':0}
    assert actual['same']['start'] == actual['morning']['end']
    assert actual['overtime']['setup_start'] >= start+timedelta(minutes=720)
    assert actual['next-morning']['setup_start'] == start+timedelta(days=1)
    assert actual['morning']['start'] == start
    assert actual['next-morning']['start'] == start+timedelta(days=1)
