from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.api.adjustments import batch_task_status, resume_task
from app.api.scheduling import rolling_comparison


def test_batch_status_promotes_once_and_keeps_other_tasks(db):
    user = {'sub': 'user-admin'}
    base = uuid4().hex
    version = base + '-formal'
    planned, ready, protected = [base + suffix for suffix in ('-1', '-2', '-3')]
    db.execute(text("update t_aps_version_schedule_version set c_schedule_status='archived' where c_schedule_status='formal'"))
    db.execute(text("""insert into t_aps_version_schedule_version
        (c_schedule_version_id,c_schedule_version_no,c_schedule_version_type,c_schedule_status,
         c_data_baseline_id,c_rule_version_id,c_created_by,d_adopted_time)
        values(:version,:version,'candidate','formal',:base,:base,'user-admin',now())"""),
        {'version': version, 'base': base})
    db.execute(text("""insert into t_ord_base_production_order
        (c_order_id,c_order_no,c_customer_id,c_product_id,n_order_quantity,c_quantity_unit,c_order_status)
        values(:base,:base,:base,:base,500,'件','scheduled')"""), {'base': base})
    db.execute(text("""insert into t_aps_task_schedule_task
        (c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_task_status,n_plan_quantity,b_frozen,j_schedule_details,
         c_resource_id,d_plan_start_time,d_plan_end_time)
        values(:id,:version,:base,:id,:status,500,:frozen,jsonb_build_object('workshopCode',cast(:shop as text)),
         'qa-machine','2026-12-03T08:00:00+08:00','2026-12-03T09:00:00+08:00')"""), [
        {'id': task, 'version': version, 'base': base, 'status': status, 'frozen': frozen,
         'shop': 'qa-a' if task == planned else 'qa-b'}
        for task, status, frozen in ((planned, 'planned', False), (ready, 'ready', False),
                                    (protected, 'running', True))
    ])

    db.execute(text('insert into t_sys_base_role(c_role_id,c_role_code,c_role_name) values(:id,:id,:id)'), {'id': base})
    db.execute(text('insert into t_sys_acl_user_role(c_user_id,c_role_id) values(:id,:id)'), {'id': base})
    db.execute(text("""insert into t_sys_acl_role_permission
        (c_role_id,c_permission_code,c_permission_action,c_scope_type,j_scope_config) values
        (:id,'SCHEDULE_VERSION_VIEW','read','all','{}'),
        (:id,'TASK_ADJUST','write','workshop','{"values":["qa-a"]}')"""), {'id': base})
    items = rolling_comparison(version, db, {'sub': base})['items']
    assert {item['c_task_id']: item['can_change_plan_status'] for item in items} == {
        planned: True, ready: False, protected: False}
    with pytest.raises(HTTPException) as outside_scope:
        batch_task_status({'action': 'pause', 'scheduleVersionId': version, 'taskIds': [planned, ready]},
                          db, {'sub': base})
    assert outside_scope.value.detail['code'] == 'TASK_SELECTION_CHANGED'

    def batch(action, source, *ids):
        return batch_task_status({'action': action, 'scheduleVersionId': source, 'taskIds': list(ids),
                                  'remark': '等料'}, db, user)

    with pytest.raises(HTTPException) as rejected:
        batch('pause', version, planned, protected)
    assert rejected.value.detail['code'] == 'TASK_STATE_CHANGED'
    count = text('select count(*) from t_aps_version_schedule_version where c_data_baseline_id=:base')
    assert db.scalar(count, {'base': base}) == 1
    paused = batch('pause', version, planned, ready, planned)
    assert db.scalar(count, {'base': base}) == 2
    paused_version = paused['scheduleVersionId']
    new_ids = [item['taskId'] for item in paused['items']]
    assert len(new_ids) == 2
    rows = db.execute(text("""select c_order_process_id,c_task_status,c_freeze_reason,b_frozen
        from t_aps_task_schedule_task where c_schedule_version_id=:version order by c_order_process_id"""),
        {'version': paused_version}).all()
    assert rows == [(planned, 'paused', '等料', False), (ready, 'paused', '等料', False),
                    (protected, 'running', None, True)]

    with pytest.raises(HTTPException) as stale:
        batch('resume', version, *new_ids)
    assert stale.value.detail['code'] == 'SOURCE_VERSION_NOT_EDITABLE'
    resumed = batch('resume', paused_version, *new_ids)
    assert resumed['status'] == 'pending_schedule'
    resumed_ids = [item['taskId'] for item in resumed['items']]
    assert db.execute(text('''select c_task_status,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity
        from t_aps_task_schedule_task where c_task_id=any(:ids)'''), {'ids': resumed_ids}).all() == [
            ('pending_schedule', None, None, None, 500), ('pending_schedule', None, None, None, 500)]
    assert db.scalar(count, {'base': base}) == 3
    assert db.scalar(text("""select count(*) from t_aud_log_operation_log
        where c_action_code in ('TASK_PAUSE','TASK_RESUME') and c_business_id=any(:ids)"""),
        {'ids': [planned, ready, *new_ids]}) == 4

    latest_id = resumed['items'][0]['taskId']
    batch('pause', resumed['scheduleVersionId'], latest_id)
    assert resume_task(planned, db, user)['status'] == 'pending_schedule'
