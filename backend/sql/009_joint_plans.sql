create table if not exists t_mst_tooling_joint_plan (
 c_joint_plan_id varchar(64) primary key,
 c_joint_plan_code varchar(128) not null unique,
 c_joint_plan_name varchar(255) not null,
 j_plan_data jsonb not null default '{}'::jsonb,
 b_enabled boolean not null default true,
 c_created_by varchar(64), d_create_time timestamptz not null default now(), d_update_time timestamptz not null default now()
);
