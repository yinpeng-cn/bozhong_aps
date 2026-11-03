"""Material names are source model names, not material numbers or dimensions."""
import json
import subprocess
from pathlib import Path

from app.api.orders import list_orders

ROOT = Path(__file__).parents[2]


def test_order_list_and_pool_preserve_latin_material_name_and_source_code():
    row = {
        'c_order_id': 'MO-1-5010000068732', 'c_order_no': 'MO-1',
        'c_customer_id': 'C-1', 'c_customer_name': '客户',
        'c_product_id': '5010000068732', 'c_product_name': 'TXKRM0687S-32',
        'c_specification': '18*23*10', 'c_material_ready_status': 'UNKNOWN',
        'c_order_status': 'pending_schedule', 'n_order_quantity': 1000,
    }

    class Result:
        def __init__(self, rows): self.rows = rows
        def mappings(self): return self
        def all(self): return self.rows
        def one(self): return self.rows[0]

    class ReadOnlyDB:
        def execute(self, statement, params=None):
            sql = str(statement)
            assert sql.startswith('select '), 'Name lookup must not write orders'
            if 'count(*) as total' in sql:
                return Result([{'total': 1, 'unlocked': 1, 'locked': 0}])
            return Result([row])

    result = list_orders(page=1, page_size=20, include_readiness=False, db=ReadOnlyDB(), user={})
    assert result['items'][0]['c_product_display_name'] == 'TXKRM0687S-32'
    script = r'''
const fs=require('fs');
const source=fs.readFileSync('js/app.js','utf8');
const begin=source.indexOf('window.BZPrototypeState={');
const end=source.indexOf('\n};',begin)+3;
const helper=source.match(/function poolProductName\(row\)\{[^\n]+\}/)[0];
const window={},orders=[],poolMeta={};
new Function('window','orders','poolMeta','items',
  'let poolSequenceOrder=[];const poolKey=o=>o._backendId||o[0];const renderOrders=()=>{};const updatePoolSortUI=()=>{};'+helper+source.slice(begin,end)+';window.BZPrototypeState.hydrateOrders(items);'
)(window,orders,poolMeta,JSON.parse(process.argv[1]));
const order=orders[0];
if(order[2]!=='TXKRM0687S-32')throw Error('Pool replaced the material name with a code');
if(order._productSource!=='5010000068732')throw Error('Source material key was changed');
if(poolMeta[order._backendId].spec!=='18*23*10')throw Error('Specification was changed');
if(poolMeta[order._backendId].productName!=='TXKRM0687S-32')throw Error('Drawer metadata lost the name');
console.log('material name, code and specification remain distinct');
'''
    completed = subprocess.run(['node', '-e', script, json.dumps(result['items'], ensure_ascii=False)], cwd=ROOT, capture_output=True, text=True, check=True)
    assert 'remain distinct' in completed.stdout
