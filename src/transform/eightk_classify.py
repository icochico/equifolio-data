"""What a catch-all 8-K is about, judged by TypeSafe's Jev (a System One model).

A third of 8-Ks are filed only under Item 8.01 "Other Events" or 7.01
"Regulation FD Disclosure": the item titles say nothing about the content. A
share offering, a guidance cut, a buyback and a conference deck all arrive
looking the same, so the item-driven parsers (guidance, deals) never read them.

Jev reads the filing and its press-release exhibits and answers typed
questions with probabilities — it writes no text, so it cannot invent a fact.
What it returns is a routing decision: which event this is, whether it carries
guidance or issues securities, and how much it matters. Figures stay with the
parsers, which read them from the document.

`classify` runs for one company when someone presses "Analyze with AI"
(`on_demand`), never on a schedule. It stores the answers in
`eightk_classifications` and sends filings carrying guidance to both guidance
parsers (revenue/EBITDA/FCF, and EPS). `pilot` writes JSONL for evaluation
instead; on 298 hand-labelled filings the event type was acceptable 92% of the
time, 98% at confidence >= 0.95.

    python -m src.transform.eightk_classify classify  # every company, the last ten days
    python -m src.transform.eightk_classify headlines   # recut stored headlines
    python -m src.transform.eightk_classify pilot --days 30
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

API_URL = "https://api.typesafe.ai/v1/systemone"
MODEL = "jev-latest"

#: Item titles that say nothing about the content.
CATCH_ALL = ("Other Events", "Regulation FD")
#: Items a capital raise is filed under: the underwriting or purchase
#: agreement (1.01), the new debt (2.03), shares sold privately (3.02). Their
#: titles say an agreement was signed or securities sold, not whether existing
#: holders are diluted, so these filings are classified too.
RAISE_ITEMS = ("Definitive Agreement", "Direct Financial Obligation", "Unregistered Sales")
#: Items whose titles already say what happened; a filing citing one is routed by it.
SELF_DESCRIBING = ("Results of Operations", "Definitive Agreement",
                   "Completion of Acquisition", "Departure")

#: Characters of filing text sent as state. Jev's documented budget is ~32k
#: tokens per question with its state; ~40k characters is ~10k tokens, leaving
#: room for the questions. Press releases put the news first, so the cut
#: loses boilerplate, not the event.
MAX_CHARS = 40_000
#: Per exhibit, so one long deck cannot crowd out the press release.
MAX_EXHIBIT_CHARS = 24_000

_DOC = re.compile(r"<DOCUMENT>(.*?)</DOCUMENT>", re.S | re.I)
_TYPE = re.compile(r"<TYPE>\s*([^\s<]+)", re.I)
_TEXT = re.compile(r"<TEXT>(.*?)</TEXT>", re.S | re.I)
#: Inline XBRL's hidden block: tagged facts and contexts that render nowhere.
#: Left in, it leads every document with "P3Y P3Y http://fasb.org/..." and
#: spends the text budget on noise.
_IX_HIDDEN = re.compile(r"<ix:header>.*?</ix:header>|<div[^>]*display:\s*none[^>]*>.*?</div>",
                        re.S | re.I)


def documents(submission: str) -> list[tuple[str, str]]:
    """(type, plain text) for the 8-K body and its EX-99 exhibits, in filing
    order. Graphics, XBRL and other exhibits are dropped. Pure."""
    from src.ingest.company_narrative import strip_html

    out = []
    for doc in _DOC.findall(submission):
        t = _TYPE.search(doc)
        kind = t.group(1).upper() if t else ""
        if not (kind in ("8-K", "8-K/A") or kind.startswith("EX-99")):
            continue
        body = _TEXT.search(doc)
        text = strip_html(_IX_HIDDEN.sub(" ", body.group(1) if body else ""))
        if text:
            out.append((kind, text))
    return out


#: The item headings whose body states the event in the filer's own words.
_ITEM_BODY = re.compile(
    r"Item\s*(?:8\.01|7\.01|1\.01|2\.03|3\.02)\.?\s*[-–—:]?\s*(?:Other Events|"
    r"Regulation FD Disclosure|Entry into (?:an? )?(?:Material Definitive|Definitive Material) "
    r"Agreement|Creation of a Direct Financial Obligation[^.]{0,120}?Registrant|"
    r"Unregistered Sales? of Equity Securities)\.?\s*", re.I)
#: A sentence that only points at an exhibit ("the Company issued a press
#: release, a copy of which is attached") says nothing by itself.
_POINTER = re.compile(
    r"(?:issued|furnished|posted|published|released|made available|is furnishing|will (?:host|"
    r"present|use))[^.]{0,60}?(?:press release|news release|presentation|letter|materials?|"
    r"slides)|\bExhibit\s*99", re.I)
#: A sentence that sends the reader to another item.
_CROSS_REFERENCE = re.compile(r"incorporated\s+(?:herein\s+)?by\s+reference|"
                              r"^To the extent required by this Item|"
                              r"^The (?:information|disclosure)s? (?:set forth|provided|contained|"
                              r"included|described) (?:in|under|above in) Item", re.I)
#: What follows "announcing" in a pointer sentence is the event.
_ANNOUNCING = re.compile(r"\b(?:announcing|regarding|relating to|related to|announced|titled|"
                         r"entitled)\s+(?P<what>.{30,})", re.I | re.S)
_EXHIBIT_LEAD = re.compile(
    r"^(?:\s*(?:EX-99\.?\d*|Exhibit\s*99(?:\.\d+)?|Document|Press Release|News Release|"
    r"For Immediate Release|EdgarFiling|\S+\.htm\S*)\s*[:\-–]?)+", re.I)
_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
_DATE = re.compile(rf"\(?\b{_MONTH}\s+\d{{1,2}},?\s+\d{{4}}", re.I)
#: The place before a press release's date: "ORLANDO, FL / ACCESS Newswire /",
#: "SAN DIEGO, CA,", "NEW YORK--(BUSINESS WIRE)--", "Boise, Idaho –". Case
#: matters: an all-capitals city, or a capitalised city and state.
_PLACE = re.compile(
    r"(?:(?:\s[A-Z][A-Z.'’&-]+)+,?(?:\s*[A-Z]{2}\b|\s[A-Z][a-z]+\.?)?"
    r"|\s[A-Z][a-z]+(?:\s[A-Z][a-z]+)?,\s*[A-Z][a-z]+\.?)"
    r"[\s,/–—-]*(?:\(?[A-Za-z ]*(?:WIRE|Wire|Newswire|NEWSWIRE)\)?[\s,/–—-]*)?$")
#: Words a period follows without ending the sentence.
_ABBREVIATIONS = {"inc", "corp", "co", "ltd", "llc", "lp", "l.p", "plc", "n.a", "u.s", "no",
                  "mr", "ms", "dr", "jr", "sr", "st", "s.a", "n.v", "b.v", "bros", "e.g", "i.e",
                  "vs", "approx"}
_STOP = re.compile(r"\.\s+(?=[A-Z(“\"])")
HEADLINE_CHARS = 240


def first_sentence(text: str) -> str:
    """Up to the first full stop that ends a sentence. Pure."""
    for m in _STOP.finditer(text):
        word = re.search(r"([\w.]+)$", text[:m.start()])
        if word and (word.group(1).lower().rstrip(".") in _ABBREVIATIONS
                     or len(word.group(1)) == 1):
            continue
        return text[:m.start()]
    return text


def _clip(text: str, limit: int = HEADLINE_CHARS) -> str:
    text = re.sub(r"\s+", " ", text.replace("\u200b", " ")).strip(" .;:-–—")
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def headline(docs: list[tuple[str, str]]) -> str:
    """One line saying what the filing announces, in the filing's own words. Pure.

    The 8-K's item text first: it is written as a plain sentence ("On
    September 15, 2026, the registrant issued a press release regarding the
    closing of its public offering of 10,500,000 shares..."). When that
    sentence only points at an exhibit, the press release's title, cut at its
    dateline. Never generated: a reader can find every word in the filing.
    """
    body = next((t for k, t in docs if k.startswith("8-K")), "")
    # Every item in turn: Item 3.02 often only says "the disclosure in Item
    # 1.01 above is incorporated herein by reference", and 1.01 says it all.
    for m in _ITEM_BODY.finditer(body):
        first = first_sentence(body[m.end():m.end() + 1500].lstrip("\u200b "))
        if _CROSS_REFERENCE.search(first) or re.match(r"(?i)item\s*9\.01|signature", first):
            continue
        if len(first) > 40 and not _POINTER.search(first):
            return _clip(first)
        said = _ANNOUNCING.search(first)
        if said:
            what = re.sub(r"^that\s+", "", said.group("what").strip())
            return _clip(what[:1].upper() + what[1:])
    for kind, text in docs:
        if kind.startswith("EX-99"):
            lead = _EXHIBIT_LEAD.sub("", text[:1200]).strip()
            d = _DATE.search(lead)
            title = _PLACE.sub("", lead[:d.start()]).strip(" ,/–—-(") if d else ""
            if len(title) >= 15:
                return _clip(title, 200)
    return ""


def build_state(company: str, symbol: str, items: str, docs: list[tuple[str, str]]) -> dict:
    """The state Jev reads: who filed, the SEC item titles, and the text. Pure."""
    body = next((t for k, t in docs if k.startswith("8-K")), "")
    exhibits = []
    budget = MAX_CHARS - min(len(body), MAX_CHARS // 4)
    for kind, text in docs:
        if not kind.startswith("EX-99") or budget <= 0:
            continue
        cut = text[:min(MAX_EXHIBIT_CHARS, budget)]
        exhibits.append({"type": kind, "text": cut})
        budget -= len(cut)
    return {
        "company": company,
        "ticker": symbol,
        "sec_items": [i.strip() for i in items.split("·") if i.strip()],
        "form_8k_text": body[:MAX_CHARS // 4],
        "exhibits": exhibits,
    }


EVENT_TYPES: dict[str, dict] = {
    "financing": {
        "what": "The company raises or arranges capital: a share or unit offering, at-the-market "
                "program, private placement, convertible or other notes, a new or amended credit "
                "facility, or warrant exercises for cash.",
        "not_for": "Buybacks and dividends (capital_return); repaying, redeeming, repurchasing or "
                   "extending existing debt with no new raise (debt_management).",
    },
    "debt_management": "Existing debt is repaid, redeemed, tendered for, exchanged, extended or "
                       "restructured, or a missed interest payment or grace period is disclosed.",
    "guidance": {
        "what": "The company issues, raises, lowers, reaffirms or withdraws a forward-looking "
                "outlook for revenue, earnings, EBITDA, cash flow, production or similar.",
        "not_for": "Results for a period already completed (preliminary_results).",
    },
    "preliminary_results": "Preliminary or unaudited results, or operating metrics, for a period "
                           "already completed, released ahead of or outside the earnings report.",
    "capital_return": "A share buyback authorization or program, or a dividend declared, changed, "
                      "suspended or special.",
    "deal": {
        "what": "A merger, acquisition, divestiture, spin-off, tender offer for a company's "
                "shares, strategic review, or a vote, approval or closing related to one.",
        "not_for": "Tender or exchange offers for the company's own notes (debt_management).",
    },
    "spac": "A blank-check company's trust deposits, deadline extensions, redemptions, or business "
            "combination updates.",
    "legal_regulatory": "Litigation, settlements, government investigations or enforcement, "
                        "exchange deficiency or delisting notices, non-product regulatory rulings.",
    "product_clinical": "Clinical trial results, a regulator's decision on a product, or a product "
                        "launch or recall.",
    "business_update": "Commercial or operating news: contracts, customers, partnerships, "
                       "restructuring, layoffs, facility changes, strategy updates.",
    "leadership": "An executive or director appointed, departing or changing role.",
    "investor_materials": {
        "what": "An investor presentation, conference slides or fact sheet that repeats what the "
                "company has already disclosed, with no new event.",
        "not_for": "A deck that contains new guidance or new results (pick that type).",
    },
    "routine_admin": "Procedural filings with no business news: meeting dates and logistics, "
                     "record dates, bylaw, name or ticker changes, trust or ABS distribution "
                     "reports, consents and legal opinions filed for a registration statement.",
    "other": "None of the types above fits.",
}

#: What a filing sells or sets up to sell. The first four dilute existing
#: holders, now or on conversion or exercise; DILUTIVE names them.
SECURITIES = {
    "common_stock": "Common shares or units sold: a public or registered direct offering, "
                    "private placement (PIPE), rights offering, or shares issued to settle "
                    "debt, preferred or an acquisition.",
    "at_the_market": "An at-the-market (ATM) program set up or enlarged, or sales under one "
                     "reported.",
    "convertible": "Notes or preferred stock that convert into common shares.",
    "warrants": "Warrants issued, or their exercise induced with a lower price or new warrants.",
    "preferred": "Preferred stock that does not convert into common shares.",
    "debt": "Notes, loans or a credit facility that do not convert into shares.",
    "none": "The filing sells or registers no new securities of the company.",
}
DILUTIVE = ("common_stock", "at_the_market", "convertible", "warrants")

PRICE_RELEVANCE = [
    "Administrative or procedural; says nothing new about the business.",
    "Repeats known information or routine news, such as an unchanged regular dividend or a "
    "conference presentation of known facts.",
    "New but modest information, such as a small contract, routine refinancing or a minor "
    "management change.",
    "Significant news investors would act on, such as changed guidance, a sizeable financing, "
    "a key trial readout or a material legal outcome.",
    "A major event likely to move the share price sharply, such as a transformational deal, "
    "substantial doubt about going concern, a failed pivotal trial, or a large dilutive raise "
    "relative to the company's size.",
]


def questions() -> dict:
    """The judgments asked of every filing, in one parallel pass."""
    return {
        "event_type": {
            "type": "choice",
            "instructions": "What is the main event this 8-K filing by `company` announces? Read "
                            "`form_8k_text` and the press releases in `exhibits`. `sec_items` are "
                            "the SEC item titles cited, which for these filings are generic.",
            "criteria": EVENT_TYPES,
        },
        "has_guidance": {
            "type": "noul",
            "instructions": "Does the filing state a forward-looking financial outlook from "
                            "`company` (new, raised, lowered, reaffirmed or withdrawn) for "
                            "revenue, earnings, EBITDA, cash flow, production or a similar "
                            "measure? Generic forward-looking-statement disclaimers do not count.",
        },
        "issues_securities": {
            "type": "noul",
            "instructions": "Does `company` sell, agree to sell, or set up a program to sell new "
                            "shares, warrants, convertible securities or debt in this filing?",
        },
        "securities_kind": {
            "type": "choice",
            "instructions": "What new securities of `company` does this filing sell, agree to "
                            "sell, or set up a program to sell? If several, pick the one that "
                            "most dilutes existing shareholders. Securities sold by existing "
                            "holders, a SPAC's trust deposits, and buybacks are `none`.",
            "criteria": SECURITIES,
        },
        "price_relevance": {
            "type": "score",
            "instructions": "How much does this filing matter to an investor in `company` stock?",
            "criteria": PRICE_RELEVANCE,
        },
    }


def ask(client, state: dict, *, retries: int = 6) -> dict:  # pragma: no cover - network
    """One request; 429/529 are retried with backoff, as the API docs ask."""
    body = {"model": MODEL, "state": state, "questions": questions()}
    for attempt in range(retries):
        r = client.post(API_URL, json=body)
        if r.status_code in (429, 529) or r.status_code >= 500:
            time.sleep(min(30, 2 ** attempt))
            continue
        r.raise_for_status()
        return r.json()
    r.raise_for_status()
    return r.json()


def flatten(answers: dict) -> dict:
    """The fields a reviewer or a router reads. Pure."""
    ev = answers["event_type"]
    pr = answers["price_relevance"]
    sk = answers.get("securities_kind") or {}
    return {
        "securities_kind": sk.get("choice", ""),
        "securities_confidence": round(sk.get("confidence", 0.0), 3),
        "event_type": ev["choice"],
        "event_confidence": round(ev["confidence"], 3),
        "event_probabilities": {k: round(v, 3) for k, v in ev["probabilities"].items()
                                if v >= 0.01},
        "has_guidance": round(answers["has_guidance"]["noul"], 3),
        "issues_securities": round(answers["issues_securities"]["noul"], 3),
        "price_relevance": round(pr["score"], 2),
        "price_relevance_confidence": round(pr["confidence"], 3),
    }


def candidates(ch, days: int, cik: int | None = None) -> list[tuple]:  # pragma: no cover - db
    """8-Ks filed in the last `days` days by a listed company that cite only
    the catch-all items, or any of the items a capital raise is filed under."""
    any_catch = " OR ".join(f"items LIKE '%{i}%'" for i in CATCH_ALL)
    none_self = " AND ".join(f"items NOT LIKE '%{i}%'" for i in SELF_DESCRIBING)
    any_raise = " OR ".join(f"items LIKE '%{i}%'" for i in RAISE_ITEMS)
    # One row per filing: a company with preferred shares or warrants files once
    # but is listed under each ticker, and the pilot's first run classified the
    # same filing up to six times. The shortest ticker is the common stock.
    return ch.query(
        "SELECT argMin(symbol, length(symbol)), any(cik), any(company), accession, "
        "toString(any(filed)), any(items) FROM eightk_events FINAL "
        f"WHERE filed >= today() - {{d:UInt32}} AND symbol != '' "
        f"AND ((({any_catch}) AND {none_self}) "
        f"OR (({any_raise}) AND items NOT LIKE '%Results of Operations%')) "
        + ("AND cik = {cik:UInt64} " if cik else "")
        + "GROUP BY accession ORDER BY 5, accession", parameters={"d": days, "cik": cik or 0}).result_rows


def filing_docs(cik: int, accession: str, cache: Path) -> list[tuple[str, str]]:  # pragma: no cover
    """The filing's 8-K and EX-99 text, kept in bronze: a filing never changes."""
    from src.ingest import sec

    path = cache / f"{accession}.json"
    if path.exists():
        return [tuple(d) for d in json.loads(path.read_text())]
    docs = documents(sec.full_submission(str(cik), accession))
    cache.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(docs))
    return docs


