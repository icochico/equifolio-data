"""The year proof against synthetic releases (a reviewer's Monte Carlo, kept).

Under column-only reading a quarter's candidates are the figures in columns
that name its date: its three-month figure, its year-to-date one, a restated
copy a year later, and — inside an income statement — any segment rows. A
wrong year must never be accepted; one with its quarters printed is.
"""
import random
from datetime import date

import pytest

from src.ingest.sixk_results import prove_year

QS = [date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30), date(2025, 12, 31)]


def _trial(rng, drop_q4: bool, segments: bool):
    g, base = rng.uniform(0.0, 0.6), rng.uniform(50, 5000)
    Q = {k: round(base * (1 + g) ** ((k - 1) / 4) * rng.uniform(0.9, 1.1), 1) for k in (1, 2, 3, 4)}
    ytd = {k: round(sum(Q[j] for j in range(1, k + 1)), 1) for k in (1, 2, 3, 4)}
    cands = {}
    for k, qd in enumerate(QS, 1):
        s = set()
        if not (drop_q4 and k == 4):
            s.add(Q[k] * 1e6)
            if rng.random() < 0.3:  # restated a year later
                s.add(round(Q[k] * rng.uniform(0.97, 1.03), 1) * 1e6)
        if k > 1:
            s.add(ytd[k] * 1e6)
        if segments:
            for share in (0.6, 0.4):
                s.add(round(Q[k] * share, 1) * 1e6)
                if k > 1:
                    s.add(round(ytd[k] * share, 1) * 1e6)
        cands[qd] = s
    return cands, ytd[4] * 1e6, {qd: Q[k] * 1e6 for k, qd in enumerate(QS, 1)}


# Segment rows never reach the candidates (income-statement tables only, the
# first matching row per table: test_sixk_results), so they are not modelled
# in the case where a quarter's own total is missing.
@pytest.mark.parametrize("drop_q4,segments", [(False, False), (True, False), (False, True)])
def test_no_wrong_year_is_accepted(drop_q4, segments):
    rng = random.Random(1)
    wrong = right = 0
    for _ in range(2000):
        cands, annual, truth = _trial(rng, drop_q4, segments)
        got = prove_year(cands, annual)
        if got is None:
            continue
        if all(abs(got[d] - truth[d]) <= 0.003 * annual or abs(got[d] - truth[d]) <= 0.03 * truth[d] for d in QS):
            right += 1
        else:
            wrong += 1
    assert wrong == 0, f"{wrong} wrong years accepted ({right} right)"
    if not drop_q4 and not segments:
        assert right > 1500  # the plain case is proven, not just refused
