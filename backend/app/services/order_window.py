"""Calendar window for ERP production documents in the active plan pool."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo('Asia/Shanghai')
ERP_ORDER_WINDOW_DAYS = 180


def erp_order_window(as_of: datetime):
    today = as_of.astimezone(SHANGHAI).date()
    return today - timedelta(days=ERP_ORDER_WINDOW_DAYS - 1), today + timedelta(days=1)


def erp_order_time(value):
    if value is None or value == '':
        return None
    stamp = datetime.fromisoformat(str(value).strip().replace('Z', '+00:00'))
    return stamp.astimezone(SHANGHAI) if stamp.tzinfo else stamp.replace(tzinfo=SHANGHAI)


def order_window_sql(alias):
    today = "(current_timestamp at time zone 'Asia/Shanghai')::date"
    start = f"(({today} - {ERP_ORDER_WINDOW_DAYS - 1})::timestamp at time zone 'Asia/Shanghai')"
    end = f"(({today} + 1)::timestamp at time zone 'Asia/Shanghai')"
    # Legacy ERP rows get their document date on sync; APS-local rows have no source timestamp.
    return (f"({alias}.d_source_update_time is null or {alias}.d_order_time is null "
            f"or ({alias}.d_order_time >= {start} and {alias}.d_order_time < {end}))")
