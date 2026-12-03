"""The selected route variant is the source of the order's actual operations and constraints."""
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.scheduling import unified_model
from app.scheduling.constraint_model import ConstraintService, tooling_requirements
from app.scheduling.outsource_inputs import (
    device_times, effective_order_steps, load_order_policies, process_policy, route_snapshot,
)
from app.scheduling.planning_models import scenario_policy
from app.scheduling.snapshot_builder import build_planning_snapshot
from app.scheduling.work_details import schedule_details
from app.services.order_route import select_order_variant


STD = {'code':'S', 'orders':['ORDER-01','line-1','line-2'], 'config':{'takt':{'PRINT':{'rate':'600 件/小时'}}}}
BOUND = {
    'code':'B', 'routeId':'bound-route', 'orders':['line-1'],
    'processes':[{'processId':'cut','processCode':'CUT'}, {'processId':'print','processCode':'PRINT'}],
    'config': {'takt':{'PRINT':{'rate':'300 件/小时', 'prep':7}},
               'deviceRules':{'PRINT':{'mode':'限定设备','devices':['R2 二号','R3 三号'], 'preferred':'R3 三号'}},
               'tools':{'PRINT':['T1','T2'], 'CUT':[]},
               'outsourceRules':{'CUT':{'mode':'必须委外','leadTimeDays':.5,'capacityPerDay':600,'maxQty':600}}}
}


def policies(*variants):
    db = Mock()
    first, second = Mock(), Mock()
    first.mappings.return_value = [{'route_id':'standard-route', 'c_order_id':f'line-{i}', 'lines':2,
                                    'c_order_no':'ORDER','c_order_line_no':i,'variants':list(variants)}
                                   for i in (1, 2)]
    second.mappings.return_value = []
    db.execute.side_effect = [first, second]
    return load_order_policies(db, ['line-1','line-2'])


def test_specific_stable_id_wins_and_unbound_order_reads_current_standard():
    alias = {'orders':['ORDER-01'],'routeId':'old','code':'old'}
    assert select_order_variant([STD,alias,BOUND], 'line-1','ORDER-01') is BOUND
    selected = policies(STD,BOUND)
    assert selected['line-1']['effectiveRoute'] == 'bound-route'
    assert selected['line-2']['variant'] == 'S'
    changed = policies({**STD, 'config':{'takt':{'PRINT':{'rate':'800 件/小时'}}}},BOUND)
    assert selected['line-1']['revision'] == changed['line-1']['revision']
    assert selected['line-2']['revision'] != changed['line-2']['revision']
    assert process_policy(changed['line-2'],'印刷','PRINT')[0]['ratePerHour'] == 800


def test_order_steps_follow_only_the_selected_variant_in_declared_order():
    policy = policies(STD, BOUND)['line-1']
    db = Mock()
    db.execute.return_value.mappings.return_value.all.return_value = [
        {'c_process_id':'old','c_process_code':'OLD','n_sequence_no':1},
        {'c_process_id':'print','c_process_code':'PRINT','n_sequence_no':2},
        {'c_process_id':'cut','c_process_code':'CUT','n_sequence_no':3}]
    steps = effective_order_steps(db,'line-1',policy)
    assert [(s['n_sequence_no'],s['c_process_code']) for s in steps] == [(1,'CUT'),(2,'PRINT')]
    assert db.execute.call_args.args[1] == {'route':'bound-route'}
    bad = {**policy,'steps':[*policy['steps'],{'processId':'missing'}]}
    assert effective_order_steps(db,'line-1',bad) == []


def test_rules_filter_actual_devices_and_tools_without_borrowing_other_variants_takt():
    policy = policies(STD, BOUND)['line-1']
    c, _ = process_policy(policy,'印刷','PRINT', {'resourceIds':['R1'], 'toolGroups':[{'tools':['wrong']}]})
    devices = [{'c_resource_id':rid,'c_resource_code':rid,'j_capability_data':{'processCodes':['PRINT']}}
               for rid in ('R1','R2','R3')]
    service = ConstraintService(None,datetime.now(timezone.utc),1)
    assert [r['c_resource_id'] for r in service.candidate_resources({'process_code':'PRINT','constraints':c},
                                                                  resources=devices)] == ['R2','R3']
    assert c['preferredResource'] == 'R3'
    assert c['ratePerHour'] == 300 and c['processPrepMinutes'] == 7
    assert tooling_requirements({'constraints':c}) == ({'T1','T2'},[])
    cut, _ = process_policy(policy, '模切','CUT', {'toolIds':['T0']})
    assert tooling_requirements({'process_code':'CUT','constraints':cut}, {'CUT':['T0']}) == (set(),[])
    assert cut['outsourceRule']['mode'] == '必须委外'
    blocked, _ = process_policy({'deviceRules':{'PRINT':{'mode':'排除设备','devices':['R2 二号']}}},'印刷','PRINT')
    bindings = [{'c_resource_id':'R2','c_resource_code':'R2','n_standard_takt':1,
                 'c_takt_unit':'minute','n_setup_minutes':0}]
    assert device_times(bindings, 300, blocked) == ({},{})
    assert [r['c_resource_id'] for r in service.candidate_resources({'process_code':'PRINT','constraints':blocked},
                                                                  resources=devices)] == ['R1','R3']


