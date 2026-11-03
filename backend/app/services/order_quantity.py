"""Production-pool eligibility uses original order-line quantity, never remaining work."""
from decimal import Decimal, InvalidOperation

MIN_ORDER_QUANTITY = Decimal('500')


def below_minimum_order_quantity(value) -> bool:
    # Missing/malformed quantities continue to the caller's validation; they
    # must not become valid orders or be rounded up across the 500 boundary.
    try:
        quantity = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return False
    return quantity.is_finite() and quantity < MIN_ORDER_QUANTITY
