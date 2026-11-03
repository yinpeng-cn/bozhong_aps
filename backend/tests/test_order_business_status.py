"""Offline business-status contract: no real ERP calls or database writes."""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from app.api.integration_sync import _order_sync_gate

ROOT = Path(__file__).parents[2]


def adapter_module():
    spec = importlib.util.spec_from_file_location('status_test_adapter', ROOT / 'integration/node-red/k3cloud_source_adapter.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CASES = [
    ({'businessStatus': code}, code not in ('5', '6', '7'))
    for code in ('1', '2', '3', '4', '5', '6', '7', '8')
] + [({'businessStatus': code}, False) for code in (5, 6, 7)] + [
    ({'businessStatusName': name}, False)
    for name in ('完工', '已完工', '结案', '已结案', '结算', '已结算')
] + [
    ({'businessStatus': '4', 'documentStatus': 'C', 'isApproved': True, 'auditStatus': '已审核'}, True),
    ({'businessStatus': '1', 'approvalStatus': 'approved'}, True),
    ({'documentStatus': 'C', 'isAudited': True}, True),
    ({'status': 'approved'}, True),
    ({'businessStatusName': '未完工'}, True),
    ({'businessStatusName': '未结案'}, True),
    ({'businessStatusName': '未结算'}, True),
    ({'FStatus': ' 5 '}, False),
    ({'业务状态': '结算'}, False),
    ({'isCompleted': True}, False),
    ({'isClosed': True}, False),
    ({'isSettled': True}, False),
    ({'status': 'completed'}, False),
    ({'syncEligible': False, 'businessStatus': '1'}, False),
    ({'billTypeCode': 'SCDD031_SYS', 'businessStatus': '4'}, True),
    ({'billTypeCode': 'SCDD03_SYS', 'businessStatus': '4'}, True),
    ({'billTypeName': '直接入库-半成品普通生产', 'businessStatus': '4'}, True),
    ({'billTypeCode': 'SCDD03_SYS', 'businessStatus': '5'}, False),
    ({'billTypeName': '直接入库-包装普通生产', 'businessStatus': '4'}, True),
    ({'billTypeCode': 'OTHER', 'businessStatus': '4'}, False),
    ({'billTypeCode': 'OTHER', 'billTypeName': '直接入库-包装普通生产'}, False),
    ({'billTypeName': '其他生产类型', 'businessStatus': '4'}, False),
    ({'billTypeCode': 'SCDD031_SYS', 'businessStatus': '5'}, False),
    *[({'orderQuantity': q, 'businessStatus': '4'}, expected) for q, expected in [(0,False),(1,False),(499,False),(499.9,False),('499.9',False),(500,True),('500',True),(501,True),(1000,True)]],
    ({'orderQuantity':1000, 'remainingQuantity':100}, True),
    ({}, True),  # Legacy API payloads without source status remain compatible.
]


@pytest.mark.parametrize('item,expected', CASES)
def test_backend_business_status_gate(item, expected):
    eligible, reason = _order_sync_gate(item)
    assert eligible is expected
    assert (reason is None) is expected


def test_both_node_red_flows_filter_same_business_states_and_readiness():
    script = r'''
const fs = require('fs');
const cases = JSON.parse(process.argv[1]);
for (const [file, id] of [['aps_production_sync_flow.json', 'aps-normalize'], ['k3cloud_to_aps_sequential_flow.json', 'k3-prepare']]) {
  const flow = JSON.parse(fs.readFileSync('integration/node-red/' + file, 'utf8'));
  const source = flow.find(node => node.id === id).func;
  const orders = cases.map(([item], i) => ({...item, orderId: 'ORDER-' + i}));
  const expectedIds = cases.flatMap(([, eligible], i) => eligible ? ['ORDER-' + i] : []);
  const body = {entities: {orders, materialReadiness: orders.map(item => ({orderId:item.orderId})), products:[{productId:'P-1'}]}};
  const msg = {batchId:'STATUS-OFFLINE', payload:body};
  const errors = [];
  const output = new Function('msg','env','node',source)(msg, {get:key=>key==='APS_BASE_URL'?'http://127.0.0.1:1':undefined}, {error:e=>errors.push(e),warn:()=>{}});
  if (errors.length) throw new Error(errors.join(','));
  const requests = id==='aps-normalize' ? output[0] : msg.syncQueue;
  for (const entity of ['orders','materialReadiness']) {
    const request = requests.find(item=>item.entity===entity);
    if (JSON.stringify(request.payload.items.map(item=>item.orderId))!==JSON.stringify(expectedIds)) throw new Error(file+' '+entity+' disagrees with status contract');
  }
  if (!requests.find(item=>item.entity==='products')) throw new Error('unrelated master was lost');
  if (body.entities.orders.length!==cases.length || body.entities.materialReadiness.length!==cases.length) throw new Error('source snapshot was mutated');
  if (msg.orderStatusFilter.excludedCount!==cases.length-expectedIds.length) throw new Error('wrong filter count');
  // An entirely excluded batch must not send an empty orders/readiness entity.
  const emptyMsg={batchId:'ALL-TERMINAL',payload:{entities:{orders:[{orderId:'CLOSED',businessStatus:'6'}],materialReadiness:[{orderId:'CLOSED'}]}}};
  const emptyOutput=new Function('msg','env','node',source)(emptyMsg,{get:key=>key==='APS_BASE_URL'?'http://127.0.0.1:1':undefined},{error:e=>errors.push(e),warn:()=>{}});
  const emptyRequests=id==='aps-normalize'?(emptyOutput?.[0]||[]):emptyMsg.syncQueue;
  if (emptyRequests.some(item=>['orders','materialReadiness'].includes(item.entity))) throw new Error('terminal rows forwarded');
}
console.log('both flow contracts passed');
'''
    result = subprocess.run(['node', '-e', script, json.dumps(CASES, ensure_ascii=False)], cwd=ROOT, capture_output=True, text=True, check=True)
    assert 'both flow contracts passed' in result.stdout


