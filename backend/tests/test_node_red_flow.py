import json
from pathlib import Path


def test_node_red_flow_has_full_and_incremental_paths_and_all_sync_entities():
    path = Path(__file__).parents[2] / 'integration' / 'node-red' / 'aps_production_sync_flow.json'
    flow = json.loads(path.read_text(encoding='utf-8'))
    assert any(node.get('crontab') == '00 02 * * 0' for node in flow)
    assert any(node.get('crontab') == '05 */2 * * *' for node in flow)
    functions = '\n'.join(node.get('func', '') for node in flow if node.get('type') == 'function')
    for entity in ('customers', 'products', 'routes', 'toolChangeover', 'materialReadiness',
                   'materialInventory', 'resources', 'calendar', 'orders', 'mesReceipts',
                   'mesEvents', 'mesDeviceEvents'):
        assert entity in functions
    assert '/api/v1/integration/mes/receipts' in functions
    assert '/api/v1/integration/mes/events' in functions
    assert '/api/v1/integration/mes/device-events' in functions
    assert 'mesReceiptBatchId' in functions
    assert 'scheduleVersionId' in functions
    assert 'SOURCE_BASE_URL' in functions
    assert 'APS_BASE_URL' in functions
    assert 'lastSuccessAt' in functions
    assert 'batchEntityCount' in functions
    assert 'batch:' in functions


def test_node_red_flow_retries_failures_and_emits_timeout_alerts():
    path = Path(__file__).parents[2] / 'integration' / 'node-red' / 'aps_production_sync_flow.json'
    flow = json.loads(path.read_text(encoding='utf-8'))
    nodes = {node['id']: node for node in flow}
    assert nodes['aps-source-http']['wires'] == [['aps-source-retry-router']]
    assert nodes['aps-aps-http']['wires'] == [['aps-aps-retry-router']]
    # 全量/增量模式通过 GET URL 传递，注入的模式字符串不能再被当作查询体。
    # Node-RED 的 http request 节点在 paytoqs=query 时会对字符串 payload 报 Invalid payload。
    assert nodes['aps-source-http']['paytoqs'] == 'ignore'
    assert nodes['aps-source-http']['method'] == 'use'
    assert nodes['aps-source-retry-router']['wires'] == [
        ['aps-normalize'], ['aps-source-retry-delay'], ['aps-sync-alert']
    ]
    assert nodes['aps-aps-retry-router']['wires'] == [
        ['aps-sync-audit'], ['aps-aps-retry-delay']
    ]
    assert nodes['aps-http-catch']['scope'] == ['aps-aps-http']
    assert nodes['aps-source-catch']['scope'] == ['aps-source-http']
    assert nodes['aps-audit-catch']['scope'] == ['aps-sync-audit']
    assert nodes['aps-config-catch']['scope'] == ['aps-source-request', 'aps-normalize']
    functions = '\n'.join(node.get('func', '') for node in flow if node.get('type') == 'function')
    for marker in (
        'SYNC_RETRY_COUNT', 'SYNC_RETRY_BASE_MS', 'sourceRetryCount',
        'apsRetryCount', 'SYNC_BATCH_TIMEOUT_MS', 'setTimeout',
        'syncRetryExhausted', 'APS_SYNC_ALERT', 'lastSuccessAt'
    ):
        assert marker in functions


def test_k3_sequential_flow_trigger_matches_backend_default_path():
    path = Path(__file__).parents[2] / 'integration' / 'node-red' / 'k3cloud_to_aps_sequential_flow.json'
    flow = json.loads(path.read_text(encoding='utf-8'))
    trigger = next(node for node in flow if node.get('id') == 'k3-http-in')
    assert trigger.get('type') == 'http in'
    assert trigger.get('method') == 'post'
    assert trigger.get('url') == 'api/k3/full-sync'
    ack = next(node for node in flow if node.get('id') == 'k3-http-ack')
    assert 'NODERED_TRIGGER_TOKEN' in ack.get('func', '')
    assert 'NODERED_TRIGGER_UNAUTHORIZED' in ack.get('func', '')
