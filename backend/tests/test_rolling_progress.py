"""Partial MES reporting splits only the requested remainder in a rolling version."""
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.api.scheduling import _default_rolling_tasks, _paused_predecessors, _rolling_order_groups, rolling_task_selection
from app.scheduling.outsource_inputs import dispatch_blocks
from app.scheduling.rolling_progress import can_split_reported, reported_prefix, inherited_details, split_tag
from app.scheduling.version_validation import _verified_rolling_splits


START = datetime(2026,11,25,tzinfo=timezone.utc)


def task(id='reported', seq=2, **kw):
    end = START+timedelta(minutes=696)
    stages = [{'start':START.isoformat(), 'end':(START+timedelta(minutes=120)).isoformat()},
              {'start':(START+timedelta(minutes=420)).isoformat(), 'end':end.isoformat()}]
    return {'c_task_id':id, 'c_schedule_version_id':'old', 'c_resource_id':'press',
            'c_order_id':'one','c_order_process_id':'op', 'n_sequence_no':seq,'n_order_quantity':3960,
            'd_plan_start_time':START, 'd_plan_end_time':end, 'n_plan_quantity':Decimal(3960),
            'report_event_count':1, 'actual_quantity':Decimal(2700), 'c_task_status':'running',
            'c_freeze_reason':None,'b_frozen':True, 'j_schedule_details':{
                'resourceId':'press', 'start':START.isoformat(),'end':end.isoformat(),
                'setupStart':(START-timedelta(minutes=30)).isoformat(), 'toolInstanceIds':['die'],
                'workSegments':stages, 'processingMinutes':396,'executionSourceTaskIds':['older']}, **kw}


@pytest.mark.parametrize('change', [
    {'c_task_status':'completed'}, {'c_task_status':'cancelled'}, {'c_task_status':'paused'},
    {'c_task_status':'dispatched', 'actual_quantity':0}, {'c_freeze_reason':'人工冻结'},
    {'j_schedule_details':{'independentFreeze':True}}, {'report_event_count':0},
    {'actual_quantity':3960},
])
def test_execution_and_manual_locks_remain_protected(change):
    row = task(**change)
    assert not can_split_reported(row)
    assert rolling_task_selection([row], ['reported'], ['reported'])[3] == ['reported']


def test_mes_completion_event_keeps_partial_quantity_available_for_manual_rolling():
    row = task(explicit_completion=True, dispatch_status='success')
    assert can_split_reported(row)
    assert rolling_task_selection([row], ['reported'], ['reported'])[0] == {'reported'}


def test_finished_partial_can_move_alongside_planned_successors():
    selected = task(explicit_completion=True)
    other = task('other', 3)
    before = task('before', 1, report_event_count=0, b_frozen=False,c_task_status='planned')
    after = {**before, 'c_task_id':'after', 'n_sequence_no':4}
    excluded = {**after, 'c_task_id':'outside', 'c_order_id':'second'}
    rows=[selected,other,before,after,excluded]
    assert rolling_task_selection(rows, ['reported'], ['reported','other'])[0] == {'reported','after'}
    assert rolling_task_selection(rows)[0] == {'before','after','outside'}


def test_default_replan_includes_unpaused_successors_and_blocks_dispatch():
    planned = task('before', 1, c_task_status='planned', b_frozen=False, report_event_count=0, actual_quantity=0)
    paused = {**planned, 'c_task_id':'paused', 'c_task_status':'paused', 'n_sequence_no':2}
    after = {**planned, 'c_task_id':'after', 'n_sequence_no':3}
    other = {**planned, 'c_task_id':'independent', 'c_order_id':'other-order'}
    reported = task('reported', 2, c_order_id='other-order', dispatch_status='success', explicit_completion=True)
    protected = {**other, 'c_task_id':'mes', 'c_task_status':'dispatched', 'b_frozen':True, 'dispatch_status':'success'}
    done = {**other, 'c_task_id':'done', 'c_task_status':'completed'}
    rows = [planned, paused, after, other, reported, protected, done]
    assert _default_rolling_tasks(rows) == ({'before', 'after', 'independent', 'reported'}, {'reported'})
    assert dispatch_blocks(None, rows) == {'after':'前序工序已暂停或待排产，重排后才能下发'}
    assert _paused_predecessors(rows, [planned, other]) == []
    assert _paused_predecessors(rows, [planned, after, other]) == [paused]
    assert _default_rolling_tasks([paused, done]) == (set(), set())
    assert rolling_task_selection([paused], ['paused'])[3] == ['paused']


