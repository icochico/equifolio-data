"""Companies that do the same thing, read from what they say they do.

Peers used to come from the SEC's SIC code alone, and a code describes the
filer as it registered, not the business it runs. SpaceX files under 7370
(computer programming and data processing), so its peers were Taboola, Meta
and Alphabet, and Rocket Lab — 3760, guided missiles and space vehicles —
could never appear. The business description each company files (Item 1 of
the 10-K, or its prospectus summary) says "launch services", "spacecraft",
"satellite broadband" in its own words; two companies that use the same
unusual words are in the same business whatever their codes say.

Similarity is TF-IDF cosine over each description's words and word pairs:
common words weigh nothing, words most filings use are dropped, and a phrase
only a handful of companies share weighs most. Pure numpy-free Python over an
inverted index — 6,500 documents of ~1,300 characters take seconds, and there
is no model, vendor or cost per symbol. Anyone holding the same filings gets
the same list.
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict

from src.ingest import sic_overrides

#: Words that carry no business meaning in a filing's opening section.
STOP = frozenset("""
a about above across after again against all also among an and any are as at be because
been before being below between both but by can could did do does doing down during each
few for from further had has have having here how i if in into is it its itself just more
most no nor not of off on once only or other our ours ourselves out over own same she should
so some such than that the their theirs them themselves then there these they this those
through to too under until up very was we were what when where which while who whom why will
with would you your us one two three first second new including include includes included
company companies inc corp corporation ltd llc plc co group holdings holding business
businesses operations operate operates operating provide provides provided providing
product products service services customers customer market markets industry industries
based well within year years fiscal annual report form item part section also may
approximately million billion percent us u.s united states global world worldwide leading
leader offer offers offering use used using through across various certain primarily
""".split())

_WORD = re.compile(r"[a-z][a-z-]{2,}")
#: Share of documents above which a term is too common to discriminate.
MAX_DF = 0.05
MIN_DF = 2
TOP_K = 25
MIN_SIMILARITY = 0.05


def terms(text: str) -> list[str]:
    """Words and adjacent word pairs, stop words removed."""
    words = [w.strip("-") for w in _WORD.findall(text.lower())]
    words = [w for w in words if w and w not in STOP]
    return words + [f"{a} {b}" for a, b in zip(words, words[1:], strict=False)]


_ITEM_HEADING = re.compile(r"\bItem\s*\d+[A-C]?\s*\.", re.I)
#: Fewer distinct terms than this and a description says too little to match
#: on: AT&T's opening is its incorporation and address, one word once cleaned.
MIN_TERMS = 25


def usable(text: str, min_terms: int = MIN_TERMS) -> bool:
    """Whether a stored description describes a business. A table of contents
    (FedEx's and Clorox's extraction caught one) matched every other filer
    whose extraction had failed the same way, at 0.85 and above."""
    if len(_ITEM_HEADING.findall(text)) >= 4:
        return False
    return len(set(terms(clean(text)))) >= min_terms


def document_frequencies(docs: dict[str, str],
                         min_terms: int = MIN_TERMS) -> tuple[dict[str, int], int]:
    """How many usable descriptions each term appears in, and how many are usable."""
    df: Counter = Counter()
    n = 0
    for text in docs.values():
        if usable(text, min_terms):
            n += 1
            df.update(set(terms(clean(text))))
    return dict(df), n


def _unit_vector(counts: Counter, df: dict[str, int], n: int) -> dict[str, float]:
    """One description's unit-length TF-IDF vector, sublinear term frequency,
    over the terms common enough to match (MIN_DF) and rare enough to
    discriminate (MAX_DF). Shared by `vectors` and `pair_similarity`, so a pair
    scores the same either way."""
    top = max(MIN_DF, MAX_DF * n)
    v = {t: (1 + math.log(f)) * math.log(n / df[t])
         for t, f in counts.items() if MIN_DF <= df.get(t, 0) <= top}
    norm = math.sqrt(sum(x * x for x in v.values()))
    return {t: x / norm for t, x in v.items()} if norm else {}


def vectors(docs: dict[str, str], min_terms: int = MIN_TERMS) -> dict[str, dict[str, float]]:
    """Unit-length TF-IDF vectors, sublinear term frequency. Descriptions that
    are not `usable` get none, and so no matches."""
    docs = {k: v for k, v in docs.items() if usable(v, min_terms)}
    df, n = document_frequencies(docs, min_terms)
    return {k: _unit_vector(Counter(terms(clean(v))), df, n) for k, v in docs.items()}


def pair_similarity(doc_a: str, doc_b: str, df: dict[str, int], n_docs: int,
                    min_terms: int = MIN_TERMS) -> float | None:
    """Cosine of two descriptions under the stored document frequencies
    (`document_frequencies`, persisted by `build` as description_terms), equal
    to what `similar(vectors(...))` reports for the pair. None when either
    description is not `usable`."""
    if not (usable(doc_a, min_terms) and usable(doc_b, min_terms)):
        return None
    va = _unit_vector(Counter(terms(clean(doc_a))), df, n_docs)
    vb = _unit_vector(Counter(terms(clean(doc_b))), df, n_docs)
    return sum(x * vb.get(t, 0.0) for t, x in va.items())


def similar(vecs: dict[str, dict[str, float]], k: int = TOP_K,
            floor: float = MIN_SIMILARITY) -> dict[str, list[tuple[str, float]]]:
    """For each document, its `k` nearest others by cosine, above `floor`."""
    index: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for key, v in vecs.items():
        for t, x in v.items():
            index[t].append((key, x))
    out: dict[str, list[tuple[str, float]]] = {}
    for key, v in vecs.items():
        acc: dict[str, float] = defaultdict(float)
        for t, x in v.items():
            for other, y in index[t]:
                if other != key:
                    acc[other] += x * y
        best = sorted(((o, s) for o, s in acc.items() if s >= floor), key=lambda p: -p[1])[:k]
        out[key] = best
    return out


#: Sentences that are about the filing, not the business. Microsoft's Item 1
#: opens with a forward-looking-statements notice, and every filer carrying the
#: same notice matched it — a bank, a tractor maker, a utility.
_BOILERPLATE = re.compile(
    r"forward[- ]looking|safe harbor|private securities litigation|cautionary|"
    r"annual report on form|this (?:annual )?report|form 10-k|incorporated by reference|"
    r"risk factors|actual results|"
    # Corporate particulars, not the business: AT&T's and FedEx's openings are
    # mostly these, and matched unrelated filers 85-90% on them alone.
    r"incorporated (?:in|under)|laws of the state|principal executive offices?|"
    r"telephone|website|web site|internet address|free of charge|"
    r"securities and exchange commission|sec filings|investor relations|"
    r"(?:is|are) available (?:on|at|through)|"
    # Extraction that landed on the wrong section: PulteGroup's stored
    # "description" is its Part III proxy cross-reference, Public Storage's a
    # forward-looking notice in other words.
    r"proxy statement|annual meeting|board of directors|management[’']s beliefs|"
    r"guarantees of future performance|\bexpects\b|\banticipates\b|\bbelieves\b",
    re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def clean(text: str) -> str:
    """The description without sentences about the filing itself."""
    return " ".join(s for s in _SENTENCE.split(text) if not _BOILERPLATE.search(s))


#: How similar a description must be to count as the same business (STRONG),
#: to be listed when the description leads (LISTED), and to be decisive (DECISIVE).
STRONG = 0.08
LISTED = 0.06
DECISIVE = 0.12
#: A match many times larger or smaller is not evidence about the code: NVIDIA's
#: strongest description matches are AI-cloud operators at a hundredth of its
#: size, and they say nothing about whether 3674 describes it.
SIZE_RATIO = 50
#: Codes a filer lands in when nothing else fits — software and data
#: processing, blank checks, consulting, non-operating establishments. SpaceX
#: registered under 7370; one decisive match is enough to overrule these.
CATCH_ALL = frozenset({"7370", "7372", "7374", "6770", "8742", "9995"})
CATCH_ALL_DECISIVE = 0.15
#: A description whose best match is below this says too little to match on,
#: and is re-read further into the business section (see `build`). About one
#: in thirteen; the median best match is 0.155.
WEAK_BEST_MATCH = 0.10
#: Below this many industry and business peers, the sector filler tops up.
MIN_REAL_PEERS = 5


def code_disagrees(own_sic: str, own_cap: float | None, biz_rows: list[dict]) -> bool:
    """Whether the filer's SIC code misdescribes its business.

    Deliberately conservative — a wrong override is worse than a wrong code:

    * No strong description match may share the filer's three-digit SIC
      group. Any one that does is evidence for the code: Gallagher's closest
      match is Brown & Brown (both 6411), Alaska Air's SkyWest (both 4512).
    * Decisive matches of comparable size must exist, and agree with each
      other: two sharing a two-digit major group, or — for a catch-all code
      like SpaceX's 7370 — one. AES's matches (a cement maker, an office REIT)
      agree with nothing and leave its code in place.
    """
    strong = [b for b in biz_rows if b["similarity"] >= STRONG]
    if not strong or len(own_sic) < 3:
        return False
    if any((b.get("sic") or "")[:3] == own_sic[:3] for b in strong):
        return False

    def comparable(b: dict) -> bool:
        cap = b.get("market_cap") or 0
        return bool(own_cap and cap) and max(cap, own_cap) / min(cap, own_cap) <= SIZE_RATIO

    decisive = [b for b in strong if b["similarity"] >= DECISIVE and comparable(b)]
    if own_sic in CATCH_ALL:
        # One match overrules a catch-all code, so it must be unmistakable:
        # SpaceX to Rocket Lab is 0.17; Synopsys to a chip-materials maker 0.13.
        return any(b["similarity"] >= CATCH_ALL_DECISIVE for b in decisive)
    # ...in a major group other than the filer's own: two utilities coded 4931
    # agreeing with each other say nothing against Duke Energy's 4911.
    if any((b.get("sic") or "")[:2] == own_sic[:2] for b in strong):
        return False
    groups = [(b.get("sic") or "")[:2] for b in decisive if b.get("sic")]
    return any(groups.count(g) >= 2 for g in set(groups))


def merge_peers(own_sic: str, sic_rows: list[dict], biz_rows: list[dict],
                limit: int, own_cap: float | None = None,
                named_rows: list[dict] | None = None) -> list[dict]:
    """One peer list from the SIC ranking and the business-description matches.

    `sic_rows` come ranked by the SIC query (industry, then sector filler);
    `biz_rows` carry `similarity`, ranked highest first; `named_rows` are the
    competitors the company's 10-K names (`named` 1) and those naming it (0),
    ranked. Each row gets a `basis`: "named", "business", "industry" or
    "sector".

    A competitor the filing names leads, whatever its code: management's own
    list under oath is the closest thing to a comparable set the filings
    hold. Viavi's (Keysight, NetScout, Coherent) replaced ten semiconductor
    makers its legacy 3674 code ranked by size. Only of comparable size
    (SIZE_RATIO): a $1bn biotech "competes" with Pfizer, which does not price
    like it.

    When the filer's code misdescribes its business (`code_disagrees`), the
    description leads. Otherwise the code is trusted: same-industry companies
    first, then description matches, which replace the sector filler that
    used to match on size across a whole sector.
    """
    own3 = own_sic[:3]

    def near(r: dict) -> bool:
        cap = r.get("market_cap") or 0
        return bool(own_cap and cap) and max(cap, own_cap) / min(cap, own_cap) <= SIZE_RATIO

    named = [dict(r, basis="named") for r in (named_rows or []) if near(r)]
    mismatch = code_disagrees(own_sic, own_cap, biz_rows)
    biz = [dict(b, basis="business") for b in biz_rows
           if b["similarity"] >= (LISTED if mismatch else STRONG)]
    industry = [dict(r, basis="industry") for r in sic_rows
                if own3 and (r.get("sic") or "")[:3] == own3]
    sector = [dict(r, basis="sector") for r in sic_rows
              if not (own3 and (r.get("sic") or "")[:3] == own3)]
    # A catch-all code says nothing about the business, so when the description
    # overrules it its same-code companies are not peers at all — SpaceX's
    # 7370 neighbours are Meta and Alphabet, which would otherwise fill the
    # slots after its space companies and set half the multiple.
    if mismatch and own_sic in CATCH_ALL:
        industry = []
    # The sector filler only tops up a thin list. With five real peers a
    # shorter list beats a padded one: Rocket Lab's tenth slot went to
    # BeiGene, a biotech that shares its broad "Manufacturing" sector.
    if len({r.get("cik") or r["symbol"] for r in named + biz + industry}) >= MIN_REAL_PEERS:
        sector = []
    if mismatch:
        order = biz + industry + sector
    else:
        # The code is right, but a code is a whole industry ordered by size:
        # Fluence's 3690 lists Spectrum Brands and Energizer (consumer
        # batteries) before Eos and Energy Vault (grid storage). Same-code
        # companies whose descriptions also match lead; then strong description
        # matches of comparable size under other codes (Clearway, SunEdison for
        # Fluence); then the rest of the code.
        # Under a catch-all code sharing the code is no evidence, so it cannot
        # promote anyone either.
        described = {} if own_sic in CATCH_ALL else \
            {b.get("cik") or b["symbol"]: b["similarity"] for b in biz}
        def ident(r: dict):
            return r.get("cik") or r["symbol"]

        both = sorted((r for r in industry if ident(r) in described),
                      key=lambda r: -described[ident(r)])
        rest = [r for r in industry if ident(r) not in described]

        def comparable(b: dict) -> bool:
            cap = b.get("market_cap") or 0
            return bool(own_cap and cap) and max(cap, own_cap) / min(cap, own_cap) <= SIZE_RATIO

        # Every strong match of comparable size, not only the decisive ones:
        # LightPath's code (3674) ranked solar makers by size ahead of Fabrinet
        # and Coherent, whose descriptions match its own at 0.10 and 0.08, and
        # they never reached the top ten. A same-code company whose description
        # does not match is only the same code.
        # Not from a catch-all or a commodity trust: a code that says nothing
        # about a business is no second opinion (CoreWeave matched CrowdStrike
        # on "cloud"; the gold trust JPMorgan is custodian for matched JPMorgan).
        alike = [b for b in biz if comparable(b)
                 and (b.get("sic") or "") not in CATCH_ALL | {"6221"}]
        if own_sic in CATCH_ALL:
            # Nor does sharing it rank a company ahead of one whose business
            # matches: SharonAI (7374, an AI cloud) listed TaskUs, LegalZoom
            # and Yext, its code's companies by size, before the AI-cloud
            # operators its description matches. Matches of comparable size
            # lead, the code's companies by size follow.
            order = alike + [b for b in biz if comparable(b)] + rest + biz + sector
        elif sic_overrides.is_category(own_sic):
            # A category was reviewed filer by filer (sic_overrides.yaml); a
            # description match is a score. Keel's (Bitfarms) 0.107 to argenx,
            # a biotech, came from both describing a redomiciliation, and it
            # ranked ahead of the other miners.
            order = both + rest + alike + biz + sector
        else:
            order = both + alike + rest + biz + sector
    out, seen = [], set()
    for r in named + order:
        key = r.get("cik") or r["symbol"]
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
        if len(out) == limit:
            break
    return out


def build(ch, as_of: str,
          data_dir: str | None = None) -> int:  # pragma: no cover - needs ClickHouse
    """Compute every company's description matches and load them.

    One description per issuer (the ticker with the largest market cap stands
    for its share classes); the matches are written under every ticker the
    issuer lists, so GOOG reads the same peers as GOOGL.
    """
    import os
    from datetime import UTC, datetime
    from pathlib import Path

    import polars as pl

    from src.load import clickhouse

    rows = ch.query(
        "SELECT n.cik, n.symbol, n.description, coalesce(c.mcap, 0), n.filed, n.business_text "
        "FROM company_narrative AS n FINAL "
        "LEFT JOIN (SELECT symbol, argMax(value, dt) AS mcap FROM metric_values "
        "           WHERE metric = 'market_cap' GROUP BY symbol) AS c ON c.symbol = n.symbol "
        "WHERE length(n.description) > 200").result_rows
    # The issuer is represented by its largest ticker, and described by its
    # newest usable description: FedEx's debt listing kept a stale contents
    # page under the same CIK, and being the larger line it described FedEx.
    by_cik: dict[int, tuple[str, str, float]] = {}
    desc_of: dict[int, tuple[str, str]] = {}
    tickers: dict[int, list[str]] = defaultdict(list)
    longer: dict[str, str] = {}
    for cik, sym, desc, cap, filed, business_text in rows:
        if business_text:
            longer[sym] = business_text
        tickers[cik].append(sym)
        if cik not in by_cik or cap > by_cik[cik][2]:
            by_cik[cik] = (sym, desc, cap)
        if usable(desc) and (cik not in desc_of or str(filed) > desc_of[cik][0]):
            desc_of[cik] = (str(filed), desc)
    by_cik = {cik: (sym, desc_of[cik][1], cap) for cik, (sym, _, cap) in by_cik.items()
              if cik in desc_of}
    docs = {sym: desc for sym, desc, _ in by_cik.values()}
    sims = similar(vectors(docs), k=50, floor=0.03)
    # A description that matches nothing well is re-read further in. Some
    # openings are a pitch rather than a product list — Cerebras' first 1,400
    # characters are "speed unlocks value", and its best matches were
    # DigitalOcean and Joby — so the business section's first 3,000 characters
    # stand in for those, and only those. Re-reading every company that way
    # was tried and rejected: it lowers all scores and lets the generic later
    # paragraphs match unrelated filers.
    weak = {sym for sym in docs if sym in longer
            and (not sims.get(sym) or sims[sym][0][1] < WEAK_BEST_MATCH)}
    if weak:
        docs = {sym: longer[sym] if sym in weak else d for sym, d in docs.items()}
        sims = similar(vectors(docs), k=50, floor=0.03)
    rep_cik = {sym: cik for cik, (sym, _, _) in by_cik.items()}
    sic = dict(ch.query(
        "SELECT symbol, any(sic) FROM company_profiles FINAL GROUP BY symbol").result_rows)
    cap = {sym: c for sym, _, c in by_cik.values()}
    misfit = {}
    # The stored flag keeps the flat $500m floor, not the API's relative one
    # (queries.business_floor): overruling a company's code is a stronger claim
    # than listing a peer, and there is no revenue test here to keep shells out.
    for sym, matches in sims.items():
        rows_ = [{"sic": sic.get(p, ""), "market_cap": cap.get(p, 0), "similarity": s}
                 for p, s in matches if cap.get(p, 0) >= 500_000_000]
        misfit[sym] = int(code_disagrees(sic.get(sym, ""), cap.get(sym), rows_))
    ts = datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ", timespec="seconds")
    out = [{"symbol": t, "peer": peer, "similarity": round(s, 4), "computed_at": ts,
            "code_misfit": misfit[sym]}
           for sym, matches in sims.items() for t in tickers[rep_cik[sym]]
           for peer, s in matches]
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    path = root / "silver" / "business_peers" / f"dt={as_of}" / "data.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(out).write_parquet(path)
    # The document frequencies the scores were weighted with, so any pair of
    # descriptions can be scored later (pair_similarity), not only top lists.
    df, n_docs = document_frequencies(docs)
    terms_path = root / "silver" / "description_terms" / f"dt={as_of}" / "data.parquet"
    terms_path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"term": list(df), "df": list(df.values()), "docs": [n_docs] * len(df),
                  "computed_at": [ts] * len(df)},
                 schema={"term": pl.String, "df": pl.UInt32, "docs": pl.UInt32,
                         "computed_at": pl.String}).write_parquet(terms_path)
    clickhouse.load(ch, "description_terms", as_of)
    return clickhouse.load(ch, "business_peers", as_of)