def classifier(key: str, cache: Path):  # pragma: no cover - network
    """One function per run: candidate row -> result dict (or an `error`)."""
    import httpx

    client = httpx.Client(headers={"Authorization": f"Bearer {key}"},
                          timeout=httpx.Timeout(60, connect=15))

    def one(row):
        symbol, cik, company, accession, filed, items = row
        try:
            docs = filing_docs(cik, accession, cache)
            state = build_state(company, symbol, items, docs)
            t0 = time.monotonic()
            resp = ask(client, state)
            return {"accession": accession, "symbol": symbol, "cik": int(cik), "company": company,
                    "filed": str(filed), "items": items, "headline": headline(docs),
                    "text_chars": sum(len(t) for _, t in docs),
                    "latency_ms": round((time.monotonic() - t0) * 1000),
                    "usage": resp.get("usage"), "model": resp.get("model"),
                    **flatten(resp["answers"])}
        except Exception as e:  # noqa: BLE001 - one filing must not stop the run
            return {"accession": accession, "symbol": symbol,
                    "error": f"{type(e).__name__}: {e}"[:300]}

    return one


#: The version of `questions()`. Change it whenever the taxonomy or wording
#: changes: stored rows say which questions produced them.
QUESTIONS_VERSION = "2026-10-09b"
#: P(has guidance) at which a filing is sent to the guidance parser. The
#: parser keeps only figures it reads verbatim, so a false flag costs one
#: parse and nothing more; on the pilot sample this caught every guidance
#: filing (22 of 22) at 82% precision.
GUIDANCE_THRESHOLD = 0.5

