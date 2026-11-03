"""APS owns customer grades; missing grades have the same C baseline."""
from sqlalchemy import text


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
