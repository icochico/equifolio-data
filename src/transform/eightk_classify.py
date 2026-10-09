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

`nightly` (scheduled as classify:8k) stores the answers in
`eightk_classifications` and sends filings carrying guidance to both guidance
parsers (revenue/EBITDA/FCF, and EPS). `pilot` writes JSONL for evaluation
instead; on 298 hand-labelled filings the event type was acceptable 92% of the
time, 98% at confidence >= 0.95.

    python -m src.transform.eightk_classify nightly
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
    return {
        "event_type": ev["choice"],
        "event_confidence": round(ev["confidence"], 3),
        "event_probabilities": {k: round(v, 3) for k, v in ev["probabilities"].items()
                                if v >= 0.01},
        "has_guidance": round(answers["has_guidance"]["noul"], 3),
        "issues_securities": round(answers["issues_securities"]["noul"], 3),
        "price_relevance": round(pr["score"], 2),
        "price_relevance_confidence": round(pr["confidence"], 3),
    }


def candidates(ch, days: int) -> list[tuple]:  # pragma: no cover - db
    """Catch-all-only 8-Ks filed in the last `days` days by a listed company."""
    any_catch = " OR ".join(f"items LIKE '%{i}%'" for i in CATCH_ALL)
    none_self = " AND ".join(f"items NOT LIKE '%{i}%'" for i in SELF_DESCRIBING)
    # One row per filing: a company with preferred shares or warrants files once
    # but is listed under each ticker, and the pilot's first run classified the
    # same filing up to six times. The shortest ticker is the common stock.
    return ch.query(
        "SELECT argMin(symbol, length(symbol)), any(cik), any(company), accession, "
        "toString(any(filed)), any(items) FROM eightk_events FINAL "
        f"WHERE filed >= today() - {{d:UInt32}} AND symbol != '' AND ({any_catch}) AND {none_self} "
        "GROUP BY accession ORDER BY 5, accession", parameters={"d": days}).result_rows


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
                    "filed": str(filed), "items": items,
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
QUESTIONS_VERSION = "2026-10-09"
#: P(has guidance) at which a filing is sent to the guidance parser. The
#: parser keeps only figures it reads verbatim, so a false flag costs one
#: parse and nothing more; on the pilot sample this caught every guidance
#: filing (22 of 22) at 82% precision.
GUIDANCE_THRESHOLD = 0.5

SILVER_COLUMNS = ("accession", "symbol", "cik", "filed", "event_type", "event_confidence",
                  "event_probabilities", "has_guidance", "issues_securities", "price_relevance",
                  "price_relevance_confidence", "model", "questions")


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
            "model": result.get("model") or "", "questions": QUESTIONS_VERSION}


def nightly(ch, as_of: str, *, days: int = 10, data_dir: str | None = None,
            workers: int = 8) -> int:  # pragma: no cover - network + db
    """Classify the catch-all 8-Ks of the last `days` days not yet classified,
    load them, and send those carrying guidance to the guidance parser.

    The window matches ingest:8k's ten days, so a night the scheduler or the
    API was down is caught up by the next run rather than lost. Returns the
    number of filings classified. Without TYPESAFE_API_KEY it does nothing.
    """
    import polars as pl

    from src.load.clickhouse import load

    key = os.environ.get("TYPESAFE_API_KEY")
    if not key:
        print("[classify-8k] TYPESAFE_API_KEY is not set; skipped", flush=True)
        return 0
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    done = {a for (a,) in ch.query(
        "SELECT DISTINCT accession FROM eightk_classifications "
        "WHERE filed >= today() - {d:UInt32} - 1", parameters={"d": days}).result_rows}
    rows = [r for r in candidates(ch, days) if r[3] not in done]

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
                                               "price_relevance_confidence")})
        schema["cik"] = pl.Int64
        frame = pl.DataFrame(ok, schema=schema)
        if out.exists():  # a second run on the same day adds to the partition
            frame = pl.concat([pl.read_parquet(out), frame]).unique("accession", keep="last")
        frame.write_parquet(out)
        load(ch, "eightk_classifications", as_of)
    print(f"[classify-8k] {len(ok)} classified, {errors} failed, {len(done)} already done",
          flush=True)

    # Guidance from every flagged filing in the window, not only tonight's: the
    # filings' text is cached in bronze, so this is cheap, and it makes the
    # partition whole whichever run wrote it.
    flagged = ch.query(
        "SELECT symbol, cik, accession, filed FROM eightk_classifications FINAL "
        "WHERE filed >= today() - {d:UInt32} AND has_guidance >= {t:Float32}",
        parameters={"d": days, "t": GUIDANCE_THRESHOLD}).result_rows
    if flagged:
        from src.ingest import company_guidance, eps_guidance

        filings = [{"symbol": s, "cik": c, "accession": a, "filed": str(f)}
                   for s, c, a, f in flagged]
        # Revenue, EBITDA and cash flow first: it caches each filing's exhibit
        # text, which the EPS parser then reads without fetching it again.
        company_guidance.ingest_filings(filings, ch=ch, as_of=as_of, data_dir=data_dir,
                                        dataset="company_guidance_8k")
        load(ch, "company_guidance_8k", as_of)
        eps_guidance.ingest_filings(
            filings, as_of=as_of, data_dir=data_dir, dataset="eps_guidance_8k",
            reported=False, cache_dir=root / "bronze" / "release_text")
        load(ch, "eps_guidance_8k", as_of)
    return len(ok)


def pilot(days: int = 30, workers: int = 8,
          data_dir: str | None = None) -> Path:  # pragma: no cover - network + db
    """Classify every catch-all 8-K of the last `days` days into a JSONL file.
    Resumable: accessions already in the file are skipped."""
    from src.cli import _ch_client

    key = os.environ.get("TYPESAFE_API_KEY")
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
    if len(sys.argv) >= 2 and sys.argv[1] == "pilot":
        d = int(sys.argv[sys.argv.index("--days") + 1]) if "--days" in sys.argv else 30
        print(pilot(d))
    elif len(sys.argv) >= 2 and sys.argv[1] == "nightly":
        from datetime import date

        from src.cli import _ch_client
        print(nightly(_ch_client(), date.today().isoformat()))