SILVER_COLUMNS = ("accession", "symbol", "cik", "filed", "event_type", "event_confidence",
                  "event_probabilities", "has_guidance", "issues_securities", "price_relevance",
                  "price_relevance_confidence", "securities_kind", "securities_confidence",
                  "headline", "model", "questions")


def silver_row(result: dict) -> dict:
    """A classifier result -> an `eightk_classifications` row. Pure."""
    return {"accession": result["accession"], "symbol": result["symbol"],
            "cik": int(result["cik"]), "filed": result["filed"],
            "event_type": result["event_type"], "event_confidence": result["event_confidence"],
            "event_probabilities": json.dumps(result["event_probabilities"], sort_keys=True),
            "has_guidance": result["has_guidance"],
            "issues_securities": result["issues_securities"],
            "price_relevance": result["price_relevance"],
            "price_relevance_confidence": result["price_relevance_confidence"],
            "securities_kind": result.get("securities_kind", ""),
            "securities_confidence": result.get("securities_confidence", 0.0),
            "headline": result.get("headline", ""),
            "model": result.get("model") or "", "questions": QUESTIONS_VERSION}


def classify(ch, as_of: str, *, days: int = 10, cik: int | None = None, data_dir: str | None = None,
             workers: int = 8) -> int:  # pragma: no cover - network + db
    """Classify the catch-all 8-Ks of the last `days` days not yet classified
    (one company's, given its `cik`), load them, and send those carrying
    guidance to the guidance parser. Returns the number classified. Does
    nothing when nobody asked for AI (`src/ai.py`) or TYPESAFE_API_KEY is unset.
    """
    import polars as pl

    from src import ai
    from src.load.clickhouse import load

    key = ai.key("TYPESAFE_API_KEY")
    if not key:
        print("[classify-8k] nobody asked, or TYPESAFE_API_KEY is not set; skipped", flush=True)
        return 0
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    # Done means classified with the current questions: a new version
    # reclassifies the window, which costs cents.
    done = {a for (a,) in ch.query(
        "SELECT DISTINCT accession FROM eightk_classifications FINAL "
        "WHERE filed >= today() - {d:UInt32} - 1 AND questions = {q:String}",
        parameters={"d": days, "q": QUESTIONS_VERSION}).result_rows}
    rows = [r for r in candidates(ch, days, cik) if r[3] not in done]
    if cik and not rows:
        return 0  # its flagged filings were parsed when they were classified

    results = []
    if rows:
        one = classifier(key, root / "bronze" / "sec" / "eightk_text")
        with ThreadPoolExecutor(workers) as pool:
            results = list(pool.map(one, rows))
        # Bronze keeps every answer as returned, errors included.
        bronze = root / "bronze" / "typesafe" / "eightk" / f"dt={as_of}"
        bronze.mkdir(parents=True, exist_ok=True)
        with (bronze / "responses.jsonl").open("a") as f:
            for r in results:
                f.write(json.dumps(r) + "\n")

    ok = [silver_row(r) for r in results if "error" not in r]
    errors = len(results) - len(ok)
    if ok:
        out = root / "silver" / "eightk_classifications" / f"dt={as_of}" / "data.parquet"
        out.parent.mkdir(parents=True, exist_ok=True)
        schema = {c: pl.Utf8 for c in SILVER_COLUMNS}
        schema.update({c: pl.Float64 for c in ("event_confidence", "has_guidance",
                                               "issues_securities", "price_relevance",
                                               "price_relevance_confidence",
                                               "securities_confidence")})
        schema["cik"] = pl.Int64
        frame = pl.DataFrame(ok, schema=schema)
        if out.exists():  # a second run on the same day adds to the partition
            # By column name: a partition written before a column was added
            # gets it empty rather than refusing the merge.
            frame = pl.concat([pl.read_parquet(out), frame], how="diagonal_relaxed") \
                .unique("accession", keep="last")
        frame.write_parquet(out)
        load(ch, "eightk_classifications", as_of)
    print(f"[classify-8k] {len(ok)} classified, {errors} failed, {len(done)} already done",
          flush=True)

    # Guidance from every flagged filing in the window, not only this run's: the
    # filings' text is cached in bronze, so this is cheap, and it makes the
    # partition whole whichever run wrote it.
    flagged = ch.query(
        "SELECT symbol, cik, accession, filed FROM eightk_classifications FINAL "
        "WHERE filed >= today() - {d:UInt32} AND has_guidance >= {t:Float32}"
        + (" AND cik = {cik:UInt64}" if cik else ""),
        parameters={"d": days, "t": GUIDANCE_THRESHOLD, "cik": cik or 0}).result_rows
    if flagged:
        from src.ingest import company_guidance, eps_guidance

        filings = [{"symbol": s, "cik": c, "accession": a, "filed": str(f)}
                   for s, c, a, f in flagged]
        # Revenue, EBITDA and cash flow first: it caches each filing's exhibit
        # text, which the EPS parser then reads without fetching it again.
        company_guidance.ingest_filings(filings, ch=ch, as_of=as_of, data_dir=data_dir,
                                        dataset="company_guidance_8k")
        load(ch, "company_guidance_8k", as_of, skip_loaded=True)
        eps_guidance.ingest_filings(
            filings, as_of=as_of, data_dir=data_dir, dataset="eps_guidance_8k",
            reported=False, cache_dir=root / "bronze" / "release_text")
        load(ch, "eps_guidance_8k", as_of, skip_loaded=True)
    return len(ok)


