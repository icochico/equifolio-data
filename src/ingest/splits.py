"""Stock splits, from the filings that declare them.

A split does not change what a company earned, but it changes the number the
company reports it over. ServiceNow's quarter to September 2025 was filed as
$2.40 of EPS on 209.5m diluted shares; after its 5-for-1 split in December
2025, the same company reports $0.29 on 1,034m. Charting the two side by side
draws a collapse in earnings that never happened.

Filings restate their own comparatives, so the history heals itself a year
later when each quarter reappears as the prior-year column of the next one.
Until then the only thing that puts the series on one basis is the split ratio,
and that is filed too: `StockholdersEquityNoteStockSplitConversionRatio1`, a
standard us-gaap tag, carries 5 for ServiceNow against 2025-12-05.

**Nothing is written on the strength of the tag alone.** The tag says what the
ratio was; the filed share counts say what actually happened to the
denominator, and only a ratio the two agree on is recorded. A filer tagging a
1-for-10 reverse split as "10" rather than "0.1" would otherwise have its
history adjusted the wrong way — a tenfold error dressed as a correction. Where
they disagree, the split is skipped and counted, not guessed: a ratio is turned
the right way up only where restated counts prove it (`corroborated`).

CLI:  python -m src.ingest.splits NOW AAPL
"""
from __future__ import annotations

import math
from pathlib import Path

SILVER_COLUMNS = ("symbol", "dt", "kind", "amount", "ingested_at")

#: us-gaap tags carrying a split ratio. The unsuffixed form is the older one;
#: filers use either.
SPLIT_TAGS = (
    "StockholdersEquityNoteStockSplitConversionRatio1",
    "StockholdersEquityNoteStockSplitConversionRatio",
)

#: Share-count tags whose movement corroborates a ratio.
_SHARE_TAGS = (
    "WeightedAverageNumberOfDilutedSharesOutstanding",
    "WeightedAverageNumberOfSharesOutstandingBasic",
    "CommonStockSharesOutstanding",
)

#: How far the filed share counts may sit from the tagged ratio and still be
#: taken to confirm it. Wide, because the counts either side of a split are
#: measured at different dates and the company issues and buys back shares in
#: between; narrow enough that 5 can never be confirmed by a 1-for-10.
_TOLERANCE = 0.25

#: A ratio outside this range is a tagging error, not a split.
_MIN_RATIO, _MAX_RATIO = 0.01, 100.0


def _points(cf: dict, tag: str) -> list[dict]:
    node = (cf.get("facts") or {}).get("us-gaap", {}).get(tag)
    if not node:
        return []
    return [p for unit in (node.get("units") or {}).values() for p in unit]


#: One split is often tagged against several dates — announcement, record and
#: effective — and Nvidia's 2021 4-for-1 appears against both 3 June and 19
#: July. Compounding those would adjust everything before them by sixteen.
#: Declarations of the same ratio within this window are one event, unless the
#: counts moved twice (`_events`).
SAME_EVENT_DAYS = 180


#: Two confirmed splits this close with nearly one ratio are one split. Nuwellis'
#: 1-for-35 is tagged 0.028 on 26 June 2024 and 0.029 on the 27th, and
#: Rockwell Medical's 1-for-11 as both 0.1 and 0.09 on one day.
ONE_SPLIT_DAYS = 60

#: How far either side of a split the share counts compared are filed.
SHARE_WINDOW_DAYS = 400

#: What a second look at the counts asks for (`_agree`): this many counts, each
#: filed before and again after, three in four of them moved by the ratio to
#: within 5%. A count filed twice moves by the split alone, whatever was issued.
_PROOFS, _EXACT = 2, 0.05


def _days(a: str, b: str) -> int:
    from datetime import date

    d = [date(int(x[0:4]), int(x[5:7]), int(x[8:10])) for x in (a, b)]
    return abs((d[0] - d[1]).days)


