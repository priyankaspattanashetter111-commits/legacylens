from decimal import Decimal, ROUND_HALF_UP


CENT = Decimal("0.01")


def invoice(amount: str, quantity: int) -> str:
    """Return the invoice subtotal as a two-place decimal string."""
    value = Decimal(amount)
    if not value.is_finite() or value < 0:
        raise ValueError("amount must be finite and non-negative")
    if type(quantity) is not int or quantity < 1:
        raise ValueError("quantity must be a positive integer")
    return format((value * quantity).quantize(CENT, rounding=ROUND_HALF_UP), ".2f")
