"""Pairwise overlap arithmetic for the compare-overlap endpoint.

Mixes are dicts of market/region -> share of revenue (0-1). Some keys are not
one place: `Unsplit` is a line spanning several markets, a broad region (Asia
Pacific) spans several country groups, and two companies' `Other` need not be
the same thing. Revenue there may or may not overlap, so an overlap is a range:
`low` counts only what is certainly shared, `value` everything that could be.
"""
from __future__ import annotations

from collections.abc import Mapping

UNSPLIT = "Unsplit"
OTHER = "Other"
#: A range narrower than this is shown as one figure (its low end).
MIN_RANGE = 0.01
#: A range this wide ("0 to 95%") says nothing: no figure.
MAX_RANGE = 0.9
#: With this much of a company unsplit, nothing can be said about its overlap.
ALL_UNSPLIT = 0.99


def shares(rows: list[tuple[str, float]]) -> dict[str, float]:
    """Key -> share of the total (0-1). Repeated keys add up; empty or zero total gives {}."""
    totals: dict[str, float] = {}
    for key, value in rows:
        totals[key] = totals.get(key, 0.0) + value
    total = sum(totals.values())
    if total <= 0:
        return {}
    return {k: v / total for k, v in totals.items()}


def _max_flow(left: list[float], right: list[float], edge: list[list[bool]]) -> float:
    """The most that `left` amounts can be paired with `right` ones along `edge`s."""
    left, right = list(left), list(right)
    flow = [[0.0] * len(right) for _ in left]
    total, eps = 0.0, 1e-9
    while True:
        # A shortest augmenting path: left nodes with some left, back along flow.
        came: dict[tuple[str, int], tuple[str, int] | None] = {
            ("l", i): None for i, v in enumerate(left) if v > eps}
        queue, end = list(came), None
        while queue and end is None:
            side, i = queue.pop(0)
            if side == "l":
                steps = [("r", j) for j in range(len(right)) if edge[i][j]]
            else:
                if right[i] > eps:
                    end = ("r", i)
                    break
                steps = [("l", k) for k in range(len(left)) if flow[k][i] > eps]
            for s in steps:
                if s not in came:
                    came[s] = (side, i)
                    queue.append(s)
        if end is None:
            return total
        path = [end]
        while (prev := came[path[-1]]) is not None:
            path.append(prev)
        path.reverse()
        amount = min(left[path[0][1]], right[end[1]],
                     *(flow[b[1]][a[1]] for a, b in zip(path, path[1:], strict=False)
                       if a[0] == "r"))
        for a, b in zip(path, path[1:], strict=False):
            if a[0] == "l":
                flow[a[1]][b[1]] += amount
            else:
                flow[b[1]][a[1]] -= amount
        left[path[0][1]] -= amount
        right[end[1]] -= amount
        total += amount


def _reach(key: str, own: Mapping[str, float], spans: Mapping[str, frozenset[str]]
           ) -> frozenset[str] | None:
    """Where a key's revenue may be; None = anywhere. A company's lines do not
    overlap each other, so a broad region excludes the groups it names itself."""
    if key == UNSPLIT:
        return None
    if key in spans:
        return spans[key] - (own.keys() - {OTHER})
    return frozenset({key})


def mix_overlap(a: Mapping[str, float], b: Mapping[str, float],
                spans: Mapping[str, frozenset[str]] | None = None) -> dict | None:
    """{"low", "value", "upper_bound"}: the share both certainly have in
    common, the most it could be, and whether those differ. None when either
    mix is empty or wholly unsplit, or the range too wide to say anything."""
    if not a or not b or max(a.get(UNSPLIT, 0.0), b.get(UNSPLIT, 0.0)) >= ALL_UNSPLIT:
        return None
    spans = spans or {}
    vague = {UNSPLIT, OTHER, *spans}
    low = sum(min(v, b[k]) for k, v in a.items() if k in b and k not in vague)
    ka, kb = list(a), list(b)
    ra, rb = [_reach(k, a, spans) for k in ka], [_reach(k, b, spans) for k in kb]
    high = _max_flow([a[k] for k in ka], [b[k] for k in kb],
                     [[x is None or y is None or bool(x & y) for y in rb] for x in ra])
    high = min(high, 1.0)
    if high - low >= MAX_RANGE:
        return None
    if high - low < MIN_RANGE:
        return {"low": low, "value": low, "upper_bound": False}
    return {"low": low, "value": high, "upper_bound": True}


def holders_overlap(a: int, b: int, both: int) -> dict:
    union = a + b - both
    return {
        "jaccard": both / union if union > 0 else None,
        "a_in_b": both / a if a > 0 else None,
        "b_in_a": both / b if b > 0 else None,
    }


def same_company(cik_a, cik_b) -> bool:
    return cik_a is not None and cik_a == cik_b
