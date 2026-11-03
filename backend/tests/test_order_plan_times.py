"""ERP plan times must stay distinct from import timestamps and calendar years."""
from datetime import datetime
from pathlib import Path
from uuid import uuid4
import importlib.util
import json
import subprocess

import pytest
from sqlalchemy import text

from app.api.integration import sync_orders
from app.api.integration_sync import sync_customers
from app.api.orders import list_orders
from test_customer_grade_policy import grade_db

ROOT = Path(__file__).parents[2]


def adapter():
    spec=importlib.util.spec_from_file_location('plan_time_adapter',ROOT/'integration/node-red/k3cloud_source_adapter.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('raw,expected',[
    ('2026-11-25T16:05:13','2026-11-25T16:05:13+08:00'),
    ('2026-10-28','2026-10-28T00:00:00+08:00'),
    ('2026-11-25T08:05:13Z','2026-11-25T16:05:13+08:00'),
    ('2027-01-10T16:05:13+08:00','2027-01-10T16:05:13+08:00'),
])
def test_plan_time_keeps_business_wall_time(raw,expected):
    assert adapter()._plan_time(raw,'FPlanFinishDate',required=True)==expected


@pytest.mark.parametrize('raw',[None,'','not-a-date'])
def test_missing_or_invalid_finish_never_defaults_to_import_time(raw):
    module=adapter()
    with pytest.raises(module.K3Error,match='不能用导入时间'):
        module._plan_time(raw,'FPlanFinishDate',required=True)


def test_both_source_types_map_each_lines_plan_times(monkeypatch):
    module=adapter()
    rows=[
        [1,'SEMI','2026-11-02','C','P1','半成品',1000,'2026-10-31','2026-11-25T16:05:13',None,'C','客户','','','4','SCDD03_SYS','直接入库-半成品普通生产'],
        [2,'PACK','2026-11-02','C','P2','包装',1000,'2026-11-26','2026-11-29T17:30:00',None,'C','客户','','','4','SCDD031_SYS','直接入库-包装普通生产'],
    ]
    class Source:
        def query(self,form,fields,filters=None,limit=100):return rows if form=='PRD_MO' else []
    monkeypatch.setattr(module,'K3Client',Source)
    result=module.build_payload()['entities']['orders']
    assert [r['plannedFinishTime'] for r in result]==['2026-11-25T16:05:13+08:00','2026-11-29T17:30:00+08:00']
    assert all(r['customerDueTime']==r['plannedFinishTime']!=r['sourceUpdateTime'] for r in result)


def test_real_order_sync_uses_finish_and_preserves_legacy_metadata(grade_db):
    db=grade_db;user={'sub':'plan-time-test'}
    sync_customers({'batchId':uuid4().hex,'items':[{'customerId':'C','customerName':'客户'}]},db=db,user=user)
    db.execute(text("insert into t_mst_product_product(c_product_id,c_product_code,c_product_name,c_unit) values('P','P','产品','件')"));db.commit()
    item={'orderId':'TIME','customerId':'C','productId':'P','orderQuantity':1000,'quantityUnit':'件',
          'customerDueTime':'2026-11-02T00:00:00+08:00','plannedStartTime':'2026-10-31T00:00:00+08:00',
          'plannedFinishTime':'2027-01-10T16:05:13+08:00','materialReadyStatus':'UNKNOWN',
          'billTypeCode':'SCDD03_SYS','billTypeName':'直接入库-半成品普通生产','sourceUpdateTime':'2098-01-01T00:00:00Z'}
    assert sync_orders({'batchId':uuid4().hex,'items':[item]},db=db,user=user)['created']==1
    row=dict(db.execute(text("select * from t_ord_base_production_order where c_order_id='TIME'")).mappings().one())
    assert row['d_customer_due_time']==datetime.fromisoformat(item['plannedFinishTime'])
    assert row['d_erp_plan_start_time']==datetime.fromisoformat(item['plannedStartTime'])
    assert row['d_erp_plan_finish_time']==row['d_customer_due_time']
    assert row['c_erp_bill_type_code']=='SCDD03_SYS'
    listing=list_orders(page=1,page_size=20,include_readiness=False,db=db,user=user)['items'][0]
    assert listing['d_erp_plan_finish_time']==row['d_customer_due_time']
    legacy={k:v for k,v in item.items() if not k.startswith('planned')}
    legacy.update(customerDueTime=item['plannedFinishTime'],sourceUpdateTime='2098-01-02T00:00:00Z')
    assert sync_orders({'batchId':uuid4().hex,'items':[legacy]},db=db,user=user)['updated']==1
    after=db.execute(text("select d_erp_plan_start_time,d_erp_plan_finish_time from t_ord_base_production_order where c_order_id='TIME'")).mappings().one()
    assert after['d_erp_plan_start_time']==row['d_erp_plan_start_time']
    assert after['d_erp_plan_finish_time']==row['d_erp_plan_finish_time']
    script=r'''
const fs=require('fs');const source=fs.readFileSync('js/app.js','utf8');
const begin=source.indexOf('window.BZPrototypeState={'),end=source.indexOf('\n};',begin)+3;
const helper=source.match(/function poolProductName\(row\)\{[^\n]+\}/)[0];
const window={},orders=[],poolMeta={};
new Function('window','orders','poolMeta','items','let poolSequenceOrder=[];const poolKey=o=>o._backendId||o[0];const renderOrders=()=>{};const updatePoolSortUI=()=>{};'+helper+source.slice(begin,end)+';window.BZPrototypeState.hydrateOrders(items);')(window,orders,poolMeta,JSON.parse(process.argv[1]));
if(orders[0][7]!=='2027-01-10 16:05')throw Error('Year/time lost in list');
if(poolMeta.TIME.dueFull!=='2027-01-10')throw Error('New-year due date replaced with current year');
if(poolMeta.TIME.plannedStartTime!=='2026-10-31 00:00:00')throw Error('Source start time missing');
console.log('Business dates and times preserved');
'''
    # PostgreSQL test session may report a different timezone; API serialization
    # in this deployment uses Shanghai, so normalize explicitly for this UI case.
    from zoneinfo import ZoneInfo
    listing={k:(v.astimezone(ZoneInfo('Asia/Shanghai')).isoformat() if isinstance(v,datetime) else v) for k,v in listing.items()}
    run=subprocess.run(['node','-e',script,json.dumps([listing],default=str)],cwd=ROOT,capture_output=True,text=True,check=True)
    assert 'Business dates and times preserved' in run.stdout