def refresh_headlines(ch, data_dir: str | None = None) -> int:  # pragma: no cover - db
    """Recut every stored headline from the cached filing text, after the
    extraction rules change. No model call: headlines are cut, not judged.
    Rows are re-inserted whole, and ReplacingMergeTree keeps the newer."""
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    cache = root / "bronze" / "sec" / "eightk_text"
    cols = list(SILVER_COLUMNS)
    rows = ch.query(f"SELECT {', '.join(cols)} FROM eightk_classifications FINAL").result_rows
    changed = []
    for r in rows:
        row = dict(zip(cols, r, strict=True))
        path = cache / f"{row['accession']}.json"
        if not path.exists():
            continue
        new = headline([tuple(d) for d in json.loads(path.read_text())])
        if new != row["headline"]:
            row["headline"] = new
            changed.append([row[c] for c in cols])
    if changed:
        ch.insert("eightk_classifications", changed, column_names=cols)
    return len(changed)


def pilot(days: int = 30, workers: int = 8,
          data_dir: str | None = None) -> Path:  # pragma: no cover - network + db
    """Classify every catch-all 8-K of the last `days` days into a JSONL file.
    Resumable: accessions already in the file are skipped."""
    from src import ai
    from src.cli import _ch_client

    key = ai.key("TYPESAFE_API_KEY")
    if not key:
        raise SystemExit("TYPESAFE_API_KEY is not set")
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    out = root / "pilot" / "jev_8k" / os.environ.get("JEV_PILOT_OUT", "results.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    done = set()
    if out.exists():
        done = {json.loads(line)["accession"] for line in out.read_text().splitlines() if line}
    rows = [r for r in candidates(_ch_client(), days) if r[3] not in done]
    print(f"[jev-8k] {len(rows)} filings to classify ({len(done)} already done)", flush=True)

    one = classifier(key, root / "bronze" / "sec" / "eightk_text")
    n = 0
    with out.open("a") as f, ThreadPoolExecutor(workers) as pool:
        for res in pool.map(one, rows):
            f.write(json.dumps(res) + "\n")
            n += 1
            if n % 100 == 0:
                f.flush()
                print(f"[jev-8k] {n}/{len(rows)}", flush=True)
    return out


if __name__ == "__main__":  # pragma: no cover
    from src.ai import on_demand

    if len(sys.argv) >= 2 and sys.argv[1] == "pilot":
        d = int(sys.argv[sys.argv.index("--days") + 1]) if "--days" in sys.argv else 30
        with on_demand():
            print(pilot(d))
    elif len(sys.argv) >= 2 and sys.argv[1] == "headlines":
        from src.cli import _ch_client
        print(refresh_headlines(_ch_client()))
    elif len(sys.argv) >= 2 and sys.argv[1] == "classify":
        from datetime import date

        from src.cli import _ch_client
        with on_demand():
            print(classify(_ch_client(), date.today().isoformat()))
