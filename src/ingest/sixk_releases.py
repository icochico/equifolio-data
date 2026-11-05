"""Which of a foreign filer's 6-Ks released its results, and for which period.

A foreign private issuer files no 10-Q and no Item 2.02 8-K. Its quarters and
half years reach the public as press releases or interim reports furnished on
Form 6-K, among dozens of others — buyback tallies, meeting notices, monthly
sales — under the same form type and no item code. The earnings calendar read
only periodic reports, so it saw a foreign filer's 20-F alone: Baidu's
November quarter was projected for March, and ZIM, Wix and Futu had no
quarterly date at all.

The wording gives no rule to match. ZIM's cover "announces its consolidated
results for the three and six months ended on June 30"; ASML's exhibit list
reads "ASML reports €11.7 billion total net sales ... in Q3 2026"; Shell's
"update note" a month earlier names the coming results without being them. So
TypeSafe's Jev reads each candidate and answers two typed questions: does it
release the company's own results for a completed period, and which of the
fiscal period ends code lists for it — a choice, never a date it writes.

Code first drops what plainly carries no results (a buyback tally mentions
no revenue, profit or results). Each answer is cached per accession under
bronze: a filing never changes, so it is asked once.
"""
from __future__ import annotations

import json
import re
import time
from datetime import date, timedelta
from pathlib import Path

#: A 6-K whose text names none of these carries no results.
_RESULTS_WORDS = re.compile(
    r"\bresults?\b|net\s+(?:income|profit|loss|sales|revenues?)|\brevenues?\b|"
    r"\bprofit\b|\bearnings\b|interim\s+(?:financial\s+)?(?:report|statements)", re.I)
#: Period ends offered as answers: the fiscal quarter ends from this long
#: before the filing up to this close to it. A late filer's annual results
#: arrive four months after the year; a quarter is not reported in a week.
PERIOD_LOOKBACK_DAYS = 200
PERIOD_MIN_LAG_DAYS = 5
#: P(releases results) at which a 6-K counts as a release.
THRESHOLD = 0.5
#: Characters of text sent as state, as for the 8-K classifier: the cover,
#: then each exhibit's opening, where the headline and period are.
MAX_CHARS = 24_000
MAX_EXHIBIT_CHARS = 9_000
#: The version of `questions()`; cached answers from another are asked again.
QUESTIONS_VERSION = "2026-11-04"