def declared_splits(cf: dict) -> list[tuple[str, float]]:
    """(effective date, ratio) for every split a companyfacts document declares.

    The ratio is "shares after, per share before": 5 for a 5-for-1. Dates are
    the tag's own `end`, which is the date the split applied. Repeat
    declarations of one event are collapsed to its latest date, which is the
    one the new share count actually starts from.
    """
    points = [p for tag in SPLIT_TAGS for p in _points(cf, tag)
              if p.get("end") and isinstance(p.get("val"), (int, float))
              and _MIN_RATIO <= float(p["val"]) <= _MAX_RATIO and float(p["val"]) != 1.0]
    # An instant is the effective date; a duration only repeats the ratio
    # against a period end. Energous' 1-for-30 of 7 August 2025 is also tagged
    # against the year to 31 December, and collapsed to that date the share
    # counts either side of it were all on the new basis. Durations date a
    # split only for a filer that never tags the instant.
    instants = [p for p in points if not p.get("start")]

    def restates_an_instant(p: dict) -> bool:
        # A duration repeating a split an instant already dates: it covers the
        # instant or begins within a year after it (the next year's notes).
        return any(_same_ratio(float(i["val"]), float(p["val"]))
                   and p["start"] <= i["end"] <= p["end"]
                   or (_same_ratio(float(i["val"]), float(p["val"])) and i["end"] < p["start"]
                       and _days(i["end"], p["start"]) <= SHARE_WINDOW_DAYS)
                   for i in instants)
    dated = instants + [p for p in points if p.get("start") and not restates_an_instant(p)]
    # Every ratio a date was declared with, in filing order: Energous tagged its
    # 1-for-20 as 20 in some filings and 0.05 in others. The counts decide
    # (`corroborated`); nothing here picks one.
    found: dict[str, list[float]] = {}
    for p in sorted(dated, key=lambda p: p.get("filed") or ""):
        ratios = found.setdefault(p["end"], [])
        if not any(_same_ratio(r, float(p["val"])) for r in ratios):
            ratios.append(float(p["val"]))

    runs: list[tuple[list[str], float]] = []
    for end in sorted(found):
        for ratio in found[end]:
            same = [dates for dates, r in runs
                    if _same_ratio(r, ratio) and _days(dates[-1], end) <= SAME_EVENT_DAYS]
            if same:
                same[-1].append(end)
            else:
                runs.append(([end], ratio))
    return [(end, ratio) for dates, ratio in runs
            for end in _events(cf, dates, ratio, [d for d in found if d not in dates])]


def _events(cf: dict, dates: list[str], ratio: float, others: list[str]) -> list[str]:
    """The splits a run of declarations of one ratio stands for: one, at its
    last date, or two where the counts moved twice.

    StoneX split 3-for-2 on 20 March 2026 and again on 17 July. Read as one
    event, its 1.5 was set against counts that had moved by 2.25, and refused.
    Of more than two dates, the first split's is the last one before the first
    filing whose counts had moved once."""
    if len(dates) == 1 or not _agree(_moves(cf, dates[0], dates[-1], others), ratio * ratio, ratio):
        return dates[-1:]
    if len(dates) == 2:
        first = dates[0]
    else:
        first = next((d for k, d in enumerate(dates[:-1])
                      if _agree(_moves(cf, dates[0], d, others + dates[k + 1:]), ratio, ratio)), dates[-1])
    return [first, dates[-1]] if _days(first, dates[-1]) > ONE_SPLIT_DAYS else dates[-1:]


def _moves(cf: dict, first: str, last: str, others: list[str]) -> list[float]:
    """What each share count filed before `first` and again from `last` on moved
    by, as last refiled before any of the `others`: their dates are other
    splits, and a count that crossed one says nothing about this."""
    out = []
    for by_filing in _counts_by_filing(cf):
        old = [f for f in by_filing if f < first and _days(f, first) <= SHARE_WINDOW_DAYS]
        if not old:
            continue
        new = [f for f in by_filing if f >= last and _days(f, last) <= SHARE_WINDOW_DAYS
               and not any(max(old) < d <= f for d in others)]
        if new:
            out.append(by_filing[max(new)] / by_filing[max(old)])
    return out


