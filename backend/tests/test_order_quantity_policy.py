"""500 is an inclusive original-order-line import and scheduling threshold."""
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.api.integration import sync_orders
from app.api.orders import list_orders
from app.api.evaluations import evaluate
from app.api.scheduling import rolling_task_selection
from app.scheduling import engine
from test_customer_grade_policy import grade_db
from test_order_business_status import adapter_module

USER = {'sub': 'quantity-test'}


def seed(db):
    db.execute(text("insert into t_mst_customer_customer(c_customer_id,c_customer_code,c_customer_name) values('C','C','客户')"))
    db.execute(text("insert into t_mst_product_product(c_product_id,c_product_code,c_product_name,c_unit) values('P','P','型号','件')"))
    db.commit()


def item(oid, quantity, stamp='2098-01-01T00:00:00Z'):
    return {'orderId':oid,'orderNo':'SAME-MO','customerId':'C','productId':'P','orderQuantity':quantity,'quantityUnit':'件',
            'customerDueTime':'2098-01-10T00:00:00Z','sourceUpdateTime':stamp,'materialReadyStatus':'READY',
            'businessStatus':'4','billTypeCode':'SCDD03_SYS'}


def test_mixed_lines_import_boundary_retry_and_existing_exclusion(grade_db):
    db=grade_db;seed(db)
    payload={'batchId':uuid4().hex,'items':[item(str(q),q) for q in [499,499.9,500,501,1000]]}
    result=sync_orders(payload,db=db,user=USER)
    assert (result['created'],result['excluded'])==(3,2)
    assert result['excludedReasons']=={'订单数量小于500':2}
    assert sync_orders(payload,db=db,user=USER)['duplicate'] is True
    assert set(db.execute(text('select c_order_id from t_ord_base_production_order')).scalars())=={'500','501','1000'}
    # A newer source change below the threshold hides the existing line;
    # an old retry cannot re-enable it; a newer eligible update can.
    assert sync_orders({'items':[item('1000',499,'2098-01-02T00:00:00Z')]},db=db,user=USER)['excluded']==1
    assert sync_orders({'items':[item('1000',1000)]},db=db,user=USER)['ignored']==1
    assert {r['c_order_id'] for r in list_orders(page=1,page_size=20,include_readiness=False,db=db,user=USER)['items']}=={'500','501'}
    assert sync_orders({'items':[item('1000',1000,'2098-01-03T00:00:00Z')]},db=db,user=USER)['updated']==1
    # Legacy small lines stay in storage, excluded from list/lock badge counts.
    db.execute(text("update t_ord_base_production_order set n_order_quantity=499.9 where c_order_id='501'"));db.commit()
    listing=list_orders(page=1,page_size=1,include_readiness=False,db=db,user=USER)
    assert listing['total']==listing['overallTotal']==listing['unlockedTotal']==2
    assert listing['lockedTotal']==0
    assert db.execute(text('select count(*) from t_ord_base_production_order')).scalar_one()==3
    assert list_orders(page=2,page_size=1,include_readiness=False,db=db,user=USER)['items'][0]['n_order_quantity']>=500


@pytest.mark.parametrize('quantity',[None,'invalid','NaN','Infinity'])
def test_invalid_import_quantity_is_rejected(grade_db,quantity):
    seed(grade_db)
    with pytest.raises(HTTPException) as exc:
        sync_orders({'items':[item('BAD',quantity)]},db=grade_db,user=USER)
    assert exc.value.status_code==422
    assert grade_db.execute(text('select count(*) from t_ord_base_production_order')).scalar_one()==0


def test_adapter_quantity_gate_precedes_product_mapping(monkeypatch):
    adapter=adapter_module()
    rows=[[i,'SAME-MO',None,'C','P-'+str(i),'型号',q,None,'2098-01-10',None,'C','客户','','','4','SCDD03_SYS','直接入库-半成品普通生产'] for i,q in enumerate([499,499.9,500,501])]
    class Source:
        def query(self,form,fields,filters=None,limit=100):
            if form=='PRD_MO':
                assert 'FQty >= 500' in filters
                return rows  # Deliberately ignore the source-side predicate.
            return []
    monkeypatch.setattr(adapter,'K3Client',Source)
    payload=adapter.build_payload()
    assert [r['orderQuantity'] for r in payload['entities']['orders']]==[500,501]
    assert {r['productId'] for r in payload['entities']['products']}=={'P-2','P-3'}
    assert payload['sourceDiagnostics']['orderQuantityFilter']['excludedAfterQuery']==2


