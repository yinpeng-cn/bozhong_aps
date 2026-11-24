-- Old schedule tasks retain their original order operation and sequence.
begin;
alter table t_ord_route_order_process
    drop constraint if exists t_ord_route_order_process_c_order_id_n_sequence_no_key;
create unique index if not exists ux_order_process_active_sequence
    on t_ord_route_order_process(c_order_id,n_sequence_no) where c_process_status <> 'superseded';
commit;
