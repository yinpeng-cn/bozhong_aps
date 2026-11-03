"""BOM labels change presentation while route/process identities stay stable."""
import importlib.util
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).parents[2]


def source_adapter():
    spec = importlib.util.spec_from_file_location('bom_name_adapter', ROOT / 'integration/node-red/k3cloud_source_adapter.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_bom_labels_preserve_use_and_group_codes():
    result = source_adapter()._bom_route_metadata({
        'Id': 123, 'Number': '401000003802', 'BOMUSE': '99',
        'GROUP': {'Number': 'GROUP-1', 'Name': [{'Key': 2052, 'Value': '礼品袋'}]},
    })
    assert result['name'] == '通用＋礼品袋'
    assert result['bomUseCode'] == '99'
    assert result['bomGroupCode'] == 'GROUP-1'
    assert result['bomGroupName'] == '礼品袋'
    assert result['bomNumber'] == '401000003802'


def test_missing_group_and_unknown_use_are_not_invented():
    helper = source_adapter()._bom_route_metadata
    assert helper({'BOMUSE': '99', 'GROUP': None})['name'] == '通用＋未维护分组'
    assert helper({'BOMUSE': '5', 'GROUP': {'Number': 'CODE'}})['name'] == '用途5＋未维护分组'
    assert helper({})['name'] == '未维护用途＋未维护分组'


def test_source_payload_uses_bom_labels_without_changing_route_or_process_keys(monkeypatch):
    adapter = source_adapter()

    class Client:
        def query(self, form_id, fields, filters=None, limit=100):
            if form_id == 'PRD_MO':
                return [[1, 'SD-001', None, 'C', '401000003802', 'KRG10038S-2', 10, None, '2026-12-01', None, 'C-1', '客户', '', '23*15*7', '4', 'SCDD031_SYS', '直接入库-包装普通生产']]
            if form_id == 'ENG_BOM':
                return [[123, '401000003802', '旧名称', '401000003802', 'KRG10038S-2', 'C']]
            return []

        def view(self, form_id, params):
            assert form_id == 'ENG_BOM'
            return {'Id': 123, 'Number': '401000003802', 'BOMUSE': '99',
                    'GROUP': {'Number': 'G-1', 'Name': [{'Key': 2052, 'Value': '礼品袋'}]},
                    'T_ENG_BOMgxmx': [{'Seq': 1, 'F_ywzc_gxid': {'Id': 77, 'Number': 'A1', 'Name': [{'Key': 2052, 'Value': '印刷4色对开'}]}}]}

    monkeypatch.setattr(adapter, 'K3Client', Client)
    route = adapter.build_payload()['entities']['routes'][0]
    assert route['name'] == '通用＋礼品袋'
    assert route['routeId'] == '123'
    assert route['routeCode'] == '401000003802'
    assert route['processes'][0]['processId'] == '123-A1'
    assert route['structure'] == ['印刷4色对开']
    assert route['source'] == 'K3_ENG_BOM.T_ENG_BOMgxmx'


def test_frontend_route_name_uses_bom_labels_and_preserves_manual_routes():
    script = r'''
const fs=require('fs');
const source=fs.readFileSync('js/process-tooling-v1983.js','utf8');
const begin=source.indexOf('  function bomRouteDisplayName(');
const end=source.indexOf('  function routeCategoryLabel(',begin);
const name=new Function(source.slice(begin,end)+';return bomRouteDisplayName;')();
if(name({name:'401000003802',bomUseCode:'99',bomUseName:'通用',bomGroupName:'礼品袋'})!=='通用＋礼品袋')throw Error('BOM labels lost');
if(name({bomUseName:'通用',bomGroupName:null})!=='通用＋未维护分组')throw Error('Missing group invented');
if(name({name:'人工维护路线'})!=='人工维护路线')throw Error('Manual route name changed');
console.log('BOM route display passed');
'''
    result = subprocess.run(['node', '-e', script], cwd=ROOT, check=True, capture_output=True, text=True)
    assert 'BOM route display passed' in result.stdout