def _month_end(y: int, m: int) -> date:
    return (date(y + m // 12, m % 12 + 1, 1)) - timedelta(days=1)


def period_candidates(filed: date, fye_month: int) -> list[date]:
    """The fiscal quarter ends a 6-K filed on `filed` could report, newest
    first: month ends three months apart, in step with the fiscal year's last
    month. Pure."""
    months = {(fye_month - 1 + 3 * k) % 12 + 1 for k in range(4)}
    lo = filed - timedelta(days=PERIOD_LOOKBACK_DAYS)
    hi = filed - timedelta(days=PERIOD_MIN_LAG_DAYS)
    ends = [_month_end(y, m) for y in (filed.year - 1, filed.year) for m in months]
    return sorted((d for d in ends if lo < d <= hi), reverse=True)


def worth_asking(docs: list[tuple[str, str]]) -> bool:
    """Whether a 6-K's text mentions results at all. Pure."""
    return any(_RESULTS_WORDS.search(t[:MAX_EXHIBIT_CHARS]) for _, t in docs)


def build_state(company: str, docs: list[tuple[str, str]]) -> dict:
    """What Jev reads: who filed, the 6-K cover and its exhibits' openings. Pure."""
    cover = next((t for k, t in docs if k.startswith("6-K")), "")
    exhibits, budget = [], MAX_CHARS - min(len(cover), MAX_CHARS // 4)
    for kind, text in docs:
        if not kind.startswith("EX-99") or budget <= 0:
            continue
        cut = text[:min(MAX_EXHIBIT_CHARS, budget)]
        exhibits.append({"type": kind, "text": cut})
        budget -= len(cut)
    return {"company": company, "form_6k_text": cover[:MAX_CHARS // 4], "exhibits": exhibits}


def _label(d: date) -> str:
    return (f"The fiscal period (quarter, half year, nine months or year) ending "
            f"{d:%B} {d.day}, {d.year}.")


def questions(candidates: list[date]) -> dict:
    """The two judgments, asked together. Pure."""
    return {
        "releases_results": {
            "type": "noul",
            "instructions": {
                "question": "Does this Form 6-K furnished by `company` publish the company's own "
                            "financial results for a completed reporting period (a quarter, half "
                            "year, nine months or full fiscal year)? Read `form_6k_text` and the "
                            "documents in `exhibits`.",
                "yes": "An earnings press release, results announcement, or interim or annual "
                       "financial report stating revenue, profit or loss for the period.",
                "no": ["A trading update, outlook or 'update note' issued ahead of results",
                       "An announcement of the date of a results release or conference call",
                       "Monthly sales, production, traffic or operating statistics alone",
                       "Results of a shareholder meeting, vote, tender offer or clinical trial",
                       "Another company's results, or a dividend, buyback or governance notice"],
            },
        },
        "period": {
            "type": "choice",
            "instructions": "Which completed reporting period do the financial results that "
                            "`company` publishes in this filing cover? Where a release covers "
                            "the latest quarter and the year to date, pick the period ending last.",
            "criteria": {d.isoformat(): _label(d) for d in candidates},
        },
    }


def ask(client, state: dict, qs: dict, *, retries: int = 6) -> dict:  # pragma: no cover - network
    from src.transform.eightk_classify import API_URL, MODEL

    body = {"model": MODEL, "state": state, "questions": qs}
    for attempt in range(retries):
        r = client.post(API_URL, json=body)
        if r.status_code in (429, 529) or r.status_code >= 500:
            time.sleep(min(30, 2 ** attempt))
            continue
        r.raise_for_status()
        return r.json()
    r.raise_for_status()
    return r.json()


def answer_of(resp: dict, candidates: list[date]) -> dict:
    """The stored answer: P(results), and the period when there is one. Pure."""
    a = resp["answers"]
    p = round(a["releases_results"]["noul"], 3)
    out = {"releases_results": p, "period_end": None, "period_confidence": 0.0,
           "questions": QUESTIONS_VERSION}
    if "period" in a and candidates:
        out["period_end"] = a["period"]["choice"]
        out["period_confidence"] = round(a["period"]["confidence"], 3)
    return out


def documents(submission: str) -> list[tuple[str, str]]:
    """(type, plain text) for the 6-K cover and its EX-99 exhibits. Pure."""
    from src.ingest.company_narrative import strip_html
    from src.transform.eightk_classify import _DOC, _IX_HIDDEN, _TEXT, _TYPE

    out = []
    for doc in _DOC.findall(submission):
        t = _TYPE.search(doc)
        kind = t.group(1).upper() if t else ""
        if not (kind in ("6-K", "6-K/A") or kind.startswith("EX-99")):
            continue
        body = _TEXT.search(doc)
        text = strip_html(_IX_HIDDEN.sub(" ", body.group(1) if body else ""))
        if text:
            out.append((kind, text))
    return out


def releases_of(rows: list[dict], answers: dict[str, dict]) -> dict[str, date]:
    """accession -> the period a results 6-K reports, from cached answers. Pure."""
    out = {}
    for r in rows:
        a = answers.get(r["accession"])
        if a and a.get("releases_results", 0) >= THRESHOLD and a.get("period_end"):
            out[r["accession"]] = date.fromisoformat(a["period_end"])
    return out


def cache_dir(data_dir: str) -> Path:
    return Path(data_dir) / "bronze" / "typesafe" / "sixk"


def cached(data_dir: str, cik: int) -> dict[str, dict]:
    """A filer's cached answers, by accession."""
    path = cache_dir(data_dir) / f"{cik}.json"
    if not path.exists():
        return {}
    return {k: v for k, v in json.loads(path.read_text()).items()
            if v.get("questions") == QUESTIONS_VERSION}


def fye_month(rows: list[dict]) -> int | None:
    """The month a filer's fiscal year ends, from its newest 20-F or 40-F. Pure."""
    annual = sorted(r["report"][:10] for r in rows
                    if r["form"] in ("20-F", "40-F") and r.get("report"))
    return int(annual[-1][5:7]) if annual else None


def classify(cik: int, company: str, rows: list[dict], data_dir: str, client, *,
             since: date) -> dict[str, dict]:  # pragma: no cover - network
    """Answer every 6-K in `rows` filed since `since` not yet cached; return
    all cached answers. A filing that cannot be read is retried next run."""
    from src.ingest import sec

    month = fye_month(rows)
    answers = cached(data_dir, cik)
    if month is None:
        return answers
    path = cache_dir(data_dir) / f"{cik}.json"
    fresh = 0
    for r in rows:
        if r["form"] != "6-K" or r["accession"] in answers or not r.get("filed"):
            continue
        filed = date.fromisoformat(r["filed"][:10])
        if filed < since:
            continue
        try:
            docs = documents(sec.full_submission(str(cik), r["accession"]))
        except Exception as exc:  # noqa: BLE001 - one filing must not stop the run
            print(f"[sixk-dates] {cik} {r['accession']}: {str(exc)[:120]}", flush=True)
            continue
        cands = period_candidates(filed, month)
        if not docs or not worth_asking(docs) or not cands:
            answers[r["accession"]] = {"releases_results": 0.0, "period_end": None,
                                       "period_confidence": 0.0, "questions": QUESTIONS_VERSION}
        else:
            try:
                resp = ask(client, build_state(company, docs), questions(cands))
            except Exception as exc:  # noqa: BLE001
                print(f"[sixk-dates] {cik} {r['accession']}: jev {str(exc)[:120]}", flush=True)
                continue
            answers[r["accession"]] = answer_of(resp, cands)
        fresh += 1
        if fresh % 20 == 0:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(answers))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(answers))
    return answers


def client():  # pragma: no cover - network
    import os

    import httpx

    key = os.environ.get("TYPESAFE_API_KEY", "")
    if not key:
        return None
    return httpx.Client(headers={"Authorization": f"Bearer {key}"},
                        timeout=httpx.Timeout(60, connect=15))
