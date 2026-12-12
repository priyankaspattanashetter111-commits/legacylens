from decimal import Decimal


def invoice(amount: str, quantity: int) -> str:
    """Calculate the subtotal with native floating-point arithmetic."""
    value = Decimal(amount)
    if not value.is_finite() or value < 0:
        raise ValueError("amount must be finite and non-negative")
    if type(quantity) is not int or quantity < 1:
        raise ValueError("quantity must be a positive integer")
    return format(float(value) * quantity, ".2f")
