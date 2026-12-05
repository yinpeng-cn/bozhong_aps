"""A Kingdee header may have several rows with the same product and order number."""
import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest
from app.api.integration_sync import _erp_order_business_status

spec = importlib.util.spec_from_file_location('k3_adapter',
    Path(__file__).resolve().parents[1] / 'integrations/node-red/k3cloud_source_adapter.py')
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)


class Source:
    def __init__(self, rows):
        self.rows = rows
        self.requests = []

    def query(self, form, fields, condition, *, start_row, **kwargs):
        self.requests.append(condition)
        return self.rows if not start_row else []


def previous(order, entry=None, sale='SO'):
    return dict(orderId=order, orderNo='MO', sourceHeaderId='101', sourceEntryId=entry,
                salesOrderNo=sale, productId='P', tracked=True)


def test_cross_window_status_preserves_stable_sibling_ids():
    client = Source([[101,2,'P','5','SO'], [101,1,'P','3','SO']])
    active = [{'sourceHeaderId':'101','sourceEntryId':'1','productId':'P'}]
    orders, updates = adapter.resolve_order_lines(client,active,[previous('old-a','1'),previous('old-b','2')],'now')
    assert [row['orderId'] for row in orders] == ['old-a']
    assert [(r['orderId'],r['businessStatus'],r['statusOnly']) for r in updates] == [('old-b','5',True)]
    assert set(client.requests) == {'FID IN (101)'}


def test_complete_snapshot_uses_seen_entries_and_rechecks_only_missing_tracked_headers():
    client = Source([[101, 2, 'P', '6', 'SO']])
    known = dict(previous('keep-id', '1'), sourceHeaderId='102')
    active = [
        {'sourceHeaderId': '102', 'sourceEntryId': '1', 'productId': 'P', 'businessStatus': '4'},
        {'sourceHeaderId': '103', 'sourceEntryId': '5', 'productId': 'Q', 'businessStatus': '3'},
    ]
    orders, updates = adapter.resolve_order_lines(
        client, active, [known, previous('closed-id', '2')], 'now')
    assert [(r['orderId'], r['businessStatus']) for r in orders] == [('keep-id', '4'), ('K3-103-5', '3')]
    assert [(r['orderId'], r['businessStatus']) for r in updates] == [('closed-id', '6')]
    assert set(client.requests) == {'FID IN (101)'}


def test_new_line_on_legacy_header_reuses_existing_identity():
    client = Source([[101, 1, 'P', '4', 'SO']])
    active = [{'sourceHeaderId': '101', 'sourceEntryId': '1', 'productId': 'P', 'businessStatus': '4'}]
    orders, updates = adapter.resolve_order_lines(client, active, [previous('legacy')], 'now')
    assert [r['orderId'] for r in orders] == ['legacy']
    assert updates == []
    assert set(client.requests) == {'FID IN (101)'}


def test_ambiguous_old_rows_are_left_for_review():
    client = Source([[101,1,'P','5','SO'], [101,2,'P','3','SO']])
    orders, updates = adapter.resolve_order_lines(client,[],[previous('old-a'),previous('old-b')],'now')
    assert orders == []
    assert {r['orderId'] for r in updates} == {'old-a','old-b'}
    assert all(r['identityReview']==['1','2'] and 'businessStatus' not in r for r in updates)


@pytest.mark.parametrize(('field','status'), [('5','已完工'),('6','结案'),('7','结算'),('4','开工'),(None,None)])
def test_business_status_is_independent_of_remark_audit_and_mes(field,status):
    assert _erp_order_business_status({'FStatus':field,'remark':'完工后包装','FDocumentStatus':'C','completed':True})==status


