import csv
import shutil
from pathlib import Path

from sqlalchemy import text

from app.db.session import SessionLocal
from app.scheduling.constraint_model import calendar_block_intervals
from app.services.material_status import calculate_material_status
from tools.import_production_dataset import import_dataset
from tools.validate_production_dataset import validate_dataset


def _append(path: Path, values: list[str]) -> None:
    with path.open('a', encoding='utf-8', newline='') as fh:
        csv.writer(fh).writerow(values)


def test_protocol_migration_columns_and_receipt_boundary_exist():
    with SessionLocal() as db:
        columns = {row[0] for row in db.execute(text("""select column_name from information_schema.columns
            where table_name in ('t_mst_product_product','t_aps_task_schedule_task')"""))}
        assert {'d_bom_source_update_time','c_bom_version','c_bom_source_batch_id','d_source_update_time','c_source_batch_id'} <= columns
        assert db.execute(text("select to_regclass('t_int_mes_receipt_fact')")).scalar() == 't_int_mes_receipt_fact'
    assert db.execute(text("select to_regclass('t_mst_product_bom_version')")).scalar() == 't_mst_product_bom_version'


def test_staff_break_does_not_reduce_machine_working_window():
    blocks = calendar_block_intervals({'b_working_day': True, 'j_work_periods': [{'start': '08:00', 'end': '18:00', 'break': 60}]}, 0, 1440)
    assert blocks == [(0, 480), (1080, 1440)]


def test_explicit_staff_lunch_keeps_machine_running():
    blocks = calendar_block_intervals({'b_working_day': True, 'j_work_periods': [{
        'start': '08:00', 'end': '18:00', 'breakStart': '12:00', 'breakEnd': '13:00'
    }]}, 0, 1440)
    assert blocks == [(0, 480), (1080, 1440)]


def test_substitute_material_group_is_or_but_mandatory_items_are_and():
    bom = [{'materialId': 'M-A', 'requiredQuantity': 1},
           {'materialId': 'M-B', 'requiredQuantity': 1, 'substituteGroup': 'ALT-1'},
           {'materialId': 'M-C', 'requiredQuantity': 1, 'substituteGroup': 'ALT-1'}]
    details = [
        {'c_material_id': 'M-A', 'n_required_quantity': 1, 'n_available_quantity': 1, 'c_material_ready_status': 'READY'},
        {'c_material_id': 'M-B', 'n_required_quantity': 1, 'n_available_quantity': 0, 'c_material_ready_status': 'SHORTAGE'},
        {'c_material_id': 'M-C', 'n_required_quantity': 1, 'n_available_quantity': 1, 'c_material_ready_status': 'READY'},
    ]
    assert calculate_material_status(bom, details) == 'READY'


def test_unknown_material_status_never_becomes_ready(tmp_path):
    source = Path(__file__).parents[1] / 'data_templates'
    for path in source.glob('*.csv'):
        shutil.copy(path, tmp_path / path.name)
    suffix = 'UNKNOWN-' + __import__('uuid').uuid4().hex[:8]
    ts = '2026-10-20T10:00:00+08:00'
    _append(tmp_path / 'customers.csv', [f'C-{suffix}', f'C-{suffix}', '客户', 'A', 'active', ts])
    _append(tmp_path / 'products.csv', [f'P-{suffix}', f'P-{suffix}', '产品', '1', 'M-'+suffix, '', '', '', '件', ts])
    _append(tmp_path / 'bom.csv', [f'P-{suffix}', '1', 'P1', f'M-{suffix}', '材料', '1', '件', '', ts])
    _append(tmp_path / 'orders.csv', [f'O-{suffix}', f'O-{suffix}', '1', f'C-{suffix}', 'A', f'P-{suffix}', '1', '件', '2026-10-21T10:00:00+08:00', 'false', 'pending', 'READY', '', ts])
    _append(tmp_path / 'material_readiness.csv', [f'O-{suffix}', f'M-{suffix}', '材料', '1', '1', '0', '件', '', 'UNKNOWN', ts])
    report = validate_dataset(tmp_path)
    assert report['valid'], report['errors']
    import_dataset(tmp_path)
    with SessionLocal() as db:
        status = db.execute(text('select c_material_ready_status from t_ord_base_production_order where c_order_id=:id'), {'id': f'O-{suffix}'}).scalar()
    assert status == 'UNKNOWN'