def test_preferred_device_breaks_a_tie_and_full_route_facts_survive_in_snapshot(monkeypatch):
    policy = policies(STD, BOUND)['line-1']
    c, _ = process_policy(policy, '印刷','PRINT')
    saved = route_snapshot(policy,c,5,'模切 → 印刷')
    # Isolate the resource preference; the previous test checks tool requirements.
    light = {**c,'toolIds':[]}
    resources = [{'c_resource_id':rid,'c_resource_code':rid,'c_workshop_code':'W',
                  'j_capability_data':{'processCodes':['PRINT']}} for rid in ['R2','R3']]
    snapshot = build_planning_snapshot(data_baseline_id='test', rule_version_id='test', resources=resources,
              tasks=[{'task_id':'t','order_id':'o','process_id':'p','quantity':600,'duration_minutes':120,
                      'metadata':{'sequence':2, 'process_code':'PRINT','constraints':light,'route_snapshot':saved}}])
    solver = unified_model.UnifiedCPSATSolver(None,datetime.now(timezone.utc),1440,max_time_seconds=3,workers=1)
    monkeypatch.setattr(solver.service,'calendar_blocks',lambda r:[])
    monkeypatch.setattr(solver.service,'unavailable_blocks',lambda r:[])
    monkeypatch.setattr(solver.service,'transition',lambda *args:(0,None))
    result = solver.solve(snapshot,scenario_policy('primary'))
    assert result.status == 'optimal' and result.tasks[0]['resource_id'] == 'R3'
    actual = schedule_details(result.tasks[0])
    assert actual['routePath'] == '模切 → 印刷' and actual['routeRevision'] == policy['revision']
    frozen, _ = process_policy({'locked':True, 'takt':{'PRINT':{'rate':'1 件/小时'}}},'印刷','PRINT',{},actual)
    assert frozen == c


def test_new_step_on_a_previously_planned_order_reprepares_tooling(monkeypatch):
    import pytest
    from app.scheduling import engine

    db = Mock()
    prior = Mock()
    prior.scalars.return_value = ['replanned']
    prior.tuples.return_value = [('replanned','retired-order-process')]
    occupancy = Mock()
    occupancy.mappings.return_value.all.return_value = []
    db.execute.side_effect = [prior, occupancy, Mock()]
    monkeypatch.setattr(engine, 'process_workshops', lambda db: {})
    capture = {}

    class SnapshotCaptured(Exception):
        pass

    def capture_solve(self, snapshot, policy):
        for row in snapshot.tasks:
            capture[row.task_id] = row.metadata['reprepare_tooling']
        raise SnapshotCaptured

    monkeypatch.setattr(engine.UnifiedCPSATSolver, 'solve', capture_solve)
    operations = [{'task_id': task_id,'order_id':order,'process_id':process,'quantity':600,'duration':30,
                   'constraints':{'toolIds':['T']}} for task_id,order,process in [
                       ('reordered','replanned','replacement-id'), ('added','replanned','new-step'),
                       ('first','fresh','first-step')]]
    with pytest.raises(SnapshotCaptured):
        engine._run_schedule_unified(db,order_ids=['replanned','fresh'],rule_version_id='rule',
            created_by='user',started=datetime.now(timezone.utc),baseline='b',run_id='r',version_id='v',version_no='1',
            operations=operations,resource_rows=[],order_count=2,conflicts=[],order_snapshot=[],
            batch_id='v',source_version_id=None,replaceable={},retained=set(),rule_snapshot={'gradeOrder':['S','A','B','C']})
    assert capture == {'reordered':True,'added':True,'first':False}


def test_retired_formal_variant_keeps_identity_after_its_editor_entry_is_deleted():
    db = Mock()
    first, second = Mock(), Mock()
    db.execute.side_effect = [first, second]
    first.mappings.return_value = [{'route_id':'root','route_locked':True,'bound_route_id':'old-physical-route',
        'formal_route':{'revision':'saved','variant':'retired'},'c_order_id':'line-1','lines':1,
        'c_order_no':'ORDER','c_order_line_no':'1','variants':[STD]}]
    second.mappings.return_value = []
    policy = load_order_policies(db,['line-1'])['line-1']
    assert (policy['variant'],policy['effectiveRoute'],policy['revision']) == ('retired','old-physical-route','saved')


def test_legacy_candidate_checks_the_entire_active_route_without_counting_split_lots_or_finished_steps(monkeypatch):
    from app.scheduling import version_validation
    db = Mock()
    outdated, partly_done, locked = 'reordered', 'partly-done', 'formal'
    rows = [{'c_task_id':task,'c_order_id':order} for task,order in [
        ('moved',outdated),('factory',partly_done),('external',partly_done),('locked',locked)]]
    active = [{'c_order_id':order,'n_sequence_no':seq,'c_process_id':pid}
              for order in (outdated,partly_done) for seq,pid in [(1,'a'),(2,'b')]]
    db.execute.return_value.mappings.return_value = active
    def effective(db, order_id, policy):
        assert order_id != locked
        ids = ['b','a'] if order_id == outdated else ['a','b']
        return [{'n_sequence_no':seq,'c_process_id':pid} for seq,pid in enumerate(ids,1)]
    monkeypatch.setattr(version_validation,'effective_order_steps',effective)
    stale = version_validation.legacy_route_mismatches(db, rows, {row['c_task_id'] for row in rows},
                                                       {locked:{'locked':True}})
    assert stale == {outdated}
