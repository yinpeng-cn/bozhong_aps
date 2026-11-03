import json
import subprocess
from pathlib import Path


def test_node_red_retry_and_timeout_functions_execute_expected_branches():
    flow_path = Path(__file__).parents[2] / 'integration' / 'node-red' / 'aps_production_sync_flow.json'
    script = r'''
const fs = require('fs');
const flow = JSON.parse(fs.readFileSync(process.argv[1], 'utf8'));
const source = id => flow.find(node => node.id === id).func;

function run(id, msg, envValues = {}, timerImpl = setTimeout) {
  const values = new Map();
  const errors = [];
  const warns = [];
  const env = { get: key => envValues[key] };
  const flowContext = { get: key => values.get(key), set: (key, value) => values.set(key, value) };
  const node = { error: (error, errorMsg) => errors.push({ error, errorMsg }), warn: value => warns.push(value) };
  const fn = new Function('msg', 'env', 'flow', 'node', 'setTimeout', 'clearTimeout', source(id));
  const output = fn(msg, env, flowContext, node, timerImpl, () => {});
  return { output, values, errors, warns, node };
}

let result = run('aps-aps-retry-router', { statusCode: 503, batchId: 'B-1', entity: 'orders' }, { SYNC_RETRY_COUNT: '3', SYNC_RETRY_BASE_MS: '10' });
if (!result.output[1] || result.output[1].apsRetryCount !== 1 || result.output[1].delay !== 10) throw new Error('APS retry branch failed');
result = run('aps-aps-retry-router', { statusCode: 503, apsRetryCount: 3, batchId: 'B-1', entity: 'orders' }, { SYNC_RETRY_COUNT: '3' });
if (!result.output[0] || result.output[0].syncRetryExhausted !== true) throw new Error('APS retry exhaustion failed');

result = run('aps-source-retry-router', { statusCode: 502, batchId: 'B-2' }, { SYNC_RETRY_COUNT: '3', SYNC_RETRY_BASE_MS: '20' });
if (!result.output[1] || result.output[1].sourceRetryCount !== 1 || result.output[1].delay !== 20) throw new Error('source retry branch failed');

let timerCallback;
const fakeTimer = callback => { timerCallback = callback; return { timer: true }; };
result = run('aps-sync-audit', { statusCode: 200, batchId: 'B-3', entity: 'orders', batchEntityCount: 2, sourceUpdatedAt: '2026-10-24T00:00:00Z' }, { SYNC_BATCH_TIMEOUT_MS: '1' }, fakeTimer);
if (result.errors.length !== 0 || !timerCallback) throw new Error('audit timer was not installed');
timerCallback();
if (result.errors.length !== 1 || !String(result.errors[0].error).includes('超时')) throw new Error('timeout alert failed');

result = run('aps-normalize', {
  syncMode: 'incremental', batchId: 'B-MES',
  payload: {
    sourceUpdatedAt: '2026-10-24T00:00:00Z',
    scheduleVersionId: 'V-FORMAL', mesReceiptBatchId: 'MES-BATCH-1',
    entities: {
      mesEvents: [{ taskId: 'T-1', eventType: 'report', eventTime: '2026-10-24T08:00:00+08:00', reportQuantity: 1 }],
      mesDeviceEvents: [{ eventId: 'E-1', eventType: 'device_fault', eventTime: '2026-10-24T08:01:00+08:00', resourceCode: 'R-1' }],
      mesReceipts: [{ taskId: 'T-1', status: 'accepted' }]
    }
  }
}, { APS_BASE_URL: 'http://aps.local', APS_TOKEN: 'token' });
if (!result.output[0] || result.output[0].length !== 3) throw new Error('MES entity split failed');
const mesMessages = result.output[0];
const eventMessage = mesMessages.find(item => item.entity === 'mesEvents');
const deviceMessage = mesMessages.find(item => item.entity === 'mesDeviceEvents');
const receiptMessage = mesMessages.find(item => item.entity === 'mesReceipts');
if (eventMessage.payload.taskId !== 'T-1' || !eventMessage.url.endsWith('/mes/events')) throw new Error('MES event mapping failed');
if (deviceMessage.payload.eventId !== 'E-1' || !deviceMessage.url.endsWith('/mes/device-events')) throw new Error('MES device event mapping failed');
if (receiptMessage.payload.batchId !== 'MES-BATCH-1' || receiptMessage.payload.scheduleVersionId !== 'V-FORMAL') throw new Error('MES receipt mapping failed');
if (mesMessages.some(item => item.batchEntityCount !== 3)) throw new Error('MES batch count failed');

console.log('node-red runtime branches ok');
'''
    completed = subprocess.run(
        ['node', '-e', script, str(flow_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert 'node-red runtime branches ok' in completed.stdout
