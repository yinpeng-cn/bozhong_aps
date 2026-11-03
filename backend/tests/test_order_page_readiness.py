"""Paging must not recalculate invisible orders; readiness filters stay global."""
import pytest
from app.api import orders


class Result:
    def __init__(self, rows): self.rows=rows
    def mappings(self): return self
    def all(self): return self.rows
    def one(self): return self.rows[0]


class Database:
    def __init__(self, count=55, status='UNKNOWN'):
        self.rows=[{
            'c_order_id':f'O-{i:03}', 'c_order_no':f'MO-{i:03}',
            'c_product_id':f'P-{i}', 'c_product_name':f'MODEL-{i}',
            'c_material_ready_status':status, 'n_order_quantity':1000,
            'n_plan_sequence':i, 'c_customer_id':'C1', 'c_customer_name':'客户',
        } for i in range(1,count+1)]
        self.updates=[]
        self.commits=0

    def execute(self, statement, params=None):
        sql=str(statement)
        if sql.startswith('update '):
            self.updates.append(params)
            return Result([])
        if 'count(*) as total' in sql:
            return Result([{'total':len(self.rows),'unlocked':len(self.rows),'locked':0}])
        return Result(self.rows)

    def commit(self): self.commits+=1


@pytest.fixture
def calculated(monkeypatch):
    calls=[]
    monkeypatch.setattr(orders,'_active_route_code',lambda product,db:'ROUTE')

    def readiness(product,quantity,db,route_code):
        calls.append(product)
        return {'status':'READY' if int(product.split('-')[-1])%2 == 0 else 'SHORTAGE',
                'items':[{'inventoryFound':True}]}

    monkeypatch.setattr(orders,'_material_readiness_for_product',readiness)
    return calls


def test_second_page_only_calculates_visible_twenty_orders(calculated):
    db=Database()
    result=orders.list_orders(page=2,page_size=20,include_readiness=True,db=db,user={})
    assert calculated == [f'P-{i}' for i in range(21,41)]
    assert result['total'] == 55
    assert result['items'][0]['c_order_id'] == 'O-021'
    assert result['items'][-1]['c_order_id'] == 'O-040'
    assert {u['id'] for u in db.updates} == {f'O-{i:03}' for i in range(21,41)}
    assert db.commits == 1


def test_final_page_and_out_of_range_do_not_calculate_other_pages(calculated):
    db=Database()
    result=orders.list_orders(page=3,page_size=20,include_readiness=True,db=db,user={})
    assert calculated == [f'P-{i}' for i in range(41,56)]
    assert len(result['items']) == 15
    calculated.clear()
    result=orders.list_orders(page=4,page_size=20,include_readiness=True,db=db,user={})
    assert calculated == []
    assert result['items'] == []
    assert result['total'] == 55


def test_material_filter_recalculates_all_candidates_before_count_and_paging(calculated):
    result=orders.list_orders(page=2,page_size=10,material_status='READY',include_readiness=True,db=Database(),user={})
    assert len(calculated) == 55
    assert result['total'] == 27
    assert [r['c_order_id'] for r in result['items']] == [f'O-{i:03}' for i in range(22,41,2)]


@pytest.mark.parametrize('include_readiness,status',[(False,'UNKNOWN'),(True,'READY')])
def test_snapshot_mode_and_manual_ready_do_not_recalculate(calculated,include_readiness,status):
    db=Database(status=status)
    result=orders.list_orders(page=1,page_size=20,include_readiness=include_readiness,db=db,user={})
    assert calculated == []
    assert db.updates == []
    assert db.commits == 0
    assert {r['c_material_ready_status'] for r in result['items']} == {status}