def _agree(moves: list[float], expected: float, *ratios: float) -> bool:
    """Whether the counts prove a move of `expected`, with each of `ratios` in it:
    a small ratio's own move must stand clear of the tolerance."""
    if len(moves) < _PROOFS:
        return False
    within = min([math.log(1 + _EXACT)] + [abs(math.log(r)) / 4 for r in ratios])
    hits = sum(abs(math.log(m / expected)) <= within for m in moves)
    return hits * 4 >= len(moves) * 3


def _by_product(cf: dict, declared: list[tuple[str, float]], known: set[int],
                provable: set[int]) -> set[int]:
    """The `provable` declared splits (by index) proved together with those
    already `known`: a count refiled across several moved by their product.

    Filed between StoneX's two splits, a quarter moved by 1.5; filed after
    both, by 2.25, which is the second one's proof once the first is known. Two
    that no filing separates are proved at once, by their product. The counts
    that crossed the fewest unproved splits speak first, and a split those
    contradict is out. Two proved at once must be the only ones declared
    around: a stray ratio could make up the product."""
    groups: dict[tuple[int, ...], list[float]] = {}
    for by_filing in _counts_by_filing(cf):
        spans: dict[tuple[int, ...], float] = {}
        for date, _ in declared:
            old = [f for f in by_filing if f < date and _days(f, date) <= SHARE_WINDOW_DAYS]
            for f in sorted(by_filing):
                if old and f >= date and _days(f, date) <= SHARE_WINDOW_DAYS:
                    crossed = tuple(k for k, (d, _) in enumerate(declared) if max(old) < d <= f)
                    spans[crossed] = by_filing[f] / by_filing[max(old)]
        for crossed, moved in spans.items():
            groups.setdefault(crossed, []).append(moved)
    # Dates this close are one split declared two ways (Energous' 20 and 0.05).
    apart = {s: m for s, m in groups.items() if len(m) >= _PROOFS and all(
        _days(declared[a][0], declared[b][0]) > ONE_SPLIT_DAYS for a in s for b in s if a < b)}
    proved, refuted = set(known), set(range(len(declared))) - known - provable

    def alone(new: set[int], crossed: tuple[int, ...]) -> bool:
        return len(new) == 1 or not any(
            _days(d, declared[k][0]) <= SHARE_WINDOW_DAYS
            for j, (d, _) in enumerate(declared) if j not in crossed and j not in proved for k in new)
    while True:
        waiting = [(len(set(s) - proved), s) for s in apart if set(s) - proved and not set(s) & refuted]
        for _, crossed in sorted(waiting):
            new = set(crossed) - proved
            product = math.prod(declared[k][1] for k in crossed)
            # Counts that stand still prove nothing: a 1-for-20 and a stray 20
            # make one between them.
            if abs(math.log(product)) > math.log(1.2) and alone(new, crossed) and _agree(
                    apart[crossed], product, *(declared[k][1] for k in new)):
                proved |= new
                break
            if len(new) == 1:
                refuted |= new
                break
        else:
            return proved - known


def _upright(ratio: float) -> float:
    """The split a ratio tagged upside down stands for: 0.2 is 5-for-1. Tagged
    as a rounded fraction, the whole or half number it rounds: 0.33 is 3."""
    turned = 1 / ratio
    near = round(turned * 2) / 2
    return near if ratio < 1 and _same_ratio(near, turned) else turned


def _moved_the_other_way(cf: dict, date: str, turned: float) -> bool:
    """Whether the counts either side of `date` prove a split tagged upside down
    where no count was filed on both: until its next 10-K, Carvana had refiled
    nothing from before its 5-for-1, and its counts stood 5.3 times higher.

    Only a forward split of 2 or more. Tagged 0.2, a true 1-for-5 cuts the count
    to a fifth, and only 25 times the shares issued around it would look like
    this. A count that fell has other causes than a reverse split."""
    observed = share_ratio(cf, date)
    return turned >= 2 and observed is not None and abs(observed - turned) <= 0.1 * turned


def _same_ratio(a: float, b: float) -> bool:
    """One ratio rounded two ways: Aviat's 1-for-12 is tagged 0.0833 and
    0.083333 on the same date, and two splits would adjust it 144-fold."""
    return abs(a - b) <= 0.02 * max(abs(a), abs(b))


