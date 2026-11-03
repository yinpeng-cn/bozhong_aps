"""Explicitly enabled integration tests use SELECT-only, in-query fixtures.

APS_READONLY_ROUTE_TESTS=1 enables PostgreSQL syntax/selection checks. The
fixture CTEs shadow all three business tables; no business rows are accessed.
"""
import os
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import text

ROOT = Path(__file__).parents[2]


@pytest.fixture(scope='module')
def scoped_routes():
    if os.getenv('APS_READONLY_ROUTE_TESTS') != '1':
        pytest.skip('explicit read-only PostgreSQL verification only')
    from app.api.master import _pool_routes
    from app.db.session import SessionLocal

    fixtures = '''with t_ord_base_production_order(
        c_order_id,c_order_no,c_order_line_no,c_product_id,c_specification,
        c_order_status,c_route_id,c_route_code) as (values
        ('o1','MO-1','1','p1',null,'pending','r1','ROUTE-1'),
        ('o2','MO-1','2','p1',null,'locked','r1','ROUTE-1'),
        ('o3','MO-2',null,'p2',null,'pending',null,'ROUTE-2'),
        ('o4','MO-3',null,'p3',null,'scheduled',null,null),
        ('excluded','EXCLUDED',null,'px',null,'source_excluded','rx','EXCLUDED'),
        ('stale','STALE',null,'p1',null,'pending','deleted','ROUTE-1'),
        ('wrong','WRONG',null,'p1',null,'pending','rx','EXCLUDED'),
        ('alias','ALIAS',null,'code4',null,'pending',null,null)
    ),t_mst_product_product(c_product_id,c_product_code,c_product_name,c_specification) as (values
        ('p1','code1','TXKRM0687S-1','spec1'),('p2','code2','物料二',null),
        ('p3','code3','物料三',null),('px','codex','不应出现',null),
        ('p4','code4','通过物料编码关联',null)
    ),t_mst_route_process_route(c_route_id,c_route_code,c_route_version,
        c_product_id,c_route_status,j_route_data) as (values
        ('r1','ROUTE-1','1','p1','inactive','{"processes":[]}'::jsonb),
        ('history','HISTORY','9','p1','active','{}'::jsonb),
        ('r2old','ROUTE-2','1','p2','active','{}'::jsonb),
        ('r2','ROUTE-2','2','p2','active','{}'::jsonb),
        ('r3','ROUTE-3','1','p3','active','{}'::jsonb),
        ('r3inactive','ROUTE-3','2','p3','inactive','{}'::jsonb),
        ('rx','EXCLUDED','1','px','active','{}'::jsonb),
        ('r4','ROUTE-4','1','p4','active','{}'::jsonb)
    ),pool as ('''

    with SessionLocal() as connection:
        connection.execute(text('set transaction read only'))

        class FixtureDatabase:
            def execute(self, statement):
                sql = str(statement)
                assert sql.startswith('with pool as (')
                # Every referenced business relation is a CTE above.
                return connection.execute(text(sql.replace('with pool as (', fixtures, 1)))

        yield _pool_routes(FixtureDatabase())
        connection.rollback()


def test_scope_excludes_history_and_excluded_orders(scoped_routes):
    assert {r['c_route_id'] for r in scoped_routes['items']} == {'r1','r2','r3','r4'}
    assert {o['c_order_id'] for o in scoped_routes['orders']} == {'o1','o2','o3','o4','stale','wrong','alias'}


def test_explicit_bom_version_is_kept_and_missing_or_wrong_routes_are_not_replaced(scoped_routes):
    orders = {o['c_order_id']:o for o in scoped_routes['orders']}
    assert orders['o1']['c_route_id'] == 'r1'
    assert orders['o3']['c_route_id'] == 'r2'
    assert orders['o4']['c_route_id'] == 'r3'
    assert orders['stale']['c_route_id'] is None
    assert orders['wrong']['c_route_id'] is None
    assert scoped_routes['unmatchedOrderCount'] == 2


def test_pool_material_names_and_line_suffixes(scoped_routes):
    orders = {o['c_order_id']:o for o in scoped_routes['orders']}
    assert orders['o1']['c_product_display_name'] == 'TXKRM0687S-1'
    assert orders['o1']['c_order_display_no'] == 'MO-1-01'
    assert orders['o2']['c_order_display_no'] == 'MO-1-02'
    assert orders['alias']['c_route_id'] == 'r4'
    assert orders['alias']['c_product_display_name'] == '通过物料编码关联'


def test_default_route_contract_is_unchanged():
    from app.api.master import routes

    class Database:
        def execute(self, statement):
            assert 'production_order' not in str(statement)
            return self

        def mappings(self): return self
        def all(self): return [{'c_route_id':'historical'}]

    assert routes(db=Database(),user={}) == {'items':[{'c_route_id':'historical'}]}


def test_flow_codes_escape_html_preserve_leading_zeros_and_repeated_names():
    script = r'''
const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync('js/process-tooling-v1983.js','utf8');
const begin=source.indexOf('  function renderRouteStructure(');
const end=source.indexOf('  function renderRoutes(',begin);
const esc=v=>String(v??'').replace(/[&<>"']/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
const render=new Function('esc',source.slice(begin,end)+';return renderRouteStructure;')(esc);
const html=render({structure:['包装','包装','<img onerror="bad">'],processes:[
 {sequenceNo:2,processName:'包装',processCode:'0120'},
 {sequenceNo:1,processName:'包装',processCode:'0082'},
 {sequenceNo:3,processName:'<img onerror="bad">',processCode:'<script>'}
]});
assert(html.indexOf('0082')<html.indexOf('0120'));
assert.equal((html.match(/process-flow-arrow/g)||[]).length,2);
assert(!html.includes('<img'));assert(html.includes('&lt;script&gt;'));
assert(render({structure:['手工工序'],processes:[]}).includes('未维护编号'));
assert(render({structure:[],processes:[]}).includes('待补充工序'));
'''
    subprocess.run(['node','-e',script],cwd=ROOT,check=True,capture_output=True,text=True)


def test_saving_route_keeps_product_id_separate_from_display_name():
    script = r'''
const fs=require('fs'),assert=require('assert');
const source=fs.readFileSync('js/process-tooling-v1983.js','utf8');
const begin=source.indexOf('  async function persistRoute(');
const end=source.indexOf('  function createVariantFromDraft(',begin);
const calls=[],window={BZApi:{request:async(path,options)=>calls.push({path,...options})}};
const persist=new Function('window','routeProcessRows','currentVariant','variants',source.slice(begin,end)+';return persistRoute;')(window,route=>route.processes,null,{});
(async()=>{
 await persist({id:'123',code:'BOM-1',productId:'P-1',products:['TXKRM0687S-1'],structure:['制袋'],processes:[{processCode:'0082',processName:'制袋',standardDuration:0}],bomUseCode:'99',bomGroupName:'礼品袋'});
 assert.equal(calls.length,1);
 const saved=JSON.parse(calls[0].body);
 assert.equal(calls[0].method,'PUT');assert.equal(calls[0].path,'/aps/routes/123');
 assert.equal(saved.productId,'P-1');assert.deepEqual(saved.routeData.products,['TXKRM0687S-1']);
 assert.equal(saved.routeData.processes[0].processCode,'0082');
 assert.equal(saved.routeData.bomGroupName,'礼品袋');
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
    subprocess.run(['node','-e',script],cwd=ROOT,check=True,capture_output=True,text=True)
