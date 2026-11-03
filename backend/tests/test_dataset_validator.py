import csv
from pathlib import Path

from tools.validate_production_dataset import validate_dataset
from tools.replay_production_dataset import replay
from tools.import_production_dataset import import_dataset


def test_template_package_is_valid_and_hashable():
    root=Path(__file__).parents[1] / 'data_templates'
    report=validate_dataset(root)
    assert report['valid'] is True
    assert len(report['files']) >= 19


def test_template_package_replay_is_deterministic_preflight():
    root=Path(__file__).parents[1] / 'data_templates'
    report=replay(root)
    assert report['valid'] is True
    assert report['orderCount'] == 0
    assert report['summary'] == {'ready': 0, 'conditional': 0, 'blocked': 0}
    assert report['execution']['consistent'] is True
    assert report['execution']['scheduleTasks']['count'] == 0


def test_dataset_validator_detects_timezone_and_reference_errors(tmp_path):
    source=Path(__file__).parents[1] / 'data_templates'
    for path in source.glob('*.csv'):
        (tmp_path/path.name).write_bytes(path.read_bytes())
    with (tmp_path/'customers.csv').open('a', encoding='utf-8', newline='') as fh:
        fh.write('C1,C1,客户,S,active,2026-10-19T10:00:00\n')
    with (tmp_path/'orders.csv').open('a', encoding='utf-8', newline='') as fh:
        fh.write('O1,O1,1,UNKNOWN-CUSTOMER,S,P1,1,件,2026-10-20T10:00:00,0,pending,READY,,2026-10-19T10:00:00\n')
    report=validate_dataset(tmp_path)
    codes={item['code'] for item in report['errors']}
    assert 'TIMEZONE_REQUIRED' in codes
    assert 'REFERENCE_NOT_FOUND' in codes


def test_empty_production_dataset_import_is_transactional_and_reports_hashes():
    root=Path(__file__).parents[1] / 'data_templates'
    report=import_dataset(root)
    assert report['valid'] is True
    assert report['imported']['customers'] == 0
    assert report['imported']['products'] == 0
    assert report['imported']['toolChangeoverMatrix'] == 0
    assert report['imported']['toolingInstances'] == 0
    assert report['imported']['bom'] == 0
    assert report['files']


def test_dataset_validator_detects_semantic_schedule_risks(tmp_path):
    source=Path(__file__).parents[1] / 'data_templates'
    for path in source.glob('*.csv'):
        (tmp_path/path.name).write_bytes(path.read_bytes())
    with (tmp_path/'resources.csv').open('a', encoding='utf-8') as fh:
        fh.write('R-SEM,R-SEM,设备,,available,Not/AZone,true,2026-10-20T10:00:00+08:00\n')
    with (tmp_path/'processes.csv').open('a', encoding='utf-8') as fh:
        fh.write('P-SEM,RTE-SEM,P-SEM,工序,1,0,minute,,,,,,,,,,2026-10-20T10:00:00+08:00\n')
    with (tmp_path/'tooling.csv').open('a', encoding='utf-8') as fh:
        fh.write('T-SEM,T-SEM,工装,模具,S,前道车间,1,2,available,0,0,0,0,2026-10-20T10:00:00+08:00\n')
    report=validate_dataset(tmp_path)
    codes={item['code'] for item in report['errors']}
    assert {'RESOURCE_WORKSHOP_REQUIRED','INVALID_TIMEZONE','STANDARD_DURATION_INVALID','TOOL_QUANTITY_INVALID'} <= codes


def test_non_empty_bom_tool_instance_and_calendar_import(tmp_path):
    from app.db.session import SessionLocal
    from sqlalchemy import text
    import shutil
    for path in (Path(__file__).parents[1] / 'data_templates').glob('*.csv'):
        shutil.copy(path, tmp_path / path.name)
    from uuid import uuid4
    suffix='NONEMPTY-'+uuid4().hex[:8]
    with (tmp_path/'products.csv').open('a', encoding='utf-8') as fh:
        fh.write(f'P-{suffix},P-{suffix},产品,1,MAT-1,100,20,1,件,2026-10-20T10:00:00+08:00\n')
    with (tmp_path/'bom.csv').open('a', encoding='utf-8') as fh:
        fh.write(f'P-{suffix},1,P1,M-1,材料,2,件,,2026-10-20T10:00:00+08:00\n')
    with (tmp_path/'tooling.csv').open('a', encoding='utf-8') as fh:
        fh.write(f'T-{suffix},T-{suffix},工装,模具,S,前道车间,1,1,available,10,0,0,0,2026-10-20T10:00:00+08:00\n')
    with (tmp_path/'tooling_instances.csv').open('a', encoding='utf-8') as fh:
        fh.write(f'TI-{suffix},T-{suffix},TI-{suffix},available,前道车间,,P-{suffix},P1,S,2099-10-20T10:00:00+08:00,2099-10-20T10:00:00+08:00\n')
    with (tmp_path/'calendar.csv').open('a', encoding='utf-8') as fh:
        fh.write(f'CAL-{suffix},前道车间,Asia/Shanghai,V1,2099-10-21,true,D,08:00,12:00,false,30,,regular,ERP,现场导入,2099-10-20T10:00:00+08:00\n')
        fh.write(f'CAL-{suffix}-N,前道车间,Asia/Shanghai,V1,2099-10-21,true,N,13:00,18:00,false,30,,regular,ERP,现场导入,2099-10-20T11:00:00+08:00\n')
    with (tmp_path/'mes_events.csv').open('a', encoding='utf-8') as fh:
        fh.write(f'E-{suffix},MES-T-{suffix},APS-T-{suffix},report,2099-10-20T12:00:00+08:00,3,3,0,normal\n')
    report=validate_dataset(tmp_path)
    assert report['valid'] is True, report['errors']
    imported=import_dataset(tmp_path)
    assert imported['imported']['bom']==1 and imported['imported']['toolingInstances']==1
    with SessionLocal() as db:
        bom=db.execute(text("select j_bom_data from t_mst_product_product where c_product_id=:id"),{'id':f'P-{suffix}'}).scalar()
        instance=db.execute(text("select c_instance_code from t_mst_tooling_instance where c_tool_instance_id=:id"),{'id':f'TI-{suffix}'}).scalar()
        periods=db.execute(text("select j_work_periods from t_res_calendar_work_calendar where c_workshop_code='前道车间' and d_calendar_date='2099-10-21'")).scalar()
        event=db.execute(text("select n_report_quantity from t_mes_actual_execution where c_event_id=:id"),{'id':f'E-{suffix}'}).scalar()
    assert bom['items'][0]['materialId']=='M-1' and instance==f'TI-{suffix}' and len(periods)==2 and float(event)==3
    tooling_path=tmp_path/'tooling.csv'
    tooling_path.write_text(tooling_path.read_text().replace('工装,模具','旧工装,模具').replace('2026-10-20T10:00:00+08:00','2026-10-19T10:00:00+08:00'), encoding='utf-8')
    import_dataset(tmp_path)
    with SessionLocal() as db:
        name=db.execute(text("select c_tool_name from t_mst_tooling_resource where c_tool_id=:id"),{'id':f'T-{suffix}'}).scalar()
    assert name == '工装'