def test_manual_refresh_only_reads_catalogs_needed_for_orders():
    existing = [
        {'orderId': oid, 'productId': 'P'+oid, 'hasProductMaster': oid != 'missing', 'orderQuantity': 500}
        for oid in ('same','quantity','product','missing')
    ]
    orders = [{'orderId': oid, 'productId': 'changed' if oid=='product' else 'P'+oid,
               'orderQuantity': 800 if oid=='quantity' else 500.0}
              for oid in ('same','quantity','product','missing','new')]
    assert adapter._products_for_order_refresh(orders,existing) == {'Pquantity','changed','Pmissing','Pnew'}


def test_imposition_uses_the_assigned_bom_and_pages_the_source():
    class SourceBoms:
        def query(self, form, fields, condition, *, limit, start_row, order_by):
            assert form == 'ENG_BOM'
            if 'F_PMGG_CHECKBOX' in fields:
                assert 'FID IN (10,20)' in condition
                rows = [[10,1,'P',True], [10,2,'K',False], [20,1,'P',True]]
            else:
                assert "FID IN (20)" in condition and "LIKE '10%'" in condition
                rows = [[20,101,'101001',3], [20,102,'101002',3.0]]
            return rows[start_row:start_row+1]

    single = {'type':'1','count':'4','bomId':'10'}
    mixed = {'type':'2','count':'4','bomId':'20'}
    adapter._attach_imposition(SourceBoms(), [
        {'orderQuantity':3001,'imposition':single}, {'orderQuantity':3001,'imposition':mixed},
    ])
    assert single['processFlags'] == {'P':True,'K':False} and single['denominators'] == []
    assert mixed['processFlags'] == {'P':True} and mixed['denominators'] == ['3']


@pytest.mark.parametrize(('customer', 'sale'), [('C1', 'SO'), ('', ' ')])
def test_order_only_snapshot_keeps_full_membership_and_terminal_updates(monkeypatch, customer, sale):
    from datetime import datetime
    now = datetime.now(adapter.ZoneInfo('Asia/Shanghai')).date().isoformat()
    rows = [[101,'MO',now,'C','P','Product',500,now,now,'org',customer,customer,sale,'','3',
             'SCDD03_SYS','type',1,'1',1,1612262]]
    def read(client, start, end, *, page_size, complete):
        assert complete
        return rows
    monkeypatch.setattr(adapter, 'production_order_rows', read)
    existing = [dict(previous('old-a','1'), hasProductMaster=True,orderQuantity=500),previous('old-b','2')]
    monkeypatch.setattr(adapter, 'tracked_source_lines', lambda token: existing)
    source = Source([[101,1,'P','3','SO'],[101,2,'P','5','SO']])
    monkeypatch.setattr(adapter, 'K3Client', lambda **kwargs: source)
    def read_purchases(client, orders):
        assert [o['orderId'] for o in orders] == ['old-a']
        orders[0]['purchaseMaterials'] = []
    monkeypatch.setattr(adapter, '_attach_purchase_materials', read_purchases)
    snapshot = adapter.build_payload(orders_only=True)
    assert snapshot['ordersComplete']
    assert set(snapshot['entities']) == {'orders','customers'}
    orders = snapshot['entities']['orders']
    assert [r['orderId'] for r in orders]==['old-a','old-b']
    assert orders[0]['purchaseMaterials'] == [] and 'purchaseMaterials' not in orders[1]
    assert orders[0]['imposition'] == {'type':'1','count':'1','bomId':'1612262'}
    assert orders[0]['customerId'] == customer
    assert orders[0]['productId'] == 'P' and not orders[0].get('membershipOnly')
    assert [row['customerId'] for row in snapshot['entities']['customers']] == ([customer] if customer else [])
    assert orders[1]['statusOnly'] and orders[1]['businessStatus']=='5'


def test_source_lines_use_the_current_node_red_token(monkeypatch):
    monkeypatch.delenv('APS_BASE_URL', raising=False)
    monkeypatch.setenv('APS_TOKEN', 'old-token')
    response = Mock()
    response.json.return_value = {'items': []}
    get = Mock(return_value=response)
    monkeypatch.setattr(adapter.requests, 'get', get)
    assert adapter.tracked_source_lines('current-token') == []
    get.assert_called_once_with('http://127.0.0.1:8010/api/v1/integration/erp/orders/source-lines',
                                headers={'Authorization':'Bearer current-token'}, timeout=(3, 30))


