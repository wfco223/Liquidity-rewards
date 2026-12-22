"""Prices, dollars and shares in words, the same on every part of the page."""

EPS = 1e-9


def cents(p: float) -> str:
    return f"{p * 100:.1f}".removesuffix(".0") + "¢"


def usd(x: float) -> str:
    return f"${x:,.2f}"


def count(q: float) -> str:
    text = f"{q:,.2f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def shares(q: float) -> str:
    return count(q) + (" share" if abs(q - 1.0) < EPS else " shares")
