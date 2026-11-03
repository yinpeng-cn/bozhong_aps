-- New imports default to C. Existing APS-maintained S/A/B/C grades stay intact.
alter table t_mst_customer_customer alter column c_customer_grade set default 'C';
alter table t_ord_base_production_order alter column c_customer_grade_snapshot set default 'C';
update t_mst_customer_customer
set c_customer_grade='C',d_grade_effective_time=coalesce(d_grade_effective_time,now()),d_update_time=now()
where c_customer_grade is null or btrim(c_customer_grade)='';
