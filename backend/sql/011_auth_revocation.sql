create table if not exists t_sys_auth_revoked_token (c_token_hash varchar(128) primary key,d_revoked_time timestamptz not null default now(),c_user_id varchar(64));
