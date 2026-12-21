"""Pairwise overlap arithmetic for the compare-overlap endpoint.

Mixes are dicts of market/region -> share of revenue (0-1). ``Unsplit`` is a
segment spanning several markets, so it may sit in any market of the other
company: an overlap that uses it is an upper bound, never a point value.
"""

UNSPLIT = "Unsplit"


def shares(rows: list[tuple[str, float]]) -> dict[str, float]:
    """Key -> share of the total (0-1). Repeated keys add up; empty or zero total gives {}."""
    totals: dict[str, float] = {}
    for key, value in rows:
        totals[key] = totals.get(key, 0.0) + value
    total = sum(totals.values())
    if total <= 0:
        return {}
    return {k: v / total for k, v in totals.items()}


def mix_overlap(a: dict[str, float], b: dict[str, float]) -> tuple[float | None, bool]:
    """(overlap 0-1, upper_bound). An empty mix is no data: (None, False)."""
    if not a or not b:
        return None, False
    ua, ub = a.get(UNSPLIT, 0.0), b.get(UNSPLIT, 0.0)
    named_a = {k: v for k, v in a.items() if k != UNSPLIT}
    named_b = {k: v for k, v in b.items() if k != UNSPLIT}
    matched = sum(min(v, named_b[k]) for k, v in named_a.items() if k in named_b)
    rem_a = sum(named_a.values()) - matched
    rem_b = sum(named_b.values()) - matched
    # Unsplit revenue may fall in any market the other side has not yet matched.
    x = min(ua, rem_b)
    y = min(ub, rem_a)
    total = matched + x + y
    if ua > x and ub > y:
        total += min(ua - x, ub - y)
    return min(total, 1.0), ua > 0 or ub > 0


def holders_overlap(a: int, b: int, both: int) -> dict:
    union = a + b - both
    return {
        "jaccard": both / union if union > 0 else None,
        "a_in_b": both / a if a > 0 else None,
        "b_in_a": both / b if b > 0 else None,
    }


def same_company(cik_a, cik_b) -> bool:
    return cik_a is not None and cik_a == cik_b
