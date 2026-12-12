from decimal import Decimal, ROUND_HALF_UP


def invoice(amount: str, quantity: int) -> str:
    """Calculate the subtotal after checking the invoice inputs."""
    value = Decimal(amount)
    if not value.is_finite() or value < 0:
        raise ValueError("amount must be finite and non-negative")
    if type(quantity) is not int or quantity < 0:
        raise ValueError("quantity must be a positive integer")
    result = value * quantity
    return format(result.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), ".2f")
