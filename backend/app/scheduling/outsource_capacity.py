"""Finite capacity for whole lots sent to an external process or supplier."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from math import ceil, lcm
from zoneinfo import ZoneInfo

from .constraint_model import as_constraints
from .occupancy import timestamp


def _finite_number(value):
    number = Decimal(str(value))
    # Input quantities and rates use numeric SQL columns / JSON numbers. Check
    # the exponent before converting to a fraction so malformed large exponents
    # cannot allocate a gigantic integer while parsing the route.
    if not number.is_finite() or (number and not -324 <= number.adjusted() <= 308):
        raise ValueError('Number exceeds supported range')
    return Fraction(number) if number else Fraction(0)


def _load_segments(quantity, rule):
    try:
        load = _finite_number(quantity) / _finite_number(rule.get('capacityPerDay'))
    except (InvalidOperation, TypeError, ValueError, ZeroDivisionError):
        return
    if load <= 0:
        return
    full, remainder = divmod(load, 1)
    if full:
        yield 0, full, Fraction(1)
    if remainder:
        yield full, full + 1, remainder


def daily_capacity_usage(start, quantity, rule, *, first_date=None, last_date=None):
    """Map China-local calendar dates to consumed fractions of the channel's daily rate."""
    start = timestamp(start)
    if not start:
        return {}
    day = start.astimezone(ZoneInfo('Asia/Shanghai')).date()
    begin = max(0, (first_date - day).days) if first_date else 0
    end = ((last_date or day.max) - day).days + 1
    return {day + timedelta(days=i): demand for a, b, demand in _load_segments(quantity, rule)
            for i in range(max(a, begin), min(b, end))}


def assess_outsource(rule, operation, quantity, max_lead_minutes):
    mode = rule.get('mode', '自制')
    if mode == '自制':
        return None, None
    if mode not in ('可委外', '必须委外'):
        return None, ('OUTSOURCE_MODE_INVALID', '工序加工方式无效')
    try:
        days = _finite_number(rule['leadTimeDays'])
        capacity = _finite_number(rule['capacityPerDay'])
        limit = _finite_number(rule['maxQty'])
        qty = _finite_number(quantity)
        if days < 0 or capacity <= 0 or limit <= 0 or qty <= 0:
            raise ValueError
    except (InvalidOperation, KeyError, TypeError, ValueError, ZeroDivisionError):
        return None, ('OUTSOURCE_RULE_INVALID', '请维护有效的委外提前期、日承接能力和单次上限')
    if qty > limit:
        return None, ('OUTSOURCE_LOT_LIMIT', f'委外数量 {quantity:g} 超过单次委外上限 {float(limit):g}')
    if qty > capacity * max(1, days):
        return None, ('OUTSOURCE_CAPACITY_INSUFFICIENT', '当前渠道在所填提前期内的日承接能力不足以处理整批委外数量')
    key = rule.get('capacityKey') or rule.get('supplier') or operation.get('process_code') or operation.get('process_id')
    minutes = ceil(days * 1440)
    if minutes > max_lead_minutes:
        return None, ('OUTSOURCE_RULE_INVALID', '委外提前期超出可计算的日期范围')
    return (str(key), minutes, qty / capacity), None


class SupplierCapacity:
    """A lot consumes the dispatch day's quota, then subsequent days for larger lots.

    The demand is a fraction of the maintained daily rate. This lets multiple
    processes with different rates share one supplier's working capacity.
    """
    def __init__(self, model, started, horizon):
        self.model = model
        self.local_start = started.astimezone(ZoneInfo('Asia/Shanghai'))
        self.minute_of_day = self.local_start.hour * 60 + self.local_start.minute
        self.last_day = (self.minute_of_day + horizon) // 1440
        self.loads = defaultdict(list)
        self.fixed_changes = defaultdict(lambda: defaultdict(Fraction))

    def add_lot(self, key, load, start, selected, index):
        day = self.model.new_int_var(0, self.last_day, f'outsource_day_{index}')
        self.model.add_division_equality(day, start + self.minute_of_day, 1440)
        full_days, remainder = divmod(load, 1)
        if full_days:
            interval = self.model.new_optional_fixed_size_interval_var(day, full_days, selected, f'outsource_full_days_{index}')
            self.loads[key].append((interval, Fraction(1)))
        if remainder:
            interval = self.model.new_optional_fixed_size_interval_var(day + full_days, 1, selected, f'outsource_partial_day_{index}')
            self.loads[key].append((interval, remainder))

    def add_formal(self, row):
        details = as_constraints(row.get('j_schedule_details'))
        rule = details.get('outsourceRule')
        if not rule or row.get('c_resource_id'):
            return
        start = timestamp(row.get('d_plan_start_time') or row.get('start'))
        qty = row.get('n_plan_quantity') or row.get('quantity')
        key = rule.get('capacityKey') or rule.get('supplier') or row.get('c_process_code') or row.get('c_order_process_id')
        if not start or not qty or not key:
            return
        day = (start.astimezone(self.local_start.tzinfo).date() - self.local_start.date()).days
        changes = self.fixed_changes[str(key)]
        for begin, end, demand in _load_segments(qty, rule):
            begin, end = max(day + begin, 0), min(day + end, self.last_day + 1)
            if begin < end:
                changes[begin] += demand
                changes[end] -= demand

    def bind(self):
        for key, loads in self.loads.items():
            # Immutable, previously booked lots can already overlap. At most
            # the whole day remains occupied; such history must not make all
            # later dates infeasible. A long lot needs only two event ranges.
            previous, occupied = 0, Fraction(0)
            for day, change in sorted(self.fixed_changes.get(key, {}).items()):
                if occupied and day > previous:
                    interval = self.model.new_fixed_size_interval_var(previous, day - previous, f'formal_outsource_{key}_{previous}')
                    loads.append((interval, min(1, occupied)))
                previous, occupied = day, occupied + change
            scale = 1
            for _, demand in loads:
                scale = lcm(scale, demand.denominator)
                if scale > 10**9:
                    # CP-SAT needs bounded integer coefficients. Round conservatively
                    # when heterogeneous rates have a very large common denominator.
                    scale = 10**9
                    break
            self.model.add_cumulative([i for i, _ in loads], [ceil(d * scale) for _, d in loads], scale)
