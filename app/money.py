"""Conservative USD arithmetic for quote reservations and the job ledger."""

from decimal import ROUND_CEILING, Decimal


def money(value) -> Decimal:
    amount = Decimal(str(value))
    if not amount.is_finite():
        raise ValueError("Invalid USD amount")
    return amount.quantize(Decimal("0.000001"), rounding=ROUND_CEILING)


def money_str(value) -> str:
    return format(money(value), "f")
