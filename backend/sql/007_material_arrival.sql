ALTER TABLE t_mst_material_inventory ADD COLUMN IF NOT EXISTS c_expected_arrival_date date;
UPDATE t_mst_material_inventory SET c_expected_arrival_date=current_date+3 WHERE c_material_code='MAT-TEST-PAPER';
UPDATE t_mst_material_inventory SET c_expected_arrival_date=current_date+1 WHERE c_material_code='MAT-TEST-INK';
UPDATE t_mst_material_inventory SET c_expected_arrival_date=current_date+5 WHERE c_material_code='MAT-DEMO-BOARD';
UPDATE t_mst_material_inventory SET c_expected_arrival_date=current_date+2 WHERE c_material_code='MAT-DEMO-GLUE';
