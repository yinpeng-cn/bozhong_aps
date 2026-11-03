-- 工序编码驱动车间归属；未知工序不自动分配。配置不随 ERP 路线覆盖。
create table if not exists t_mst_process_workshop (
 c_process_code varchar(128) primary key,
 c_workshop_code varchar(64),
 c_status varchar(32) not null default 'pending' check(c_status in ('active','pending')),
 c_source varchar(64) not null default 'APS_MANUAL',
 c_updated_by varchar(64),
 d_update_time timestamptz not null default now(),
 constraint ck_process_workshop_active check(c_status <> 'active' or (c_workshop_code is not null and c_workshop_code in ('印刷车间','机械车间','制袋车间','包装车间')))
);
insert into t_mst_process_workshop(c_process_code,c_workshop_code,c_status,c_source)
select code,shop,'active','APPROVED_SIM_20261102' from (values
 ('1056','印刷车间'),('A1','印刷车间'),('A2','印刷车间'),('A9','印刷车间'),
 ('0084','机械车间'),('0090','机械车间'),('1081','机械车间'),('1082','机械车间'),
 ('B1','机械车间'),('C','机械车间'),('D','机械车间'),('E','机械车间'),('F','机械车间'),
 ('F1','机械车间'),('G','机械车间'),('H','机械车间'),('J','机械车间'),('K','机械车间'),('M','机械车间'),
 ('0082','制袋车间'),('1001','制袋车间'),('1002','制袋车间'),('1098','制袋车间'),
 ('0120','包装车间'),('0122','包装车间'),('1003','包装车间'),('1038','包装车间'),('1099','包装车间')
) v(code,shop) on conflict(c_process_code) do nothing;
insert into t_mst_process_workshop(c_process_code,c_status,c_source)
select code,'pending','APPROVED_SIM_20261102' from (values ('0092'),('0097'),('0121'),('1100'),('I')) v(code)
on conflict(c_process_code) do nothing;

-- Reapplying the migration also strengthens the check on earlier dev installs.
alter table t_mst_process_workshop drop constraint if exists t_mst_process_workshop_check;
alter table t_mst_process_workshop drop constraint if exists ck_process_workshop_active;
alter table t_mst_process_workshop add constraint ck_process_workshop_active
 check(c_status <> 'active' or (c_workshop_code is not null and c_workshop_code in ('印刷车间','机械车间','制袋车间','包装车间')));
