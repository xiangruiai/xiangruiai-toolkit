"""CNY reference values, not a payment API. Public permanent packs, in fen."""

from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from picwish_api import decimal_text, points

PRICE_DATE = "2026-12-20"
PRICE_SOURCE = "https://picwish.cn/api-pricing"
PACKS = (
    (200, 1990),
    (1000, 7900),
    (3000, 19900),
    (5000, 29900),
    (10000, 48900),
    (30000, 129900),
    (50000, 212900),
    (80000, 329900),
    (500000, 1999900),
)
REFERENCE = (1000, 7900)
UNIT = Decimal(REFERENCE[1]) / 100 / REFERENCE[0]


def cny(value):
    return format(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f")


def top_up(missing):
    """Minimize out-of-pocket cost over public permanent packs. No renewals, trials or promotions."""
    if not missing:
        return {"estimate_cny": "0.00", "packs": [], "extra_credits": "0", "multiple_purchases": False}
    if missing > PACKS[-1][0]:
        return None  # Enterprise pricing needs a separate quote.
    unit = PACKS[0][0]
    count = int((missing / unit).to_integral_value(rounding=ROUND_CEILING))
    # At least n units. A pack larger than the deficit is a valid final choice.
    best = [(0, 0, 0, -1)]
    for n in range(1, count + 1):
        choices = []
        for i, (size, fen) in enumerate(PACKS):
            cost, bought, num, _ = best[max(0, n - size // unit)]
            choices.append((cost + fen, bought + size, num + 1, i))
        best.append(min(choices))
    cost, bought, num, _ = best[count]
    packs = {}
    while count > 0:
        size = PACKS[best[count][3]][0]
        packs[size] = packs.get(size, 0) + 1
        count -= size // unit
    first = next((size, fen) for size, fen in PACKS if size >= missing)
    return {
        "estimate_cny": cny(Decimal(cost) / 100),
        "packs": [{"credits": size, "count": n} for size, n in sorted(packs.items())],
        "extra_credits": decimal_text(Decimal(bought) - missing),
        "multiple_purchases": num > 1,
        "single_pack": {"credits": first[0], "price_cny": cny(Decimal(first[1]) / 100)},
    }


def money(credits, balance=None):
    amount = points(credits)
    raw = amount * UNIT
    available = None if balance is None else points(balance)
    gap = None if available is None and amount else max(Decimal(0), amount - (available or Decimal(0)))
    refill = top_up(gap) if gap is not None else None
    estimate = refill["estimate_cny"] if refill else None
    text = f"预计消耗 {decimal_text(amount)} 算粒，按永久包 1,000 算粒 79 元折合约 ¥{cny(raw)}。"
    if not amount:
        text = "无需新增算粒，折合 ¥0.00，无需另付。"
    elif gap is None:
        text += "余额未核实，需另付金额待查。"
    elif not gap:
        text += "余额足够，本次需另付 ¥0.00。"
    elif refill:
        labels = " + ".join(f"{p['credits']} 算粒 × {p['count']}" for p in refill["packs"])
        text += f"还差 {decimal_text(gap)} 算粒，按永久包估计需另付 ¥{estimate}（{labels}）。"
        if refill["multiple_purchases"]:
            text += "组合价以可叠加为前提。"
        text += "未购买。"
    else:
        text += f"还差 {decimal_text(gap)} 算粒，大额补充需另询价。"
    return {
        "currency": "CNY",
        "reference_credits": REFERENCE[0],
        "reference_price_cny": cny(Decimal(REFERENCE[1]) / 100),
        "per_credit_cny": decimal_text(UNIT),
        "reference_cost_cny": cny(raw),
        "unrounded_cny": decimal_text(raw),
        "available_credits": decimal_text(available) if available is not None else None,
        "shortfall_credits": decimal_text(gap) if gap is not None else None,
        "additional_cash_cny": estimate,
        "permanent_pack_estimate": refill,
        "price_date": PRICE_DATE,
        "price_source": PRICE_SOURCE,
        "summary": text,
    }
