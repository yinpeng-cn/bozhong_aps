"""Run scheduled MES imports and rolling versions from systemd."""
import argparse
from datetime import datetime
import json
import os

from fastapi import HTTPException
from sqlalchemy import text

from app.api.integration_sync import trigger_mes_actual_sync
from app.api.scheduling import adopt, create_rolling_version
from app.config.automation import FACTORY_ZONE, REPORT_CUTOFF, ROLLING_TIME
from app.config.settings import get_settings
from app.db.session import SessionLocal
from app.schemas.api import AdoptRequest, RollingRequest
from app.security import has_permission
from app.services.adoption_baseline import lock_adoption_state
from app.services.schedule_rules import scheduling_rule
from app.services.ids import new_id
from app.services.sync_transaction import DeferredCommitSession


def automation_operator(db, permissions):
    operator = os.environ.get('APS_AUTOMATION_USER_ID', 'user-admin')
    active = db.execute(text("""
        select 1 from t_sys_base_user where c_user_id=:id
        and c_user_status='active' and b_enabled
    """), {'id': operator}).scalar()
    if not active or any(not has_permission(db, operator, p) for p in permissions):
        raise RuntimeError('APS 自动任务账号已停用或缺少执行权限')
    return {'sub': operator}


def run_rolling(db, user, factory_date):
    run_key = f'daily-rolling:{factory_date.isoformat()}'
    # Serialize promotion and all competing plan writers for the entire
    # snapshot, solve and adoption. A failed check rolls back the candidate.
    lock_adoption_state(db)
    if scheduling_rule(db)['j_rule_snapshot'].get('automaticRolling', True) is False:
        return {'status':'skipped','reason':'AUTOMATIC_ROLLING_DISABLED','date':str(factory_date)}
    seen = db.execute(text("""
        select 1 from t_aud_log_operation_log
        where c_action_code='ROLLING_AUTO' and c_business_type='schedule_version'
        and c_business_id=:key limit 1
    """), {'key': run_key}).scalar()
    if seen:
        return {'status': 'skipped', 'reason': 'ALREADY_RUN', 'date': str(factory_date)}

    cutoff = datetime.combine(factory_date, REPORT_CUTOFF, FACTORY_ZONE)
    source = db.execute(text("""
        select c_schedule_version_id from t_aps_version_schedule_version
        where c_schedule_status='formal' order by d_adopted_time desc nulls last limit 1
    """)).scalar()
    result = {'status': 'skipped', 'reason': 'NO_FORMAL_VERSION'}
    if source:
        transaction = DeferredCommitSession(db)
        result = create_rolling_version(
            RollingRequest(schedule_version_id=source), transaction, user,
            report_cutoff=cutoff,
        )
        if result['status'] == 'candidate':
            version_id = result['scheduleVersionId']
            result.update(adopt(version_id, AdoptRequest(expected_version=1), transaction, user))
    result.update(reportCutoff=cutoff.isoformat(), sourceVersionId=source)
    db.execute(text("""
        insert into t_aud_log_operation_log
            (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status)
        values (:id,:operator,'ROLLING_AUTO','schedule_version',:key,cast(:data as jsonb),'success')
    """), {'id': new_id('audit'), 'operator': user['sub'], 'key': run_key, 'data': json.dumps(result)})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('job', choices=('sync', 'rolling'))
    parser.add_argument('--check', action='store_true', help='Validate configuration without committing writes')
    args = parser.parse_args()
    now = datetime.now(FACTORY_ZONE)
    permissions = ('MES_PUSH',) if args.job == 'sync' else ('SCHEDULE_RUN', 'SCHEDULE_ADOPT')
    try:
        with SessionLocal() as db:
            user = automation_operator(db, permissions)
            if args.job == 'sync':
                if args.check:
                    settings = get_settings()
                    if not (settings.mes_report_openapi_url or settings.nodered_mes_actual_trigger_url):
                        raise RuntimeError('MES 报工同步源未配置')
                    result = {'status': 'configured'}
                else:
                    response = trigger_mes_actual_sync(db, user)
                    result = {k: response[k] for k in ('transport', 'fetched', 'new', 'conflicts', 'complete') if k in response}
            elif not args.check and now.time() < ROLLING_TIME:
                result = {'status': 'skipped', 'reason': 'BEFORE_DAILY_ROLLING_TIME'}
            else:
                result = run_rolling(db, user, now.date())
                if args.check:
                    db.rollback()
                else:
                    db.commit()
        print(json.dumps({'job': args.job, 'check': args.check, **result}, ensure_ascii=False), flush=True)
    except HTTPException as exc:
        print(json.dumps({'job': args.job, 'status': 'failed', 'httpStatus': exc.status_code,
                          'detail': exc.detail}, ensure_ascii=False, default=str), flush=True)
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
