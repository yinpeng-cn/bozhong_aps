"""Check the exact compact model and batched rule precedence independently of a database."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.scheduling import unified_model
from app.scheduling.planning_models import scenario_policy
from app.scheduling.snapshot_builder import build_planning_snapshot
from app.scheduling.transition_lookup import MATRIX_KEYS, MATRIX_MINUTES, TransitionLookup


def test_batched_matrix_ranks_specificity_then_update_order_for_each_tool_pair():
    db = Mock()
    def matrix_row(key, minutes, id):
        return {**dict(zip(MATRIX_KEYS,key)), **dict.fromkeys(MATRIX_MINUTES,0),
                'n_changeover_minutes':minutes, 'c_matrix_id':id}
    # Rows arrive in the database's descending update time and ID order.
    matrices = [matrix_row((None,None,None,None,None),900,'generic'),
                matrix_row((None,'X',None,'P',None),8,'new'),
                matrix_row((None,'X',None,'P',None),300,'older'),
                matrix_row(('B','Y','A','P','R'),13,'most-specific')]
    debug = {'c_product_id':'P','c_process_code':'cut','c_resource_code':None,'n_debug_minutes':10}
    db.execute.side_effect = [
        Mock(**{'mappings.return_value':matrices}), Mock(**{'scalar.return_value':'debug_table'}),
        Mock(**{'mappings.return_value':[debug,{**debug,'c_resource_code':'R','n_debug_minutes':4}]})]
    lookup = TransitionLookup(db)
    assert lookup.matrix_minutes(['B'],['X'],'A','P','R') == (8,'new')
    assert lookup.matrix_minutes(['B'],['X','Y'],'A','P','R') == (13,'most-specific')
    assert lookup.matrix_minutes([],[],'A','P','R') == (900,'generic')
    assert lookup.debug_row('P','cut','R')['n_debug_minutes'] == 4
    assert lookup.debug_row('P','cut','R2')['n_debug_minutes'] == 10
    assert db.execute.call_count == 3


@pytest.mark.parametrize('differing', [False,True])
def test_compact_and_full_sequence_models_agree_and_retain_fixed_predecessor(monkeypatch,differing):
    start = datetime(2026,11,20,8,tzinfo=timezone.utc)
    machines = [{'c_resource_id':id,'c_resource_code':id,'c_workshop_code':'W','j_capability_data':{'processCodes':['P']}}
                for id in ('M1','M2')]
    tasks = [{'task_id':f't{i}', 'order_id':f'o{i}', 'product_id':f'prod{i%2}', 'process_id':'P',
              'duration_minutes':40+i, 'quantity':100,
              'metadata':{'process_code':'P','constraints':{'resourceCandidates':['M1'],'processPrepMinutes':5}}}
             for i in range(4)]
    fixed = [{'task_id':'previous', 'order_id':'other', 'resource_id':'M1', 'start':start-timedelta(hours=2),
              'end':start-timedelta(hours=1)}]
    snapshot = build_planning_snapshot(data_baseline_id='b',rule_version_id='r',tasks=tasks,
                                       resources=machines,formal_occupancy=fixed)
    monkeypatch.setattr(unified_model.ConstraintService,'calendar_blocks',lambda self,r:[(100,160)] if self.horizon>160 else [])
    def run():
        solver = unified_model.UnifiedCPSATSolver(None,start,440,max_time_seconds=4,workers=1)
        monkeypatch.setattr(solver.service,'transition',lambda left,right,code:
                            (18 if differing and left.get('product_id') != right.get('product_id') else 5,None))
        monkeypatch.setattr(solver.service,'unavailable_blocks',lambda r:[])
        return solver.solve(snapshot,scenario_policy('primary'))
    small = run()
    monkeypatch.setattr(unified_model.MachineTransitions,'_independent',lambda self,profile:None)
    full = run()
    assert small.status == full.status == 'optimal'
    assert small.objective_value == full.objective_value
    for result in (small,full):
        previous = 'previous'
        for task in sorted(result.tasks,key=lambda t:t['start']):
            assert task['setup_predecessor_task_id'] == previous
            previous = task['task_id']
