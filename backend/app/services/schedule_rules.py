from fastapi import HTTPException
from sqlalchemy import text


def scheduling_rule(db, rule_id=None, *, historical=False):
    row = db.execute(text("""select c_rule_version_id, j_rule_snapshot
        from t_cfg_rule_schedule_rule_version
        where (cast(:id as text) is null or c_rule_version_id=:id)
          and (c_rule_status='published' or :historical)
        order by d_published_time desc nulls last,c_rule_version_id limit 1"""),
        {'id':rule_id, 'historical':historical and rule_id is not None}).mappings().first()
    if not row:
        raise HTTPException(409, detail={'code':'RULE_NOT_ACTIVE','message':'排产规则已变化或尚未发布，请刷新规则版本。'})
    return row


def grade_order(snapshot):
    grades = snapshot.get('gradeOrder')
    if not isinstance(grades, list) or sorted(str(g) for g in grades) != ['A','B','C','S']:
        raise HTTPException(422, detail={'code':'RULE_GRADE_ORDER_INVALID','message':'客户优先顺序必须各包含一次 S、A、B、C。'})
    return grades
