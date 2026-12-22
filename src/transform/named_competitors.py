"""The competitors each company names in its own annual report.

A 10-K's business section usually says who the company competes with, by
name: Viavi's "NSE competitors include Anritsu Corporation, EXFO Inc.,
Keysight Technologies Inc., NetScout Systems, Inc. ...", Ciena's "Nokia,
Huawei, Cisco, Hewlett Packard Enterprise". No classification is closer to a
company's real comparables than the list its management files under oath, and
it catches what SIC codes and description wording miss: Viavi files under
3674 (semiconductors), a legacy of its optical-components past, and its
description shares few unusual words with Keysight's, which opens on
"computing, communications and electronics markets".

Read from the filing text the narrative ingest already holds, matched against
the names of listed companies. Public domain, no vendor, reproducible by
anyone holding the same filings.

Matching is deliberately strict — a wrong peer sets a multiple:

* Only sentences about competing, and not about competing for staff ("we
  compete for engineers with Google and Meta").
* A name matches as a proper noun, every word capitalised as written.
* A company is found by its full name without the legal suffix ("NetScout
  Systems"), or by its first word alone ("NetScout") when that word is
  distinctive: at least four letters, the first word of no other listed
  company, and not a word filings use in lower case ("Crane", "Target",
  "General" are words; "Keysight" is not).
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from pathlib import Path

#: Legal and structural words at the end of a registered name.
_SUFFIX = frozenset("""
inc incorporated corp corporation co company cos companies ltd limited plc llc lp l p
holdings holding group sa s a nv n v ag se asa ab oyj spa s p a trust the new de md
adr ads class common stock ordinary shares sponsored bancorp
""".split())
_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[&'’.-][A-Za-z0-9]+)*")
#: Sentence ends, but not the dots of a legal suffix inside a name.
_SENTENCE_END = re.compile(
    r"(?<!\bInc)(?<!\bCorp)(?<!\bCo)(?<!\bLtd)(?<!\bLLC)(?<!\bL\.P)(?<!\bS\.A)"
    r"(?<!\bN\.V)(?<!\bInt'l)(?<!\bU\.S)(?<!\bplc)(?<!\bAG)(?<!\bSE)[.;!?]\s+(?=[A-Z•])")
_COMPETE = re.compile(r"\bcompet(?:e|es|ed|ing|itor|itors|ition|itive)\b", re.I)
#: The sentence introduces whom: "competitors include", "compete with",
#: "competition from", "competitors such as". A sentence that only mentions
#: competition ("uplisted to The Nasdaq Stock Market ... with growing
#: competition", "President Trump issued an Executive Order ... competition")
#: names no competitor.
_WHOM = re.compile(
    r"\bcompet\w*\b[^.;]{0,80}?\b(?:include|includes|including|such\s+as|are|is|with|from|"
    r"like|among\s+(?:them|others))\b", re.I)
#: Competing for people, not customers.
_FOR_STAFF = re.compile(
    r"personnel|talent|employees|engineers|hire|hiring|recruit|workforce|"
    r"executives|management team|key staff", re.I)
#: Places and networks are capitalised wherever they appear, so neither the
#: lower-case test nor the registrant-name test catches them all: "Hong"
#: (Hong Yuan) matched every "Hong Kong", "Cayman" every "Cayman Islands",
#: "Solana" the blockchain. Never a company's name on its own.
PLACES = frozenset("""
africa african america american americas asia asian atlantic australia australian austria
belgium bermuda brazil britain british california canada canadian caribbean cayman chile
china chinese colombia denmark dubai east eastern egypt europe european finland florida
france french georgia german germany greece hong india indian indonesia ireland irish israel
italy japan japanese jersey kong korea korean latin luxembourg malaysia mexico mexican
midwest netherlands nevada north northern norway ohio pacific pakistan peru philippines
poland portugal puerto qatar russia saudi scotland singapore south southeast southern
southwest spain sweden swiss switzerland taiwan texas thailand turkey uk ukraine united
vietnam virginia washington west western world
alabama alaska arizona arkansas colorado connecticut delaware hawaii idaho illinois indiana iowa
kansas kentucky louisiana maine maryland massachusetts michigan minnesota mississippi missouri
montana nebraska hampshire mexico york carolina dakota oklahoma oregon pennsylvania rhode tennessee
utah vermont wisconsin wyoming
bitcoin ethereum solana avalanche cardano polygon tron ripple
""".split())
#: Brands filings name in place of the registrant: "OpenAI, Anthropic, Google,
#: Meta, Microsoft" (SpaceX). The word -> the registered name it stands for.
BRANDS = {"google": "alphabet", "youtube": "alphabet", "waymo": "alphabet",
          "facebook": "meta platforms", "instagram": "meta platforms",
          "whatsapp": "meta platforms",
          # "Teledyne FLIR" otherwise reads as another company beginning with
          # Teledyne (see `_another_name`), and Teledyne dropped out of
          # LightPath's peers; Ophir is MKS's photonics brand.
          "flir": "teledyne technologies", "ophir": "mks"}
#: A first word other registrants also use is still this company's when it is
#: this large: "Meta" is Meta Platforms ($1.8tn), not Meta Critical Minerals.
#: Only giants: at $50bn "Sumitomo" and "Mitsubishi" went to the banks (SMFG,
#: MUFG) when filings meant Sumitomo Electric and Mitsubishi Electric, and
#: Emerson Radio's own "Emerson brand" to Emerson Electric. Places stay out
#: whatever the size (Illinois Tool Works).
DOMINANT_CAP = 500e9
#: ...and this many times larger than any other listed company sharing it.
DOMINANCE = 100
MIN_FIRST_WORD = 4
#: ...but a whole registered name of three letters is one when the filing
#: writes it in capitals: "RTX Corporation" (registered "RTX Corp") was never
#: found. Not these, which filings write in capitals as words.
ACRONYM_LEN = 3
NOT_ACRONYMS = frozenset("""
oem odm usa llc ceo cfo coo cto sec fda dod doe ipo api eps esg rfp iot led lcd gps uav
ssd cpu gpu ram dsp crm erp emr ehr saas b2b ftc fcc epa irs gdp etf reit nyse ftp vpn
geo leo meo pcb sos agm hci icl hpc nas san ups
""".split())
#: A number after a name makes it a caption or a code: "Figure 2" (Figure
#: Technology), "FMC -376" (a drug candidate, not FMC). Only for a first word
#: alone or a three-letter name — "Microsoft 365" is still Microsoft.
_NUMBER_AFTER = re.compile(r"\s*[-–]?\s*\d")
#: A word written in lower case in more than this share of filings is an
#: ordinary word, and as a capitalised first word starts sentences.
COMMON_SHARE = 0.002
#: A sentence longer than this is a run-on from failed splitting (tables,
#: lists of exhibits), not a statement about competitors.
MAX_SENTENCE = 1_500


def _words(name: str) -> list[str]:
    return [w.lower().strip(".'’") for w in _TOKEN.findall(name.replace(",", " "))]


def core(name: str) -> list[str]:
    """The registered name without its legal suffix, lowercased words.
    "NETSCOUT SYSTEMS INC" → ["netscout", "systems"]. Pure."""
    words = [w for w in _words(name) if w]
    if words and words[0] == "the":
        words = words[1:]
    while words and words[-1] in _SUFFIX:
        words.pop()
    return words


class Aliases(dict):
    """{name words: cik}, knowing which spellings are a longer name's first
    word alone (`partial`)."""

    def __init__(self) -> None:
        super().__init__()
        self.partial: set[tuple[str, ...]] = set()
        self.acronyms: set[tuple[str, ...]] = set()


def aliases(companies: Iterable[tuple], common: set[str],
            registrants: Iterable[str] = ()) -> Aliases:
    """{name words: cik} for the listed companies [(cik, name)]. A spelling
    two issuers share belongs to neither. Pure.

    `registrants` are every filer's name, listed or not: a first word that is
    any word of two of them is a place or a description — "Canada" (Canada
    Goose), "East" (East West Bancorp), "Illinois" (Illinois Tool Works) —
    and is no name on its own, unless the company is DOMINANT_CAP or larger
    (`companies` may carry a third field, the market value)."""
    in_names: Counter = Counter()
    for name in registrants:
        in_names.update(set(core(name)))
    full: dict[tuple[str, ...], set[int]] = defaultdict(set)
    first: dict[str, set[int]] = defaultdict(set)
    cap: dict[int, float] = {}
    for cik, name, *rest in companies:
        words = core(name)
        if not words:
            continue
        full[tuple(words)].add(cik)
        first[words[0]].add(cik)
        cap[cik] = float(rest[0] or 0) if rest else 0.0
    out = Aliases()
    for words, ciks in full.items():
        # A one-word name is its own first word, and must be as distinctive.
        if len(ciks) == 1 and (len(words) > 1 or _distinctive(words[0], first, common)):
            out[words] = next(iter(ciks))
        elif len(ciks) == 1 and len(words) == 1 and _acronym(words[0], first) \
                and in_names[words[0]] < 2:
            out[words] = next(iter(ciks))
            out.acronyms.add(words)
    for word, ciks in first.items():
        cik = max(ciks, key=lambda c: cap.get(c, 0))
        big = cap.get(cik, 0)
        dominant = big >= DOMINANT_CAP and all(
            c == cik or cap.get(c, 0) * DOMINANCE <= big for c in ciks)
        if (len(ciks) == 1 or dominant) and _distinctive(word, {word: {cik}}, common) \
                and (word,) not in out and (in_names[word] < 2 or dominant):
            out[(word,)] = cik
            out.partial.add((word,))
    for brand, owner in BRANDS.items():
        ciks = full.get(tuple(owner.split()))
        if ciks and len(ciks) == 1 and (brand,) not in out:
            out[(brand,)] = next(iter(ciks))
    return out


def _acronym(word: str, first: dict[str, set[int]]) -> bool:
    """A three-letter registered name, matched only as written in capitals."""
    return (len(word) == ACRONYM_LEN and word.isalpha() and len(first[word]) == 1
            and word not in NOT_ACRONYMS and word not in _SUFFIX and word not in PLACES)


def _distinctive(word: str, first: dict[str, set[int]], common: set[str]) -> bool:
    return (len(word) >= MIN_FIRST_WORD and word.isalpha() and len(first[word]) == 1
            and word not in common and word not in _SUFFIX and word not in PLACES)


def sentences(text: str) -> list[str]:
    """Sentences about competing for business. Pure.

    Only the stretches around a "compet" word are split: a sentence that
    qualifies is at most MAX_SENTENCE long, so it lies inside that margin of
    its word, and a 10-K is ~400 KB of which a few KB qualify."""
    spans: list[list[int]] = []
    for m in _COMPETE.finditer(text):
        lo, hi = max(0, m.start() - MAX_SENTENCE), m.end() + MAX_SENTENCE
        if spans and lo <= spans[-1][1]:
            spans[-1][1] = hi
        else:
            spans.append([lo, hi])
    out: list[str] = []
    for lo, hi in spans:
        parts = _SENTENCE_END.split(text[lo:hi])
        # The first and last pieces may be cut mid-sentence by the window.
        inner = parts[1:-1] if lo > 0 else parts[:-1]
        if hi >= len(text):
            inner = inner + parts[-1:]
        out.extend(s for s in inner if len(s) <= MAX_SENTENCE and _WHOM.search(s)
                   and not _FOR_STAFF.search(s) and s not in out[-3:])
    return out


_TICKER_AFTER = re.compile(r"\s*(?::|Stock\s+Market|Global\s+(?:Select\s+)?Market|Capital\s+Market)")


def _end(s: str, tokens: list[str], n: int) -> int:
    """Where the first `n` tokens of `s` end."""
    pos = 0
    for t in tokens[:n]:
        pos = s.index(t, pos) + len(t)
    return pos


def _another_name(index, s: str, tokens: list[str], i: int, n: int) -> bool:
    """Whether a first-word match is part of a different name: "Arbor
    Networks" and "the NetScout Arbor brand" are NetScout's own unit, not
    Arbor Realty. A capitalised word joined to it by a space on either side
    makes it so; a legal suffix after it ("Keysight Inc.") is the same company,
    and a list's comma ("Radware, Akamai") separates two names."""
    if (tokens[i].lower(),) not in getattr(index, "partial", ()):
        return False
    start = _end(s, tokens, i + 1) - len(tokens[i])
    if i > 0:
        prev_end = _end(s, tokens, i)
        if tokens[i - 1][0].isupper() and not s[prev_end:start].strip() and i - 1 > 0:
            return True  # not the sentence's first word, which is capitalised anyway
    if i + n < len(tokens):
        nxt, end = tokens[i + n], _end(s, tokens, i + n)
        gap = s[end:_end(s, tokens, i + n + 1) - len(nxt)]
        return nxt[0].isupper() and not gap.strip() and nxt.lower().strip(".") not in _SUFFIX
    return False