def test_default_replan_combines_restored_and_scheduled_tasks():
    scheduled = task('scheduled', 2, c_task_status='planned', b_frozen=False, report_event_count=0, actual_quantity=0)
    pending = {**scheduled, 'c_task_id':'restored', 'c_task_status':'pending_schedule', 'n_sequence_no':1,
               'c_resource_id':None, 'd_plan_start_time':None, 'd_plan_end_time':None}
    assert _default_rolling_tasks([pending, scheduled]) == ({'restored', 'scheduled'}, set())


def test_replan_preview_groups_visible_tasks_only_from_routes_with_scheduling_work():
    def step(task_id, order_id, order_no, sequence, state, product='P1'):
        return {'c_task_id':task_id,'c_order_id':order_id,'c_order_no':order_no,'c_product_id':product,
                'c_order_line_no':order_id,'n_sequence_no':sequence,'c_task_status':state,
                'c_process_name':None,'c_process_code':f'OP{sequence}','n_plan_quantity':500}

    before = step('before', 'one-line', 'MO-1', 1, 'paused')
    after = step('after', 'one-line', 'MO-1', 2, 'pending_schedule')
    downstream = step('downstream', 'one-line', 'MO-1', 3, 'paused')
    sibling = step('sibling', 'one-sibling', 'MO-1', 1, 'planned', 'P2')
    other = step('other', 'two-line', 'MO-2', 1, 'planned')
    hidden = step('hidden', 'one-line', 'MO-1', 0, 'paused')
    paused_order = step('paused-only', 'three-line', 'MO-3', 1, 'paused')
    paused_sibling = step('paused-sibling', 'one-paused', 'MO-1', 1, 'paused')
    scoped_pending = step('scoped-pending', 'four-line', 'MO-4', 1, 'pending_schedule')
    scoped_paused = step('scoped-paused', 'four-line', 'MO-4', 2, 'paused')
    selected = [other, after, sibling, scoped_pending]
    paused = [paused_order, downstream, before, hidden, paused_sibling, scoped_paused]
    visible_ids = {'before', 'after', 'downstream', 'sibling', 'other', 'paused-only', 'paused-sibling', 'scoped-paused'}
    groups = _rolling_order_groups(selected, paused, visible_ids)
    assert [group['orderNo'] for group in groups] == ['MO-1', 'MO-2']
    assert [row['taskId'] for row in groups[0]['tasks']] == ['before', 'after', 'downstream', 'sibling']
    assert groups[0]['tasks'][0]['processName'] == 'OP1'
    assert _rolling_order_groups([], paused, visible_ids) == []


def test_verified_split_retains_working_segments_and_single_event_source():
    source=task(explicit_completion=True)
    history=reported_prefix(source)
    assert history['n_plan_quantity']==2700 and history['d_plan_end_time']==START+timedelta(minutes=570)
    assert history['j_schedule_details']['processingMinutes']==270
    assert history['j_schedule_details']['setupStart']==source['j_schedule_details']['setupStart']
    assert history['j_schedule_details']['toolInstanceIds']==['die']
    assert inherited_details(history)['executionSourceTaskIds']==['older','reported']
    history.update(c_task_id='closed',c_schedule_version_type='rolling')
    remainder={**history,'c_task_id':'replanned','c_task_status':'planned','b_frozen':False,
               'd_plan_start_time':history['d_plan_end_time'],'n_plan_quantity':1260,
               'j_schedule_details':{'rollingSplit':split_tag(source,'remaining')}}
    db=Mock()
    db.execute.return_value.mappings.return_value=[source]
    errors = []
    def validate(rows):
        errors.clear()
        return _verified_rolling_splits(db,rows,[source],lambda code,*args: errors.append(code))
    assert validate([history,remainder]) == {'closed':source} and not errors
    for altered in ({'n_plan_quantity':1259}, {'d_plan_start_time':START}, {'c_order_id':'other'},
                    {'j_schedule_details':{**remainder['j_schedule_details'],'executionSourceTaskIds':['reported']}}):
        assert validate([history,{**remainder,**altered}])=={} and errors==['ROLLING_PROGRESS_CHANGED']
    assert validate([history,history,remainder])=={} and errors
    assert validate([history])=={} and errors


def test_partial_report_locks_running_task_and_allows_later_tasks_to_plan_and_dispatch():
    running = task()
    successor = task('next-step', 3, c_resource_id='other', c_task_status='planned',
                     report_event_count=0, actual_quantity=0, b_frozen=False)
    same_machine = {**successor, 'c_task_id':'next-order', 'c_order_id':'another', 'c_resource_id':'press'}
    rows = [running, successor, same_machine]
    selectable, split = _default_rolling_tasks(rows)
    assert selectable == {'next-step','next-order'} and not split
    assert rolling_task_selection(rows, ['reported','next-step'], ['reported'])[3] == ['reported']
    assert rolling_task_selection(rows, ['next-step'])[0] == {'next-step'}
    assert dispatch_blocks(None, rows) == {}
