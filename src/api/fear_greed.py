"""A per-stock Fear & Greed score, composed from the sentiment components.

CNN's index is market-wide: seven indicators, four of which (breadth, junk-bond
spreads, safe-haven demand, VIX) have no single-stock meaning at all. This is a
translation rather than a copy, and it keeps the part that makes CNN's index
work — every indicator is scored by how far it sits from ITS OWN recent normal,
not against a fixed threshold. NVDA at 40% annualised volatility is unremarkable;
KO at 40% would be a panic. A shared cutoff would call one of them wrong.

Two honest limits, both surfaced rather than smoothed over:

* Components are scored by percentile against the symbol's own trailing window,
  so a symbol with little history gets few components and says so.
* The options components (put/call, IV skew) began accumulating the day capture
  started and cannot be backfilled, so historical scores are price-only, and the
  capture ended on 18 November 2026, so current scores are price-only too. The
  breakdown names which components were present for each score.

Nothing here is redistributable: every input derives from vendor EOD bars or
Cboe's delayed feed.
"""
from __future__ import annotations

from dataclasses import dataclass, field

#: The label bands, matching the vocabulary people already read on CNN's dial.
BANDS = (
    (25, "Extreme Fear"),
    (45, "Fear"),
    (56, "Neutral"),
    (76, "Greed"),
    (101, "Extreme Greed"),
)

#: Minimum observations before a percentile means anything. Below this the
#: component is dropped rather than scored against three data points.
MIN_HISTORY = 30

#: Sessions a component's last reading may be behind the newest row and still
#: count as current: a missed run or two, not a feed that has ended.
MAX_SESSIONS_BEHIND = 5

#: Each component: the field it reads, whether a HIGH raw value means greed, and
#: its weight. Weights are equal within a family — the honest default when there
#: is no evidence that one indicator predicts better than another, and inventing
#: a hierarchy would dress up a guess as a model.
@dataclass(frozen=True)
class Component:
    key: str
    label: str
    #: True when a higher raw value means greed (RSI), False when it means fear
    #: (put/call ratio, volatility, IV skew).
    high_is_greed: bool
    family: str
    weight: float = 1.0


COMPONENTS: tuple[Component, ...] = (
    # --- price behaviour: recomputable years back ---------------------------
    Component("rsi_14", "Momentum (RSI)", True, "price"),
    Component("price_vs_sma_200", "Price vs 200-day average", True, "price"),
    Component("pct_off_52w_high", "Position in 52-week range", True, "price"),
    Component("return_1m", "One-month return", True, "price"),
    # Rising volatility is the per-stock analogue of a rising VIX: the market
    # paying more for uncertainty about THIS company.
    Component("volatility_30d", "Volatility (30-day)", False, "price"),
    # --- options positioning: no history before capture began ---------------
    Component("put_call_oi", "Put/call open interest", False, "options"),
    # Put IV above call IV is the market paying up for downside protection.
    Component("iv_skew", "Options skew", False, "options"),
)


@dataclass
class ComponentScore:
    key: str
    label: str
    family: str
    #: The raw measurement, in its own units.
    raw: float
    #: 0-100, where 0 is extreme fear and 100 extreme greed.
    score: float
    #: How many past observations the percentile was taken against.
    observations: int


@dataclass
class FearGreed:
    score: float | None
    label: str
    components: list[ComponentScore] = field(default_factory=list)
    #: Families that produced nothing, and why — so an absent input is visible
    #: rather than silently reducing the average.
    missing: list[str] = field(default_factory=list)
    #: 0-100. Scales with how many components were available, because a score
    #: from two inputs is not the same claim as a score from seven.
    confidence: float = 0.0


def label_for(score: float) -> str:
    """The band a score falls in. Pure."""
    for upper, name in BANDS:
        if score < upper:
            return name
    return BANDS[-1][1]


