from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import text

from app.api.master import device_capabilities
from app.api.pagination import PublicPage
from app.api.scheduling import schedule_results, tasks


def test_device_search_paginates_visible_equipment_and_keeps_ledger_sequence(db):
    tag = uuid4().hex[:12]
    user = {'sub': 'user-admin'}
    for i, (name, enabled) in enumerate([('LINE_%', True), ('line_%', True),
                                         ('lineXX', True), ('line_%', False)]):
        db.execute(text("""insert into t_res_base_resource
            (c_resource_id,c_resource_code,c_resource_name,c_workshop_code,b_enabled)
            values(:id,:id,:name,'印刷车间',:enabled)"""),
                   {'id': tag+str(i), 'name': tag+name, 'enabled': enabled})

    def page(n, query):
        return device_capabilities(PublicPage(n, 1, query), db, user)

    query = ' '+tag+'line_% '
    first, second, beyond = [page(n, query) for n in (1, 2, 3)]
    assert first['total'] == second['totalPages'] == beyond['total'] == 2
    assert [p['items'][0]['deviceCode'] for p in (first, second)] == [tag+'0', tag+'1']
    assert not beyond['items']
    assert second['items'][0]['sequence'] == page(1, tag+'1')['items'][0]['sequence']
    empty = page(1, tag+'unknown')
    assert empty['totalPages'] == 0 and not empty['items']


def test_task_search_page_keeps_original_predecessor_and_matching_version(db):
    key = uuid4().hex
    user = {'sub': 'user-admin'}
    db.execute(text("""insert into t_aps_version_schedule_version
        (c_schedule_version_id,c_schedule_version_no,c_schedule_version_type,c_schedule_status,
         c_rule_version_id,c_data_baseline_id,c_created_by)
        values(:id,:id,'rolling','archived',:id,:id,'user-admin')"""), {'id':key})
    db.execute(text("""insert into t_res_base_resource(c_resource_id,c_resource_code,c_resource_name)
                        values(:id,:id,:id)"""), {'id':key})
    start = datetime.now(timezone.utc)
    for i in range(3):
        line = key+str(i)
        db.execute(text("""insert into t_ord_base_production_order
            (c_order_id,c_order_no,c_product_id,c_customer_id,n_order_quantity,c_quantity_unit)
            values(:id,:ref,:id,:id,500,'件')"""), {'id':line,'ref':key+('MATCH_%' if i else 'OTHER')})
        db.execute(text("""insert into t_aps_task_schedule_task(c_task_id,c_order_id,c_order_process_id,
            c_schedule_version_id,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity)
            values(:id,:id,:id,:v,:v,:start,:end,500)"""),
                   {'id':line,'v':key,'start':start+timedelta(hours=i),'end':start+timedelta(hours=i+1)})
    original = tasks(key, db, user)['items']
    for n in (1, 2, 3):
        result = schedule_results(PublicPage(n, 1, key+'match_%'), db, user)
        assert result['total'] == result['taskCount'] == result['totalPages'] == 2
        assert result['versionCount'] == 1
        if n <= 2:
            assert result['tasks'] == [original[n]]
            assert result['tasks'][0]['c_setup_predecessor_task_id'] == original[n-1]['c_task_id']
            assert [v['c_schedule_version_id'] for v in result['versions']] == [key]
        else:
            assert not result['tasks'] and not result['versions']