def _kept(text: str | list[str]) -> list[str]:
    """The competition sentences of a report, or those already taken from it."""
    return sentences(text) if isinstance(text, str) else text


def mentions(text: str | list[str], index: dict[tuple[str, ...], int], longest: int = 5) -> Counter:
    """{cik: times named} across the competition sentences of `text`. The
    longest spelling at each position wins, so "Crane NXT" is not also read
    as "Crane". Pure."""
    found: Counter = Counter()
    for s in _kept(text):
        tokens = _TOKEN.findall(s)
        i = 0
        while i < len(tokens):
            hit = None
            for n in range(min(longest, len(tokens) - i), 0, -1):
                span = tokens[i:i + n]
                if not all(t[0].isupper() for t in span):
                    continue
                key = tuple(t.lower().strip(".'’") for t in span)
                if key in index:
                    if key in getattr(index, "acronyms", ()) and not all(t.isupper() for t in span):
                        continue  # "Rtx" is not how RTX writes its name
                    hit = (n, index[key])
                    break
            if hit and _TICKER_AFTER.match(s, _end(s, tokens, i + hit[0])):
                i += hit[0]  # "(Nasdaq: APCC)" is an exchange, not a rival
            elif hit and hit[0] == 1 and _NUMBER_AFTER.match(s, _end(s, tokens, i + 1)) \
                    and (key in getattr(index, "partial", ()) or key in getattr(index, "acronyms", ())):
                i += 1
            elif hit and _another_name(index, s, tokens, i, hit[0]):
                i += hit[0]
            elif hit:
                found[hit[1]] += 1
                i += hit[0]
            else:
                i += 1
    return found


