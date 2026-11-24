"""APS owns customer grades; missing grades have the same C baseline."""
import json

from fastapi import HTTPException
from sqlalchemy import text

from app.services.ids import new_id


CUSTOMER_GRADE_WEIGHTS = {'S': 500, 'A': 300, 'B': 200, 'C': 100}


def normalize_customer_grade(value) -> str:
    grade = str(value or '').strip().upper()
    return grade if grade in CUSTOMER_GRADE_WEIGHTS else 'C'


def current_customer_grade(db, customer_id, fallback=None) -> str:
    if not customer_id:
        return normalize_customer_grade(fallback)
    row = db.execute(text('''select c_customer_grade from t_mst_customer_customer
        where c_customer_id=:id or c_customer_code=:id
        order by case when c_customer_id=:id then 0 else 1 end limit 1'''),
        {'id': str(customer_id)}).mappings().first()
    # An existing, ungraded customer is C, even if an old order says otherwise.
    return normalize_customer_grade(row['c_customer_grade'] if row else fallback)


def save_customer_grade(db, user_id, customer_id, grade, *, name=None, expected=None):
    """Both APS editors update the same customer, inside their caller's transaction."""
    grade = str(grade or '').strip().upper()
    if grade not in CUSTOMER_GRADE_WEIGHTS:
        raise HTTPException(422, detail={'code':'INVALID_CUSTOMER_GRADE','message':'客户等级必须为 S/A/B/C'})
    lookup = text("""select c_customer_id,c_customer_code,c_customer_name,c_customer_grade,d_grade_effective_time
        from t_mst_customer_customer where c_customer_id=:id or c_customer_code=:id
        order by (c_customer_id=:id) desc limit 1 for update""")
    before = db.execute(lookup, {'id':customer_id}).mappings().first()
    created = False
    if not before:
        result = db.execute(text("""insert into t_mst_customer_customer
            (c_customer_id,c_customer_code,c_customer_name,c_customer_grade,d_grade_effective_time)
            values (:id,:id,:name,'C',now()) on conflict do nothing"""), {'id':customer_id,'name':name or customer_id})
        created = result.rowcount == 1
        before = db.execute(lookup, {'id':customer_id}).mappings().one()
    current = normalize_customer_grade(before['c_customer_grade'])
    if not created and expected is not None and current not in (expected, grade):
        raise HTTPException(409, detail={'code':'CUSTOMER_GRADE_CHANGED','message':'客户等级已被修改，请刷新后重新编辑'})
    if not created and before['c_customer_grade'] == grade and before['d_grade_effective_time'] is not None:
        return
    cid = before['c_customer_id']
    db.execute(text("""update t_mst_customer_customer set c_customer_grade=:grade,
        d_grade_effective_time=now(),d_update_time=now() where c_customer_id=:id"""), {'id':cid,'grade':grade})
    db.execute(text("""insert into t_aud_log_operation_log
        (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status)
        values (:log,:user,'CUSTOMER_GRADE_UPDATE','customer',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"""),
        {'log':new_id('audit'),'user':user_id,'id':cid,'before':None if created else json.dumps(dict(before), default=str),
         'after':json.dumps({'grade':grade})})