def test_non_empty_dataset_replay_calls_unified_solver(tmp_path):
    """代表性隔离包必须能从 CSV 导入后直接做非写入统一 CP-SAT 回放。"""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    import shutil
    source=Path(__file__).parents[1] / 'data_templates'
    for path in source.glob('*.csv'):
        shutil.copy(path, tmp_path / path.name)
    suffix='REPLAY-'+__import__('uuid').uuid4().hex[:8]
    now=datetime.now(ZoneInfo('Asia/Shanghai'))
    stamp=now.isoformat()
    due=(now+timedelta(days=2)).isoformat()

    def append(name, row):
        with (tmp_path/name).open('a', encoding='utf-8', newline='') as fh:
            fh.write(row+'\n')

    customer=f'C-{suffix}'; product=f'P-{suffix}'; route=f'RT-{suffix}'; process=f'OP-{suffix}'; resource=f'R-{suffix}'; order=f'O-{suffix}'
    append('customers.csv', f'{customer},{customer},回放客户,A,active,{stamp}')
    append('products.csv', f'{product},{product},回放产品,1,M-{suffix},100,20,1,件,{stamp}')
    append('routes.csv', f'{route},{route},V1,{product},active,,,{stamp}')
    append('processes.csv', f'{process},{route},PROC-{suffix},回放工序,1,30,minute,,,,0,0,0,0,0,0,{stamp}')
    append('resources.csv', f'{resource},{resource},回放设备,前道车间,available,Asia/Shanghai,true,{stamp}')
    append('resource_capabilities.csv', f'{resource},PROC-{suffix},{product},,0,9999,0,9999,0,9999,60,件/小时,false,{stamp}')
    for offset in range(3):
        day=(now+timedelta(days=offset)).date().isoformat()
        append('calendar.csv', f'CAL-{suffix}-{offset},前道车间,Asia/Shanghai,V1,{day},true,D,00:00,23:59,false,0,,regular,ERP,回放,{stamp}')
    append('orders.csv', f'{order},{order},1,{customer},A,{product},10,件,{due},false,pending,READY,,{stamp}')
    append('material_readiness.csv', f'{order},M-{suffix},回放材料,10,10,0,件,,READY,{stamp}')
    report=import_dataset(tmp_path)
    assert report['valid'] is True
    replay_report=replay(tmp_path, solve=True, baseline_id=f'REPLAY-{suffix}')
    assert replay_report['valid'] is True
    assert replay_report['summary']['ready'] == 1
    assert replay_report['solver']['status'] in {'optimal','feasible'}
    assert replay_report['solver']['taskCount'] == 1


def test_replay_blocks_mes_quantity_conflicts_before_solver(tmp_path):
    """MES 报工超过计划量时，回放必须阻断，不能给出可行排程结论。"""
    import shutil
    source = Path(__file__).parents[1] / 'data_templates'
    for path in source.glob('*.csv'):
        shutil.copy(path, tmp_path / path.name)

    with (tmp_path / 'mes_tasks.csv').open('a', encoding='utf-8', newline='') as fh:
        fh.write('MES-REPLAY-1,APS-REPLAY-1,V-FORMAL,O-REPLAY,P-REPLAY,R-REPLAY,completed,10,0,2026-10-24T10:00:00+08:00\n')
    with (tmp_path / 'mes_events.csv').open('a', encoding='utf-8', newline='') as fh:
        fh.write('EV-REPLAY-1,MES-REPLAY-1,APS-REPLAY-1,report,2026-10-24T10:10:00+08:00,11,11,0,normal,IDEMP-REPLAY-1\n')

    report = replay(tmp_path)
    assert report['valid'] is True
    assert report['execution']['consistent'] is False
    assert any(error['code'] == 'MES_REPLAY_QUANTITY_EXCEEDS_PLAN' for error in report['execution']['errors'])

    blocked = replay(tmp_path, solve=True, baseline_id='REPLAY-INTEGRITY-BLOCK')
    assert blocked['solver']['status'] == 'blocked_by_execution_integrity'
