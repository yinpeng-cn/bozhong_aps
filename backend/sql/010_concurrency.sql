alter table t_aps_version_schedule_version add column if not exists n_expected_version bigint not null default 1;