def share_ratio(cf: dict, date: str) -> float | None:
    """How the filed share count actually moved across `date`.

    The median count reported for periods ending after the date over the median
    reported before it. Medians rather than the nearest two figures, because a
    single quarter's count can move on an issuance and one outlier either side
    would speak louder than the split.
    """
    before: list[float] = []
    after: list[float] = []
    for tag in _SHARE_TAGS:
        for p in _points(cf, tag):
            end, val = p.get("end"), p.get("val")
            if not end or not isinstance(val, (int, float)) or val <= 0:
                continue
            # Only figures filed after the split can be on the new basis, so a
            # pre-split period restated later lands in `after` — which is what
            # the comparison needs: the basis, not the period.
            filed = p.get("filed") or ""
            # And only figures filed near the split. A company that has split
            # before has a third basis further back: NVIDIA's counts from
            # before its 2021 4-for-1 pulled the "before" median of its 2024
            # 10-for-1 down to 608m, the observed ratio came out at 40, and the
            # split was refused — leaving every pre-2024 per-share figure ten
            # times too large.
            if not filed or _days(filed, date) > SHARE_WINDOW_DAYS:
                continue
            (after if filed >= date else before).append(float(val))
    if not before or not after:
        return None

    def median(xs: list[float]) -> float:
        s = sorted(xs)
        mid = len(s) // 2
        return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2

    b = median(before)
    return median(after) / b if b else None


def restated_ratio(cf: dict, date: str) -> float | None:
    """The same period's share count as restated after `date` over as first filed
    before it: the split itself, whatever the company issued around it.

    Filings restate their comparatives onto the new basis, so a quarter filed
    before the split and again a year later in the next 10-Q's prior-year
    column moved by exactly the ratio. Energous tripled its share count around
    its 1-for-30, and counts either side of the date (`share_ratio`) could not
    say so; its June 2025 quarter, 35.6m as filed and 1.19m restated, could.
    """
    periods: dict[tuple, tuple[list[float], list[tuple[str, float]]]] = {}
    for tag in _SHARE_TAGS:
        for p in _points(cf, tag):
            end, val, filed = p.get("end"), p.get("val"), p.get("filed") or ""
            if not end or end > date or not filed or not isinstance(val, (int, float)) \
                    or val <= 0 or _days(filed, date) > SHARE_WINDOW_DAYS:
                continue
            before, after = periods.setdefault((tag, p.get("start"), end), ([], []))
            if filed >= date:
                after.append((filed, float(val)))
            else:
                before.append(float(val))

    def median(xs: list[float]) -> float:
        s = sorted(xs)
        mid = len(s) // 2
        return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2

    ratios = []
    for before, after in periods.values():
        if not before or not after:
            continue
        # The latest restatement speaks for the period: ICE's first 10-Q after
        # its 5-for-1 still carried 2015 on the old basis, its next 10-K did not.
        last = max(f for f, _ in after)
        ratio = median([v for f, v in after if f == last]) / median(before)
        # Only a period that moved is evidence. One not yet restated says
        # nothing about the ratio, and if none moved the counts either side
        # decide (`share_ratio`).
        if abs(ratio - 1) > _TOLERANCE:
            ratios.append(ratio)
    return median(ratios) if ratios else None


def _counts_by_filing(cf: dict) -> list[dict[str, float]]:
    """Each share count the company filed, as {filing date: value}."""
    counts: dict[tuple, dict[str, float]] = {}
    for tag in _SHARE_TAGS:
        for p in _points(cf, tag):
            if (p.get("end") and p.get("filed") and isinstance(p.get("val"), (int, float))
                    and p["val"] > 0):
                key = (tag, p.get("start"), p["end"])
                counts.setdefault(key, {})[p["filed"]] = float(p["val"])
    return list(counts.values())