def common_words(texts: Iterable[str | list[str]], share: float = COMMON_SHARE) -> set[str]:
    """Words written in lower case in more than `share` of the texts'
    competition sentences."""
    df: Counter = Counter()
    n = 0
    for t in texts:
        n += 1
        df.update({w for s in _kept(t) for w in re.findall(r"\b[a-z]{4,}\b", s)})
    return {w for w, d in df.items() if d > share * n}


def newest_reports(files: Iterable[Path]) -> dict[int, tuple[str, str, list[str]]]:
    """{cik: (accession, filed, competition sentences)} of each company's newest
    report. Only the sentences are kept: the texts are 4 GB together, and held
    for the two passes over them they had the job killed for memory."""
    out: dict[int, tuple[str, str, list[str]]] = {}
    for f in files:
        head, _, body = f.read_text(encoding="utf-8").partition("\n")
        parts = head.split("\t")
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        cik, accession, filed = int(parts[0]), parts[1], parts[2]
        if cik not in out or filed > out[cik][1]:
            out[cik] = (accession, filed, sentences(body))
    return out


def build(ch, as_of: str, data_dir: str | None = None) -> int:  # pragma: no cover - ClickHouse
    """Read every company's newest annual report from the narrative bronze
    and load who it names as competitors."""
    import os
    from datetime import UTC, datetime

    import polars as pl

    from src.load import clickhouse

    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    newest: dict[str, Path] = {}
    for d in sorted((root / "bronze" / "sec" / "company_narrative").glob("dt=*")):
        for f in d.glob("*.txt"):
            newest[f.stem] = f  # later dt directories overwrite earlier ones
    filings = newest_reports(newest.values())
    # Not blank checks: a SPAC is no business's competitor, and its name is
    # borrowed — "Starlink AI Acquisition Corp" took every mention of SpaceX's
    # Starlink.
    companies = ch.query(
        "SELECT p.cik, any(p.name), max(c.mcap) FROM company_profiles AS p FINAL "
        "INNER JOIN (SELECT symbol, argMax(value, dt) AS mcap FROM metric_values "
        "            WHERE metric = 'market_cap' GROUP BY symbol HAVING mcap > 0) AS c "
        "  ON c.symbol = p.symbol "
        "WHERE p.cik > 0 AND p.sic != '6770' GROUP BY p.cik").result_rows
    common = common_words(t for _, _, t in filings.values())
    registrants = [n for (n,) in ch.query(
        "SELECT DISTINCT name FROM company_profiles FINAL").result_rows]
    index = aliases(((int(c), n, m) for c, n, m in companies), common, registrants)
    ts = datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ", timespec="seconds")
    rows = [{"cik": cik, "competitor_cik": other, "mentions": n, "accession": acc,
             "filed": filed, "computed_at": ts}
            for cik, (acc, filed, text) in filings.items()
            for other, n in mentions(text, index).items() if other != cik]
    path = root / "silver" / "named_competitors" / f"dt={as_of}" / "data.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    schema = {"cik": pl.UInt64, "competitor_cik": pl.UInt64, "mentions": pl.UInt32,
              "accession": pl.Utf8, "filed": pl.Utf8, "computed_at": pl.Utf8}
    pl.DataFrame(rows, schema=schema).write_parquet(path)
    return clickhouse.load(ch, "named_competitors", as_of)
