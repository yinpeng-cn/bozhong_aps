from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.api.orders import batch_unlock_orders


def test_batch_unlock_checks_whole_selection_and_audits_each_changed_line_once(db):
    user = {'sub': 'user-admin'}
    bill = uuid4().hex
    pending, previewed, scheduled = [bill + suffix for suffix in ('-1', '-2', '-3')]
    for line, status in [(pending, 'locked'), (previewed, 'scheduling'), (scheduled, 'scheduled')]:
        db.execute(text("""insert into t_ord_base_production_order
            (c_order_id,c_order_no,c_customer_id,c_product_id,n_order_quantity,c_quantity_unit,
             c_order_status,b_locked,c_material_ready_status)
            values(:id,:bill,:bill,:bill,500,'件',:status,true,'SHORTAGE')"""),
            {'id': line, 'bill': bill, 'status': status})

    def unlock(*ids):
        return batch_unlock_orders({'orderIds': list(ids)}, db, user)['unlockedOrderIds']

    with pytest.raises(HTTPException) as blocked:
        unlock(pending, scheduled)
    assert blocked.value.status_code == 409
    assert db.scalar(text('select bool_and(b_locked) from t_ord_base_production_order where c_order_no=:bill'),
                     {'bill': bill})

    assert set(unlock(previewed, pending, pending)) == {pending, previewed}
    assert unlock(pending, previewed) == []
    rows = db.execute(text("""select c_order_id,b_locked,c_order_status,c_material_ready_status
        from t_ord_base_production_order where c_order_no=:bill order by c_order_id"""),
        {'bill': bill}).all()
    assert rows == [(pending, False, 'pending_schedule', 'SHORTAGE'),
                    (previewed, False, 'pending_schedule', 'SHORTAGE'),
                    (scheduled, True, 'scheduled', 'SHORTAGE')]
    assert db.scalars(text("""select c_business_id from t_aud_log_operation_log
        where c_action_code='ORDER_UNLOCK' and c_business_id=any(:ids) order by c_business_id"""),
        {'ids': [pending, previewed, scheduled]}).all() == [pending, previewed]