def _moved_once(cf: dict, first: str, last: str, ratio: float) -> bool:
    """Whether the counts filed before `first` and again from `last` on moved by
    `ratio` once rather than twice. False when none was filed on both sides."""
    moves = []
    for by_filing in _counts_by_filing(cf):
        old = [f for f in by_filing if f < first and _days(f, first) <= SHARE_WINDOW_DAYS]
        new = [f for f in by_filing if f >= last and _days(f, last) <= SHARE_WINDOW_DAYS]
        if old and new:
            moves.append(math.log(by_filing[min(new)] / by_filing[max(old)]))
    if not moves:
        return False
    moved, step = sorted(moves)[len(moves) // 2], math.log(ratio)
    return abs(moved - step) < abs(moved - 2 * step)


def _each_once(cf: dict, confirmed: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """`confirmed` without one split recorded at two dates months apart.

    Forum Energy's 1-for-20 is tagged on the day it was approved, 12 May 2020,
    and the day it was made, 9 November. Both are confirmed, by the same move.
    The later date stands, unless a filing had restated before it."""
    out: list[tuple[str, float]] = []
    for date, ratio in confirmed:
        if out and abs(out[-1][1] - ratio) <= 0.15 * max(out[-1][1], ratio):
            first = out[-1][0]
            if _days(first, date) <= SHARE_WINDOW_DAYS and _moved_once(cf, first, date, ratio):
                restated = _first_restated(cf, date, ratio) or date
                out[-1] = (max(first, min(date, restated)), out[-1][1])
                continue
        out.append((date, ratio))
    return out


def _first_restated(cf: dict, date: str, ratio: float) -> str | None:
    """When the first filing came that gives most of the share counts it repeats
    from earlier filings multiplied by `ratio`, within a year or so of `date`.

    A split tagged only against periods is dated by the last of them, and every
    figure filed on the new basis since then would be adjusted again."""
    if abs(ratio - 1) <= 0.2:
        return None  # "restated" and "repeated" look the same
    votes: dict[str, list[bool]] = {}
    for by_filing in _counts_by_filing(cf):
        filed = sorted(by_filing)
        for old, new in zip(filed, filed[1:], strict=False):
            if _days(new, date) <= SHARE_WINDOW_DAYS:
                votes.setdefault(new, []).append(abs(by_filing[new] / by_filing[old] / ratio - 1) <= 0.1)
    return min((f for f, moved in votes.items() if sum(moved) * 2 > len(moved)), default=None)


def corroborated(cf: dict, notes: list[dict] | None = None
                 ) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
    """(confirmed, rejected) splits — those the filed share counts agree with:
    a restated period where there is one, else the counts either side.

    What those refuse gets a stricter second look, at counts filed both before
    and after only: against the product of the splits they crossed
    (`_by_product`), then, for a ratio with no other declared near it, the
    other way up. Carvana's 5-for-1 of May 2026 is tagged 0.2.

    `notes`, when given, takes {dt, ratio, tagged_dt, tagged, rule} for each
    confirmed declaration, `rule` being counts, product or inverse
    (scripts/list_new_splits.py)."""
    confirmed: list[tuple[str, float]] = []
    # Days, not reporting periods. Tonix's second 1-for-10 of 2019 is tagged 29
    # October to 1 November; a filing that restated by ten in March did so for
    # the split before.
    instants = {p["end"] for tag in SPLIT_TAGS for p in _points(cf, tag)
                if p.get("end") and (not p.get("start") or _days(p["start"], p["end"]) <= 31)}

    def confirm(tagged_dt: str, tagged: float, ratio: float, observed: float, rule: str) -> None:
        date = tagged_dt
        if date not in instants:
            date = _first_restated(cf, date, ratio) or date
        elif rule == "inverse":  # on its own, so an earlier restatement is its own
            date = min(date, _first_restated(cf, date, ratio) or date)
        date = effective_date(cf, date, ratio)
        # One split rounded two ways, or tagged against several periods and
        # restated by one filing (Nektar's 1-for-15 of June 2025, in the
        # notes of three): recorded once, at the ratio nearer the counts.
        twin = next((k for k, (d, r) in enumerate(confirmed)
                     if _days(d, date) <= ONE_SPLIT_DAYS and abs(r - ratio) <= 0.15 * max(r, ratio)), None)
        if twin is None:
            confirmed.append((date, ratio))
        elif abs(math.log(observed / ratio)) < abs(math.log(observed / confirmed[twin][1])):
            confirmed[twin] = (confirmed[twin][0], ratio)
        if notes is not None:
            notes.append({"dt": date, "ratio": ratio, "tagged_dt": tagged_dt, "tagged": tagged,
                          "rule": rule})

    declared = [(d, r) for d, r in declared_splits(cf) if r > 0]
    known: set[int] = set()
    for k, (date, ratio) in enumerate(declared):
        observed = restated_ratio(cf, date)
        if observed is None:
            observed = share_ratio(cf, date)
        if observed is None:
            continue
        # Compared as a proportion, so a 5 confirmed by a 4.6 passes and a 5
        # "confirmed" by a 0.2 does not.
        off = abs(observed - ratio) / ratio
        # And nearer the ratio than no split at all: counts that never moved are
        # within a quarter of any ratio from 0.8 to 1.33.
        if off <= _TOLERANCE and abs(math.log(observed / ratio)) < abs(math.log(observed)):
            confirm(date, ratio, ratio, observed, "counts")
            known.add(k)
    if len(known) < len(declared):
        # Only a split dated to the day, and far enough from 1 that a restated
        # count cannot be taken for a repeated one (`_first_restated`).
        clear = {k for k, (_, r) in enumerate(declared) if abs(r - 1) > 0.2}
        dated = {k for k in clear if declared[k][0] in instants}
        for k in sorted(_by_product(cf, declared, known, dated)):
            date, ratio = declared[k]
            confirm(date, ratio, ratio, ratio, "product")
            known.add(k)
        for k, (date, ratio) in enumerate(declared):
            # Twice the window: a count compared reaches that far from the date,
            # and another split must be as far from the count.
            if k in known or k not in clear or any(j != k and _days(date, d) <= 2 * SHARE_WINDOW_DAYS
                                                   for j, (d, _) in enumerate(declared)):
                continue
            turned = _upright(ratio)
            moves = _moves(cf, date, date, [])
            if _agree(moves, turned, turned) or not moves and _moved_the_other_way(cf, date, turned):
                confirm(date, ratio, turned, turned, "inverse")
                known.add(k)
    rejected = [s for k, s in enumerate(declared) if k not in known]
    return _each_once(cf, sorted(confirmed)), rejected


#: How long after its tagged date a cover still on the old basis can move a
#: split: approval to distribution is weeks (Monster 3, Cintas about 18).
EFFECTIVE_WITHIN_DAYS = 120


def effective_date(cf: dict, date: str, ratio: float) -> str:
    """`date`, or the day after the last filing that proves the split had not
    yet happened: its own cover count, dated on or after `date`, still on the
    old basis.

    A split can be tagged against the day the board approved it. Monster's
    2-for-1 of 2026 is tagged 8 July, but its 10-Q of 7 August counts 979.5m
    shares on its cover at 31 July, as before; only November's counts 1,957.5m.
    Dated 8 July, that August 10-Q read as filed after the split on the old
    basis, and its share counts were doubled. A cover dated before `date`
    (CrowdStrike filed the day after its split, its cover a week earlier) says
    nothing either way.
    """
    from datetime import date as day
    from datetime import timedelta

    node = (cf.get("facts") or {}).get("dei", {}).get("EntityCommonStockSharesOutstanding") or {}
    covers: dict[str, list] = {}  # filing -> [filed, latest end, total]; classes are summed
    for p in (node.get("units") or {}).get("shares", []):
        end, val, filed = p.get("end"), p.get("val"), p.get("filed")
        if not end or not filed or not isinstance(val, (int, float)) or val <= 0:
            continue
        c = covers.setdefault(p.get("accn") or filed, [filed, end, 0.0])
        if end > c[1]:
            c[1], c[2] = end, 0.0
        if end == c[1]:
            c[2] += float(val)
    # The old basis: the last cover filed before `date`. One dated before it
    # but filed after can already be restated: Netflix's 10-Q of 17 July 2015
    # gave 426m shares at 30 June, after its 7-for-1 of 14 July.
    before = [c for c in covers.values() if c[0] < date]
    # Forward splits of at least 3-for-2 only. A reverse split is mostly
    # effective on its tagged date, and the filers that make one issue heavily:
    # QXO's 1-for-8 came with $4bn of new stock, and its cover counts say
    # nothing about the basis. Under 1.5 (BorgWarner's 1.13, a spin-off
    # adjustment) the counts cannot tell the bases apart.
    if not before or ratio < 1.5:
        return date
    base = max(before, key=lambda c: c[0])[2]
    last_old, first_new = "", ""
    for filed, end, total in covers.values():
        if end < date:
            continue
        # Nearer the old count than the old count times the ratio, on a log
        # scale: no split yet. Only a cover soon after `date` can say so.
        moved = math.log(total / base)
        if abs(moved) < abs(moved - math.log(ratio)):
            if _days(date, end) <= EFFECTIVE_WITHIN_DAYS and filed > last_old:
                last_old = filed
        elif _days(date, end) <= SHARE_WINDOW_DAYS and (not first_new or filed < first_new):
            # Near the split: Old Dominion's covers after its 2024 2-for-1 sit
            # on yet another basis.
            first_new = filed
    # And a later cover must show the new count. Old Dominion's 3-for-2 of
    # March 2020 is tagged against 31 December, its covers either side all
    # already split: without a cover on the new basis, the old one is no proof.
    if not last_old or not first_new or first_new <= last_old:
        return date
    return (day.fromisoformat(last_old) + timedelta(days=1)).isoformat()


def rows_for(symbol: str, cf: dict, fetched_at: str) -> list[dict]:
    confirmed, _ = corroborated(cf)
    return [
        {"symbol": symbol, "dt": date, "kind": "split", "amount": ratio,
         "ingested_at": fetched_at}
        for date, ratio in confirmed
    ]


def ingest_splits(symbols: dict[str, int] | None = None, as_of: str | None = None,
                  data_dir: str | None = None) -> int:  # pragma: no cover - network
    """Read every filer's splits out of the bulk companyfacts archive.

    One pass over the archive the fundamentals ingest already downloads, rather
    than a request per company.
    """
    import os
    from datetime import UTC, datetime

    import polars as pl

    from src.ingest.edgar import bulk_companyfacts

    as_of = as_of or datetime.now(UTC).date().isoformat()
    ts = datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))

    if symbols is None:
        from src.ingest.symbols import fetch_symbols

        symbols = {r["ticker"].upper(): int(r["cik"])
                   for r in fetch_symbols() if r.get("ticker") and r.get("cik")}

    fetch = bulk_companyfacts(data_dir=data_dir)
    rows: list[dict] = []
    rejected = 0
    for ticker, cik in sorted(symbols.items()):
        try:
            cf = fetch(cik)
        except Exception:  # noqa: BLE001 - a filer the archive does not carry
            continue
        ok, bad = corroborated(cf)
        rejected += len(bad)
        rows.extend(
            {"symbol": ticker, "dt": date, "kind": "split", "amount": ratio, "ingested_at": ts}
            for date, ratio in ok
        )

    out = root / "silver" / "corporate_actions" / f"dt={as_of}"
    out.mkdir(parents=True, exist_ok=True)
    schema = {"symbol": pl.Utf8, "dt": pl.Utf8, "kind": pl.Utf8, "amount": pl.Float64,
              "ingested_at": pl.Utf8}
    pl.DataFrame(rows, schema=schema).write_parquet(out / "data.parquet")
    if rejected:
        print(f"[splits] {rejected} declared split(s) skipped: the filed share counts "
              f"do not corroborate the tagged ratio", flush=True)
    return len(rows)


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import sys

    from src.ingest.symbols import fetch_symbols

    wanted = {s.upper() for s in sys.argv[1:]}
    all_syms = {r["ticker"].upper(): int(r["cik"])
                for r in fetch_symbols() if r.get("ticker") and r.get("cik")}
    picked = {k: v for k, v in all_syms.items() if not wanted or k in wanted}
    print(f"companies: {len(picked)}")
    print(f"rows -> silver: {ingest_splits(picked)}")
