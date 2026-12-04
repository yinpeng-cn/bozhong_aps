"""Saving a variant must preserve the public route and freeze older variants."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.api import master


def step(code, sequence):
    return {'processId':code, 'processCode':code, 'processName':code, 'sequenceNo':sequence,
            'standardDuration':1, 'durationUnit':'minute', 'constraints':{}}


def test_first_variant_save_leaves_standard_and_siblings_independent(monkeypatch):
    writes = {}
    monkeypatch.setattr(master, '_write_process_rows', lambda db, route, rows:writes.update({route:rows}))
    old = {'processes':[step('A',1), step('B',2)], 'variants':[{'code':'std','config':{}},
           {'code':'legacy','orders':['old'],'config':{}}]}
    new = {'variants':deepcopy(old['variants']) + [
        {'code':'custom','orders':['new'],'config':{'takt':{'C':{'rate':'300 件/小时','prep':7}}},
         'processes':[step('B',1),step('C',2),step('A',3)]}]}
    saved = master._save_route_data(None,'public',new,old,write_standard=False)
    assert 'public' not in writes
    assert saved['structure']==['A','B']
    legacy,custom = saved['variants'][1:]
    assert [r['processCode'] for r in writes[legacy['routeId']]]==['A','B']
    assert [r['processCode'] for r in writes[custom['routeId']]]==['B','C','A']
    assert custom['processes'][1]['constraints']['processPrepMinutes']==7
    assert {r['processId'] for r in legacy['processes']}.isdisjoint(r['processId'] for r in custom['processes'])
    edited = master._save_route_data(None,'public',{'processes':[step('B',1),step('A',2)],
        'variants':deepcopy(saved['variants'])},saved)
    assert [r['processCode'] for r in writes['public']]==['B','A']
    assert edited['variants'][1:]==saved['variants'][1:]


def test_overlapping_special_order_assignments_are_rejected(monkeypatch):
    monkeypatch.setattr(master, '_write_process_rows', lambda *args:None)
    data={'processes':[step('A',1)], 'variants':[{'code':'std','orders':['one']},
          {'code':'v1','orders':['one']},{'code':'v2','orders':['one']}]}
    with pytest.raises(HTTPException) as error:
        master._save_route_data(None,'public',data,{})
    assert error.value.status_code==422
