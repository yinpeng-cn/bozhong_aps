import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[2] / 'integration' / 'node-red'))
from k3cloud_source_adapter import _duration_minutes, _route_processes, _sales_demand_customers


def test_k3_route_view_maps_process_name_code_and_work_center():
    path = Path(__file__).parents[2] / 'kingdee_query_output_20261023_route' / 'RT000005.json'
    route = json.loads(path.read_text(encoding='utf-8'))['Result']['Result']
    processes, resources = _route_processes(route)
    assert [item['processCode'] for item in processes] == ['PRC000005', 'PRC000008']
    assert [item['processName'] for item in processes] == ['细笔研磨', '细笔浇芯']
    assert all(item['resourceCandidates'] == ['WC000004'] for item in processes)
    assert {item['resourceCode'] for item in resources} == {'WC000004'}
    assert all(item['standardDuration'] == 0 for item in processes)
    assert all(item['constraints']['durationSource'] == 'K3_STANDARD_TIME_MISSING' for item in processes)


def test_k3_duration_reads_activity_quantity_only():
    assert _duration_minutes({'Activity1Qty': 2, 'Activity1UnitID': {'Number': 'hour'}})[0] == 120
    assert _duration_minutes({'Activity1Qty': 30, 'Activity1UnitID': {'Number': 'minute'}})[0] == 30
    assert _duration_minutes({'Activity1Qty': 0, 'LeadTime': 999})[0] == 0


def test_k3_customer_falls_back_to_sales_demand_document():
    class FakeClient:
        def query(self, form_id, fields, filters=None, limit=100):
            assert form_id == 'ZC_SCBOS_SCXQD'
            if filters:
                return [[9, 'SCXQ-MISSING-FROM-TOP', 'C-EXACT', '精确客户']]
            return [[8, 'SCXQ-001', 'C-001', '客户一']]

    rows = [[1, 'MO-001', None, None, 'P-001', '产品', 1, None, None, None, None, None, 'SCXQ-001'],
            [2, 'MO-002', None, None, 'P-002', '产品', 1, None, None, None, None, None, 'SCXQ-MISSING-FROM-TOP']]
    assert _sales_demand_customers(FakeClient(), rows, 10) == {
        'SCXQ-001': ('C-001', '客户一'),
        'SCXQ-MISSING-FROM-TOP': ('C-EXACT', '精确客户'),
    }
