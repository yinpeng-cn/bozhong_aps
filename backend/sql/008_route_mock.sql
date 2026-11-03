INSERT INTO t_mst_route_process_route(c_route_id,c_route_code,c_route_version,c_product_id,c_route_status,j_route_data)
VALUES
('ROUTE-P-TEST','RT-TEST-STD','V1.0','P-TEST','active','{"name":"测试产品标准路线","category":"礼品袋","structure":["印刷"],"products":["P-TEST"],"orders":[]}'),
('ROUTE-P-DEMO','RT-DEMO-STD','V1.0','P-DEMO','active','{"name":"数据库联调产品标准路线","category":"礼品袋","structure":["覆膜","成型"],"products":["P-DEMO"],"orders":[]}')
ON CONFLICT (c_route_id) DO UPDATE SET c_route_code=excluded.c_route_code,c_product_id=excluded.c_product_id,c_route_status=excluded.c_route_status,j_route_data=excluded.j_route_data,d_update_time=now();

INSERT INTO t_mst_route_process(c_process_id,c_route_id,c_process_code,c_process_name,n_sequence_no,b_required,c_process_type,n_standard_duration,c_duration_unit,j_process_constraints)
VALUES
('PROC-P-TEST-PRINT','ROUTE-P-TEST','PRINT','印刷',1,true,'manufacturing',60,'minute','{}'::jsonb),
('PROC-P-DEMO-LAM','ROUTE-P-DEMO','LAMINATION','覆膜',1,true,'manufacturing',60,'minute','{}'::jsonb),
('PROC-P-DEMO-FORM','ROUTE-P-DEMO','FORMING','成型',2,true,'manufacturing',60,'minute','{}'::jsonb)
ON CONFLICT (c_process_id) DO UPDATE SET c_route_id=excluded.c_route_id,c_process_code=excluded.c_process_code,c_process_name=excluded.c_process_name,n_sequence_no=excluded.n_sequence_no,n_standard_duration=excluded.n_standard_duration,j_process_constraints=excluded.j_process_constraints,d_update_time=now();
