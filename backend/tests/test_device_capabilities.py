from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.device_capabilities import device_capability_items, supported_size
from app.scheduling.constraint_model import resource_capability_matches


def device(code, **overrides):
    return {'c_resource_code': code, 'c_resource_name': '模切机', 'c_resource_status': 'available',
            'c_workshop_code': '印刷车间', 'workshopBindingStatus': 'active', 'b_enabled': True,
            'sourceSystem': 'APS本地配置', 'j_capability_data': {}, 'process_bindings': [], **overrides}


def test_visible_records_use_page_status_labels_and_contiguous_numbers():
    cap = {'processCodes': ['legacy']}
    binding = {'processCode': 'P2', 'processName': '模切', 'priority': 2, 'bindingId': 'internal'}
    rows = [device('off', b_enabled=False), device('1', c_resource_status='offline'),
            device('replay', sourceSystem='联试/回放数据'),
            device('2', c_resource_status='maintenance', workshopBindingStatus='pending',
                   process_bindings=[binding], j_capability_data=cap), device('3')]
    items = device_capability_items(rows, {})
    assert [(i['sequence'], i['deviceCode'], i['status']) for i in items] == [
        (1, '1', '关机'), (2, '2', '维修'), (3, '3', '开机')]
    assert items[0]['processes'] == []
    assert items[1] == {'sequence': 2, 'deviceCode': '2', 'deviceName': '模切机', 'status': '维修',
                        'workshop': '待配置', 'supportedSize': {'unit': 'mm', 'label': '不限尺寸'},
                        'processes': [{'code': 'P2', 'name': '模切', 'priority': 2}]}


def test_legacy_catalog_resolution_and_saved_local_processes_match_the_page():
    catalog = {'P1': '制袋', 'P2': '包装', 'P3': '包装'}
    caps = [{'process': '制袋、P2,本地工艺', 'processPriorities': {'制袋': '3'}},
            {'processCodes': ['local'], 'process': ['ignored']}, {'process': ['本地工艺']},
            {'process': ['包装']}, {'processCodes': [], 'process': ['ignored']}]
    items = device_capability_items([device(str(i), j_capability_data=cap) for i, cap in enumerate(caps)], catalog)
    assert [i['processes'] for i in items] == [
        [{'code': 'P1', 'name': '制袋', 'priority': 3}, {'code': 'P2', 'name': '包装', 'priority': 0}],
        [{'code': 'local', 'name': 'local', 'priority': 0}],
        [{'code': None, 'name': '本地工艺', 'priority': 0}],
        [{'code': None, 'name': '包装', 'priority': 0}], []]


def test_size_fields_round_trip_one_sided_and_legacy_limits():
    legacy = {'length_min': '1.25', 'lengthMax': 80, 'width_min': '0', 'width_max': '90', 'heightMin': 3}
    assert supported_size({'sizeRange': legacy}) == {
        'unit': 'mm', 'lengthMin': 1.25, 'lengthMax': 80, 'widthMax': 90, 'heightMin': 3,
        'label': '长 1.25–80，宽 ≤90，高 ≥3'}
    assert supported_size({'dimensionRange': {}, 'sizeRange': legacy}) == {'unit': 'mm', 'label': '不限尺寸'}


def test_workbook_process_aliases_follow_the_selected_device_process():
    capability = {'processCodes': ['EQ-PRINT'], 'routeProcessAliases': {'EQ-PRINT': ['1056', 'A2']}}
    row = device('001', j_capability_data=capability)
    assert resource_capability_matches(row, {'process_code': 'A2'})
    assert resource_capability_matches(row, {'process_code': 'EQ-PRINT'})
    assert not resource_capability_matches(row, {'process_code': 'A1'})
    capability['processCodes'] = ['EQ-MONO-PRINT']
    assert not resource_capability_matches(row, {'process_code': '1056'})