def test_small_order_blocked_before_primary_route_and_promise_solver(grade_db,monkeypatch):
    db=grade_db;seed(db)
    sync_orders({'items':[item('SMALL',500),item('BIG',1000)]},db=db,user=USER)
    db.execute(text("update t_ord_base_production_order set b_locked=true,n_order_quantity=case when c_order_id='SMALL' then 499 else 1000 end"))
    db.execute(text("insert into t_mst_route_process_route(c_route_id,c_route_code,c_route_version,c_product_id,c_route_status) values('RT','RT','1','P','active')"))
    db.execute(text("insert into t_mst_route_process(c_process_id,c_route_id,c_process_code,c_process_name,n_sequence_no,n_standard_duration) values('PR','RT','PRINT','印刷',1,30)"))
    db.execute(text("insert into t_ord_route_order_process(c_order_process_id,c_order_id,c_route_id,c_process_id,n_sequence_no,n_planned_quantity) values('BIG-PR','BIG','RT','PR',1,1000)"))
    db.execute(text("insert into t_mes_actual_execution(c_event_id,c_task_id,c_order_id,c_order_process_id,c_event_type,n_report_quantity,d_event_time,c_idempotency_key) values('E','T','BIG','BIG-PR','report',600,now(),'E')"))
    db.commit()
    # Capture exactly what reaches the shared solver; no business database.
    monkeypatch.setattr(engine,'_run_schedule_unified',lambda db,**kwargs:kwargs)
    result=engine.run_schedule(db,['SMALL','BIG'],'quantity-rule','quick',USER['sub'])
    assert [c['code'] for c in result['conflicts']]==['ORDER_QUANTITY_BELOW_MINIMUM']
    assert len(result['operations'])==1,result['conflicts']
    assert result['operations'][0]['order_id']=='BIG'
    assert result['operations'][0]['quantity']==400  # below 500 remains eligible; above the separate 300 report-completion tolerance
    with pytest.raises(HTTPException) as exc:
        evaluate('SMALL',db=db,user=USER)
    assert exc.value.detail['code']=='ORDER_QUANTITY_BELOW_MINIMUM'


def test_rolling_uses_original_quantity_and_preserves_small_tasks():
    rows=[{'c_task_id':str(q),'c_order_id':str(q),'n_order_quantity':q,'n_plan_quantity':100,'c_task_status':'planned','b_frozen':False} for q in [499,499.9,500,501,1000]]
    selected,orders,missing,blocked=rolling_task_selection(rows)
    assert selected==orders=={'500','501','1000'}
    assert missing==blocked==[]
    assert {r['c_task_id'] for r in rows if r['c_task_id'] not in selected}=={'499','499.9'}
    assert rolling_task_selection(rows,['499'])[3]==['499']


def test_http_import_filters_small_lines_and_preserves_historical_tasks(grade_db):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api import integration, orders
    from app.db.session import get_db
    from app.security import get_current_user
    db=grade_db;seed(db)
    app=FastAPI();app.include_router(integration.router);app.include_router(orders.router)
    app.dependency_overrides[get_db]=lambda:db
    app.dependency_overrides[get_current_user]=lambda:USER
    payload={'batchId':uuid4().hex,'items':[item('SMALL',499.9),item('KEEP',500)]}
    with TestClient(app) as client:
        response=client.post('/integration/erp/orders/sync',json=payload)
        assert response.status_code==200,response.text
        assert response.json()['created']==response.json()['excluded']==1
        assert client.post('/integration/erp/orders/sync',json=payload).json()['duplicate'] is True
        assert [r['c_order_id'] for r in client.get('/aps/orders',params={'include_readiness':False}).json()['items']]==['KEEP']
        db.execute(text("insert into t_aps_version_schedule_version(c_schedule_version_id,c_schedule_version_no,c_schedule_version_type,c_schedule_status,c_rule_version_id,c_data_baseline_id,c_created_by) values('V','V','formal','formal','RULE','B','quantity-test')"))
        db.execute(text("insert into t_aps_task_schedule_task(c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status) values('T','V','KEEP','PR','R',now(),now()+interval '1 hour',500,'planned')"));db.commit()
        before=db.execute(text('select row_to_json(t)::text from t_aps_task_schedule_task t')).scalars().all()
        response=client.post('/integration/erp/orders/sync',json={'items':[item('KEEP',499,'2098-01-02T00:00:00Z')]})
        assert response.status_code==200 and response.json()['excluded']==1
        assert client.get('/aps/orders',params={'include_readiness':False}).json()['total']==0
        assert db.execute(text('select row_to_json(t)::text from t_aps_task_schedule_task t')).scalars().all()==before
