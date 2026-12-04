"""Regression coverage for tool outages in preparation, production and inherited plans."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.scheduling import unified_model
from app.scheduling.constraint_model import eligible_tool_instances, tooling_unavailable_intervals
from app.scheduling.planning_models import scenario_policy
from app.scheduling.snapshot_builder import build_planning_snapshot


START = datetime(2026, 11, 24, 1, tzinfo=timezone.utc)
MACHINE = {'c_resource_id':'press', 'c_resource_code':'P', 'c_workshop_code':'print',
           'j_capability_data':{'processCodes':['PRINT']}}


@pytest.mark.parametrize('mode', ['primary','rolling','promise'])
@pytest.mark.parametrize('same_machine', [True,False])
def test_tool_reference_never_reserves_capacity(monkeypatch, mode, same_machine):
    solver = unified_model.UnifiedCPSATSolver(None, START, 100, workers=1)
    monkeypatch.setattr(unified_model, 'device_bindings', lambda db,codes:{})
    monkeypatch.setattr(solver.service, 'calendar_blocks', lambda r:[])
    monkeypatch.setattr(solver.service, 'unavailable_blocks', lambda r:[])
    monkeypatch.setattr(solver.service, 'transition', lambda *args, **kwargs:(0,None))
    second = {**MACHINE,'c_resource_id':'other','c_resource_code':'Q'}
    jobs = [{'task_id':str(i),'order_id':str(i),'process_id':'print','quantity':1,'duration_minutes':20,
             'metadata':{'process_code':'PRINT','constraints':{'resourceCandidates':[rid], 'toolIds':['M-03']}}}
            for i,rid in enumerate(['press','press' if same_machine else 'other'])]
    snapshot = build_planning_snapshot(data_baseline_id='test',rule_version_id='test',tasks=jobs,resources=[MACHINE,second])
    result = solver.solve(snapshot, scenario_policy(mode))
    assert not result.conflicts
    first, second = sorted(result.tasks,key=lambda t:t['start'])
    assert (first['end'] <= second['start']) == same_machine
    assert not first['tool_instance_ids'] and not second['tool_instance_ids']


@pytest.mark.parametrize(('ids','expected'), [([],['MODEL']), (['one'],['M-03']), (['one','two'],['MODEL'])])
def test_display_identifies_only_confirmed_instance(ids,expected):
    catalog = unified_model.ToolingDisplay(None)
    catalog.models = {'fixture':{'c_tool_code':'MODEL','c_workshop_code':'print'}}
    catalog.instances = {'fixture':ids}
    catalog.rows = [{'c_tool_instance_id':i,'c_instance_code':'M-03','c_workshop_code':'print',
                     'master_workshop':'print','j_process_codes':['PRINT'],'bound_processes':['PRINT']} for i in ids]
    assert catalog.for_operation({'process_code':'PRINT','constraints':{'toolIds':['fixture']}}, MACHINE) == expected
