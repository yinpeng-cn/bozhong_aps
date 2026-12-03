"""Partial MES reporting splits only the requested remainder in a rolling version."""
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.api.scheduling import _default_rolling_tasks, _paused_predecessors, rolling_task_selection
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


def test_only_explicit_partial_and_unstarted_downstream_can_move():
    selected = task()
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
    reported = task('reported', 2, c_order_id='other-order', dispatch_status='success')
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


def test_verified_split_retains_working_segments_and_single_event_source():
    source=task()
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
