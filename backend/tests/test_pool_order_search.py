from uuid import uuid4

import pytest
from sqlalchemy import text

from app.api.orders import list_orders


@pytest.mark.parametrize('mode', ['order_no_first', 'order_no'])
def test_complete_order_number_selects_only_its_own_lines(db, mode):
    number = uuid4().hex.upper()
    for line, order_no, product, locked in (
        ('1', number, 'P1', False),
        ('2', number, 'P2', False),
        ('3', number + '-10', 'P3', True),
    ):
        db.execute(text('''insert into t_ord_base_production_order
            (c_order_id,c_order_no,c_order_line_no,c_customer_id,c_product_id,
             n_order_quantity,c_quantity_unit,b_locked)
            values(:id,:no,:line,'CUSTOMER',:product,500,'件',:locked)'''),
            {'id': f'{number}-{line}', 'no': order_no, 'line': line, 'product': product, 'locked': locked})

    def search(value, **filters):
        return list_orders(search=value, search_mode=mode, stage_status=None,
                           page=1, page_size=20, order_ids=None, include_readiness=False,
                           db=db, user={'sub': 'user-admin'}, **filters)

    result = search(f' {number.lower()} ')
    assert result['total'] == 2
    assert {row['c_product_id'] for row in result['items']} == {'P1', 'P2'}
    assert {row['c_order_display_no'] for row in result['items']} == {number}
    assert search(number, lock_status='locked')['total'] == 0
    assert search(number[:-3])['total'] == 3
    assert search(number + '-10')['items'][0]['c_order_display_no'] == number + '-10'


def test_pool_order_search_only_matches_production_numbers(db):
    key = 'BG' + uuid4().hex
    for i, (order_no, product, customer, sales) in enumerate((
        (key + '-1', 'PRODUCT', 'CUSTOMER', 'SALES'),
        (key + '_%2', 'PRODUCT', 'CUSTOMER', 'SALES'),
        ('SD-' + str(uuid4()), key, key, key),
    )):
        db.execute(text('''insert into t_ord_base_production_order
            (c_order_id,c_order_no,c_customer_id,c_product_id,c_sales_order_no,n_order_quantity,c_quantity_unit)
            values(:id,:no,:customer,:product,:sales,500,'件')'''),
            {'id':f'{key}-{i}', 'no':order_no, 'customer':customer, 'product':product, 'sales':sales})

    def search(value, mode):
        return list_orders(search=value, search_mode=mode, stage_status=None, page=1, page_size=20,
                           order_ids=None, include_readiness=False, db=db, user={'sub':'user-admin'})

    assert search(key.lower(), 'order_no')['total'] == 2
    assert search(key, 'contains')['total'] == 3
    literal = search(key + '_%', 'order_no')
    assert [row['c_order_no'] for row in literal['items']] == [key + '_%2']