def test_sales_customer_lookup_batches_missing_header_customers_and_pages():
    refs = ['custom'+str(i) for i in range(120)]
    class SalesSource:
        calls = []
        def query(self, form, fields, condition, limit, start_row):
            self.calls.append((condition,start_row))
            matches = [r for r in refs if "'"+r+"'" in condition]
            return [[i,r,'C'+r,'customer'] for i,r in enumerate(matches[start_row:start_row+60])]
    source = SalesSource()
    rows = [[None]*10+[None,None,ref] for ref in refs]+[[None]*10+['already','customer','skip']]
    assert set(adapter._sales_demand_customers(source, rows)) == set(refs)
    assert len(source.calls)==3 and all('skip' not in cond for cond,_ in source.calls)


def test_erp_order_without_customer_can_be_locked_and_later_linked(db):
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    from sqlalchemy import text

    from app.api.integration import sync_orders
    from app.api.orders import lock_order

    key = uuid4().hex
    now = datetime.now(timezone.utc)
    order = {'orderId': key, 'productId': 'PRODUCT', 'orderQuantity': 3000, 'quantityUnit': '件',
             'businessStatus': '4', 'customerDueTime': now.isoformat(), 'materialReadyStatus': 'UNKNOWN',
             'sourceUpdateTime': now.isoformat()}
    user = {'sub': 'test-planner'}
    assert sync_orders({'items': [order]}, db, user)['created'] == 1
    lookup = text('''select c_customer_id,c_customer_grade_snapshot,b_locked from t_ord_base_production_order
                     where c_order_id=:id''')
    assert tuple(db.execute(lookup, {'id': key}).one()) == ('', 'C', False)
    assert lock_order(key, locked=True, db=db, user=user)['locked']
    order.update(customerId='ERP-CUSTOMER-'+key, sourceUpdateTime=(now + timedelta(seconds=1)).isoformat())
    assert sync_orders({'items': [order]}, db, user)['updated'] == 1
    assert tuple(db.execute(lookup, {'id': key}).one()) == (order['customerId'], 'C', True)


def test_purchase_links_allocate_once_even_when_one_sibling_is_outside_the_pool():
    class PurchaseSource:
        def query(self, form, fields, filters, *, limit, start_row, order_by):
            # Simulate K3 returning at most one row per page.
            if form == 'PRD_PPBOM':
                rows = [[i, i+10, 100, i, 'MO', 'M', '纸', 'Pcs', 100, 100] for i in (1, 2)]
            else:
                assert 'FDEMANDBILLNO' in filters and 'FStockQty' in fields
                rows = [[90, 10, i, 'REQ', 'MO', 'M', 'Pcs', 200, 60, '2026-12-11T13:30:00',
                         200, 'T_PRD_PPBOMENTRY', str(i), str(i+10), 100] for i in (1, 2)]
                rows.append([90, 11, None, 'REQ', 'MO', 'M', 'Pcs', 300, 300, None,
                             300, None, None, None, None])  # Ambiguous without a source link.
            return rows[start_row:start_row+1]

    active = [{'sourceHeaderId':'100', 'sourceEntryId':'1', 'orderNo':'MO'}]
    adapter._attach_purchase_materials(PurchaseSource(), active)
    item, = active[0]['purchaseMaterials']
    purchase, = item['purchases']
    assert item['requiredQuantity'] == 100
    assert (purchase['requestedQuantity'], purchase['receivedQuantity']) == (200, 60)
    assert (purchase['expectedQuantity'], purchase['availableQuantity']) == (100, 30)
    assert purchase['arrivalTime'] == '2026-12-11T13:30:00+08:00'
