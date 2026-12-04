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


@pytest.mark.parametrize(('customer', 'sale'), [('C1', 'SO'), ('', ' ')])
def test_order_only_snapshot_keeps_full_membership_and_terminal_updates(monkeypatch, customer, sale):
    from datetime import datetime
    now = datetime.now(adapter.ZoneInfo('Asia/Shanghai')).date().isoformat()
    rows = [[101,'MO',now,'C','P','Product',500,now,now,'org',customer,customer,sale,'','3',
             'SCDD03_SYS','type',1]]
    def read(client, start, end, *, page_size, complete):
        assert complete
        return rows
    monkeypatch.setattr(adapter, 'production_order_rows', read)
    existing = [dict(previous('old-a','1'), hasProductMaster=True,orderQuantity=500),previous('old-b','2')]
    monkeypatch.setattr(adapter, 'tracked_source_lines', lambda token: existing)
    source = Source([[101,1,'P','3','SO'],[101,2,'P','5','SO']])
    monkeypatch.setattr(adapter, 'K3Client', lambda **kwargs: source)
    snapshot = adapter.build_payload(orders_only=True)
    assert snapshot['ordersComplete']
    assert set(snapshot['entities']) == {'orders','customers'}
    orders = snapshot['entities']['orders']
    assert [r['orderId'] for r in orders]==['old-a','old-b']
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