def percentile_of(value: float, history: list[float]) -> float:
    """Where `value` sits in `history`, as 0-100. Pure.

    The fraction of past observations at or below it — CNN's "how far from its
    own normal" expressed the simplest defensible way. A flat history (every
    observation identical) returns the midpoint rather than 0 or 100: an
    unchanging series carries no signal in either direction.
    """
    if not history:
        return 50.0
    below = sum(1 for h in history if h <= value)
    if below in (0, len(history)) and len(set(history)) == 1:
        return 50.0
    return 100.0 * below / len(history)


def score_component(comp: Component, value: float, history: list[float],
                    min_history: int = MIN_HISTORY) -> ComponentScore | None:
    """One component's 0-100 score, or None when there is too little history.

    Dropping a thin component is deliberate. Scoring a percentile against three
    observations produces a number that looks exactly like a real one, and a
    gauge cannot show the difference.
    """
    if value is None or len(history) < min_history:
        return None
    pct = percentile_of(value, history)
    return ComponentScore(
        key=comp.key,
        label=comp.label,
        family=comp.family,
        raw=round(value, 4),
        # A fear-direction component is inverted: being in the 90th percentile
        # of put/call ratios is extreme FEAR, not extreme greed.
        score=round(pct if comp.high_is_greed else 100.0 - pct, 1),
        observations=len(history),
    )


def compose(series: list[dict], components: tuple[Component, ...] = COMPONENTS) -> FearGreed:
    """Score the most recent observation of each component against its own past.

    `series` is oldest-first, one dict per date, keys matching component ids.
    Each component is scored independently against its own history, so a metric
    that starts late simply joins late instead of dragging the composite toward
    a midpoint it never measured.
    """
    if not series:
        return FearGreed(score=None, label="Unavailable", missing=["no data"])

    scored: list[ComponentScore] = []
    missing: list[str] = []
    for comp in components:
        values = [row.get(comp.key) for row in series]
        observed = [v for v in values if v is not None]
        if not observed:
            missing.append(comp.label)
            continue
        last = max(i for i, v in enumerate(values) if v is not None)
        if len(series) - 1 - last > MAX_SESSIONS_BEHIND:
            missing.append(f"{comp.label} (last reading {series[last].get('dt')})")
            continue
        latest = observed[-1]
        # History EXCLUDES the point being scored, or every value would sit at
        # or below itself and the newest observation could never read as extreme.
        result = score_component(comp, latest, observed[:-1])
        if result is None:
            missing.append(f"{comp.label} (only {len(observed)} observations)")
            continue
        scored.append(result)

    if not scored:
        return FearGreed(score=None, label="Unavailable", missing=missing)

    total_weight = sum(_weight_of(s, components) for s in scored)
    score = sum(s.score * _weight_of(s, components) for s in scored) / total_weight

    # Confidence is the share of components that reported, not a restatement of
    # the score. Seven of seven is a reading; two of seven is an indication.
    confidence = round(100.0 * len(scored) / len(components), 1)
    return FearGreed(
        score=round(score, 1),
        label=label_for(score),
        components=scored,
        missing=missing,
        confidence=confidence,
    )


def _weight_of(s: ComponentScore, components: tuple[Component, ...]) -> float:
    for c in components:
        if c.key == s.key:
            return c.weight
    return 1.0


def history_scores(series: list[dict], window: int = 252,
                   components: tuple[Component, ...] = COMPONENTS) -> list[dict]:
    """A score for each date, using only what was known on that date.

    Point-in-time by construction: the percentile for a given day is taken
    against the `window` days before it and nothing after, so a score shown for
    last month is the score that would have been shown last month. A gauge whose
    history silently re-rates itself with hindsight is worse than no history.
    """
    out: list[dict] = []
    for i in range(len(series)):
        past = series[max(0, i - window):i + 1]
        if len(past) < MIN_HISTORY + 1:
            continue
        fg = compose(past, components)
        if fg.score is not None:
            out.append({"dt": series[i].get("dt"), "score": fg.score, "label": fg.label})
    return out
