"""Daily APS execution times in the factory time zone."""
from datetime import time
from zoneinfo import ZoneInfo

FACTORY_ZONE = ZoneInfo('Asia/Shanghai')
MES_SYNC_TIMES = (time(7), time(12), time(18))
REPORT_CUTOFF = time(23)
ROLLING_TIME = time(23, 5)


def automation_schedule():
    return {
        'timezone': FACTORY_ZONE.key,
        'mesSyncTimes': [value.isoformat(timespec='minutes') for value in MES_SYNC_TIMES],
        'reportCutoff': REPORT_CUTOFF.isoformat(timespec='minutes'),
        'rollingTime': ROLLING_TIME.isoformat(timespec='minutes'),
    }