def test_k3_source_filters_terminal_rows_before_customer_and_master_mapping(monkeypatch):
    adapter = adapter_module()
    rows = [[i, f'MO-{i}', '2026-11-02', 'C', f'P-{i}', '产品', 1000,
             None, '2026-12-01', None, 'C-1', '客户', '', '', str(i), 'SCDD031_SYS', '直接入库-包装普通生产'] for i in range(1, 8)]

    class SourceClient:
        def query(self, form_id, fields, filters=None, limit=100):
            if form_id == 'PRD_MO':
                assert fields.split(',')[-3:] == ['FStatus', 'FBillType.FNumber', 'FBillType.FName']
                assert filters == "FBillType.FNumber IN ('SCDD03_SYS','SCDD031_SYS') AND FStatus NOT IN ('5','6','7') AND FQty >= 500"
                return rows  # Deliberately simulate an upstream that ignored filtering.
            return []

    monkeypatch.setattr(adapter, 'K3Client', SourceClient)
    result = adapter.build_payload()
    assert [item['businessStatus'] for item in result['entities']['orders']] == ['1','2','3','4']
    assert all(item['documentStatus'] == 'C' for item in result['entities']['orders'])
    assert all(item['billTypeName'] == '直接入库-包装普通生产' for item in result['entities']['orders'])
    assert {p['productId'] for p in result['entities']['products']} == {'P-1','P-2','P-3','P-4'}
    assert result['sourceDiagnostics']['orderStatusFilter']['excludedAfterQuery'] == {'完工':1,'结案':1,'结算':1}


def test_k3_source_rejects_missing_business_status(monkeypatch):
    adapter = adapter_module()

    class MissingStatusClient:
        def query(self, form_id, fields, filters=None, limit=100):
            return [[1,'MO-1',None,'C','P-1','产品',1]] if form_id == 'PRD_MO' else []

    monkeypatch.setattr(adapter, 'K3Client', MissingStatusClient)
    with pytest.raises(adapter.K3Error, match='FStatus'):
        adapter.build_payload()


def test_source_filters_other_bill_types_and_keeps_material_name_separate(monkeypatch):
    adapter = adapter_module()
    sample = json.loads((ROOT / 'kingdee_query_output_20261023_current/order_MO054544.json').read_text())['Result']['Result']
    material = sample['TreeEntity'][0]['MaterialId']
    name = adapter._first(material['Name'])
    specification = adapter._first(material['Specification'])
    row = [1, 'SD-001', None, 'C', material['Number'], name, 1000, None,
           '2026-12-01', None, 'C-1', '客户', '', specification, '4', sample['BillType']['Number'], adapter._first(sample['BillType']['Name'])]

    class SourceClient:
        def query(self, form_id, fields, filters=None, limit=100):
            return [row, [*row[:15], 'OTHER', '其他生产类型']] if form_id == 'PRD_MO' else []

    monkeypatch.setattr(adapter, 'K3Client', SourceClient)
    result = adapter.build_payload()
    assert len(result['entities']['orders']) == 1
    product = result['entities']['products'][0]
    assert product['productName'] == name == 'TXKRM0687S-32'
    assert product['productCode'] == material['Number']
    assert product['specification'] == specification == '18*23*10'
    assert result['sourceDiagnostics']['orderBillTypeFilter']['excludedAfterQuery'] == 1


def test_source_rejects_missing_bill_type(monkeypatch):
    adapter = adapter_module()

    class SourceClient:
        def query(self, form_id, fields, filters=None, limit=100):
            return [[1, 'SD-001', None, 'C', 'P-1', '型号', 1, None, None, None, 'C-1', '客户', '', '', '4']] if form_id == 'PRD_MO' else []

    monkeypatch.setattr(adapter, 'K3Client', SourceClient)
    with pytest.raises(adapter.K3Error, match='FBillType'):
        adapter.build_payload()

