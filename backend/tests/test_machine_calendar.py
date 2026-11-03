"""Machine capacity uses the complete day; crew lunch is not a shutdown."""
from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.db.session import SessionLocal
from app.scheduling.constraint_model import ConstraintService
from app.scheduling.planning_models import scenario_policy
from app.scheduling.snapshot_builder import build_planning_snapshot
from app.scheduling.unified_model import UnifiedCPSATSolver


def test_template_placeholder_solver_runs_through_lunch_and_respects_downtime():
    suffix=uuid4().hex[:8]
    shop=f'SIM-CALENDAR-{suffix}'
    started=datetime(2098, 10, 30, 8, tzinfo=ZoneInfo('Asia/Shanghai'))
    resource={'c_resource_id':shop,'c_resource_code':shop,'c_workshop_code':shop,
              'c_timezone':'Asia/Shanghai','j_capability_data':{}}
    with SessionLocal() as db:
        # Transaction-only fixtures: nothing persists in the local business DB.
        db.execute(text('''insert into t_res_shift_template(c_shift_id,c_shift_name,c_scope,j_shifts,n_hours,b_active,d_effective_date)
            values(:id,'SIM calendar',:shop,cast(:shifts as jsonb),8,true,'2098-01-01')'''),
            {'id':shop,'shop':shop,'shifts':'[{"start":"08:00","end":"12:00","break":30},{"start":"14:00","end":"18:00"}]'})
        db.execute(text('''insert into t_res_calendar_work_calendar(c_calendar_id,c_workshop_code,d_calendar_date,b_working_day,j_work_periods)
            values(:id,:shop,:day,true,cast(:periods as jsonb))'''),
            {'id':shop,'shop':shop,'day':started.date(),'periods':'[{"start":"00:00","end":"23:59"}]'})
        service=ConstraintService(db,started,1440)
        assert service.calendar_blocks(resource)==[(600,1440)]
        snapshot=build_planning_snapshot(data_baseline_id='SIM',rule_version_id='SIM',resources=[resource],tasks=[
            {'task_id':'SIM-A','order_id':'SIM-O','process_id':'SIM-P1','product_id':'SIM-P',
             'quantity':1,'duration_minutes':240,'metadata':{'sequence':1}},
            {'task_id':'SIM-B','order_id':'SIM-O','process_id':'SIM-P2','product_id':'SIM-P',
             'quantity':1,'duration_minutes':240,'metadata':{'sequence':2}},
        ])
        solver=UnifiedCPSATSolver(db,started,1440,max_time_seconds=3,workers=1)
        result=solver.solve(snapshot,scenario_policy('primary'))
        assert result.status=='optimal',result.conflicts
        tasks={row['task_id']:row for row in result.tasks}
        assert tasks['SIM-A']['start']==started
        assert tasks['SIM-A']['end']==tasks['SIM-B']['start']
        assert tasks['SIM-B']['start'].hour==12
        assert tasks['SIM-B']['end'].hour==16
        # Actual machine maintenance continues to block production at lunch.
        solver.service.unavailable_blocks=lambda _: [(240,300)]
        result=solver.solve(snapshot,scenario_policy('primary'))
        assert result.status=='optimal',result.conflicts
        tasks={row['task_id']:row for row in result.tasks}
        assert tasks['SIM-B']['start'].hour==13
        db.rollback()
