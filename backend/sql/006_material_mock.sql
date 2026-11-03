-- 数据库中的物料模拟主数据：用于本地联调，前端不保存任何物料业务数据。
insert into t_mst_product_product(c_product_id,c_product_code,c_product_name,c_product_version,c_specification,c_unit,j_bom_data)
values
('P-TEST','P-TEST','测试产品','1.0','后端同步','件','{"items":[{"materialCode":"MAT-TEST-PAPER","materialName":"测试纸张","requiredQuantity":1.2,"arrivalDate":null},{"materialCode":"MAT-TEST-INK","materialName":"测试油墨","requiredQuantity":0.1,"arrivalDate":null}]}'),
('P-DEMO','P-DEMO','数据库联调产品','1.0','后端同步','件','{"items":[{"materialCode":"MAT-DEMO-BOARD","materialName":"联调纸板","processName":"覆膜","requiredQuantity":1.5,"arrivalDate":null},{"materialCode":"MAT-DEMO-GLUE","materialName":"联调胶水","processName":"成型","requiredQuantity":0.2,"arrivalDate":null}]}')
on conflict(c_product_id) do update set j_bom_data=excluded.j_bom_data,c_product_name=excluded.c_product_name,d_update_time=now();
insert into t_mst_material_inventory(c_material_id,c_material_code,c_material_name,n_available_quantity,c_unit)
values
('MAT-TEST-PAPER','MAT-TEST-PAPER','测试纸张',20,'件'),
('MAT-TEST-INK','MAT-TEST-INK','测试油墨',1,'件'),
('MAT-DEMO-BOARD','MAT-DEMO-BOARD','联调纸板',80,'件'),
('MAT-DEMO-GLUE','MAT-DEMO-GLUE','联调胶水',5,'件')
on conflict(c_material_id) do update set n_available_quantity=excluded.n_available_quantity,c_material_name=excluded.c_material_name,d_update_time=now();
