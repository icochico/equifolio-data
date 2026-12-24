"""A 6-K's statements printed only as pictures, read into tables.

Since its second-quarter 2025 6-K, ASML has filed its financial statements
exhibit (EX-99.3) as twelve JPEG slides: the HTML around them holds no table,
so `sixk_statements` found nothing to read, and the balance sheet and cash
flow on file stopped at the 20-F's December 2025. Only the press release's
summary table is text, and it carries five lines.

Each statement page is transcribed by Claude into rows of printed cells, then
put back into the filing as an HTML table, so it reaches the readers exactly
as a text exhibit would. Nothing is trusted on the transcription alone:

* every figure a page is read to print must also be in the text the filing
  agent hid under that page (Workiva writes each slide's words in 1-point
  white type); a table holding a figure the page does not print is dropped
  whole. A page with no hidden text gets no such check;
* the tables then meet the same proofs as any 6-K's (`sixk_statements`): a
  row is a field only where it prints that field's audited 20-F figure, and a
  column is a quarter only where its revenue is the one the release proved.

A transcription is kept in bronze beside the filing, so a page is read once.
Pages read per run are capped (`PAGES_PER_RUN`); the reader is off without an
Anthropic API key.
"""
from __future__ import annotations

import base64
import json
import os
import re
from dataclasses import dataclass
from html import escape, unescape

#: The model that reads the pages.
MODEL = "claude-opus-5-6"
#: Pages a run may read: a backfill over every foreign filer must not turn
#: into an open-ended bill. Each page is a request.
PAGES_PER_RUN = int(os.environ.get("SIXK_IMAGE_PAGES_PER_RUN", "300"))
#: Pages one document may send: a statements exhibit is about a dozen slides.
MAX_PAGES = 16
#: Changing the reading changes this, and documents are read again.
VERSION = "2026-12-10"

_IMG = re.compile(r"<img\b[^>]*?\bsrc\s*=\s*[\"']?([^\"'\s>]+)", re.I)
_TAG = re.compile(r"<[^>]+>")
_STATEMENT = re.compile(
    r"balance\s+sheets?|statements?\s+of\s+(?:financial\s+position|cash\s+flows?|operations|"
    r"income|profit\s+or\s+loss|comprehensive\s+income)|cash\s+flow\s+statements?|"
    r"income\s+statements?", re.I)
#: A financial figure as printed: "5,553.8", "(3,635.7)", "1,234". Page
#: numbers and years are not.
_FIGURE = re.compile(r"\(?\d{1,3}(?:,\d{3})+(?:\.\d+)?\)?|\(?\d+\.\d+\)?")
#: A cell that is a figure and nothing else.
_CELL_NUMBER = re.compile(r"^\(?\s*-?\s*(?:US\$|€|\$|£|¥)?\s*\d[\d,]*(?:\.\d+)?\s*\)?\s*%?$")
#: Figures a page's hidden text must print before it is read as a statement.
MIN_FIGURES = 20


@dataclass(frozen=True)
class Page:
    image: str
    #: The words the filing agent hid under the image; "" where there are none.
    text: str


def _text(html: str) -> str:
    return re.sub(r"\s+", " ", unescape(_TAG.sub(" ", html))).strip()


def pages(html: str) -> list[Page]:
    """Each local image of a document, in order, with the text that follows it
    up to the next image."""
    found = [(m.start(), m.group(1)) for m in _IMG.finditer(html)]
    out = []
    for i, (at, src) in enumerate(found):
        if "/" in src or ":" in src:
            continue  # not one of the filing's own files
        end = found[i + 1][0] if i + 1 < len(found) else len(html)
        out.append(Page(src, _text(html[at:end])))
    return out


def image_documents(names: list[str]) -> list[str]:
    """The HTML documents of a filing that wrap a run of their own images
    ("financial_statementsxusx.htm" over "financial_statementsxusx001.jpg" ...):
    a filing index says this without a document being opened."""
    out = []
    for name in names:
        stem, dot, ext = name.rpartition(".")
        if not dot or ext.lower() not in ("htm", "html"):
            continue
        own = re.compile(re.escape(stem) + r"\d{2,4}\.(?:jpe?g|png|gif)", re.I)
        run = [n for n in names if own.fullmatch(n)]
        if len(run) >= 3:
            out.append(name)
    return out


def _figures(text: str) -> set[str]:
    return {_plain(m.group()) for m in _FIGURE.finditer(text)}


def _plain(cell: str) -> str:
    """A figure's digits as printed, without sign, grouping or symbol."""
    return re.sub(r"[^\d.]", "", cell).strip(".")


def statement_pages(doc: list[Page]) -> list[Page]:
    """The pages worth reading: where the hidden text says a page is a
    statement and prints its figures. A document with no hidden text at all
    cannot say, and every page is read, up to `MAX_PAGES`."""
    if not any(p.text for p in doc):
        return doc[:MAX_PAGES]
    return [p for p in doc
            if _STATEMENT.search(p.text) and len(_figures(p.text)) >= MIN_FIGURES][:MAX_PAGES]


_TITLED = re.compile(r"financial\s*statements?|statements?\s*of\s*(?:operations|income|financial)", re.I)


def is_statements_document(html: str, name: str = "") -> bool:
    """A document of images with no table of its own that calls itself the
    financial statements, by its file name or its first page. A results 6-K
    also carries a slide deck and, at the half year, a statutory report under
    IFRS: ASML's both print statement pages, rounded or under other rules, and
    read beside the US GAAP statements they made every line they disagree on
    "disputed" — June's total assets were lost to them."""
    if re.search(r"<table\b", html, re.I):
        return False
    doc = pages(html)
    if not doc or not statement_pages(doc):
        return False
    title = re.sub(r"[^a-z]", " ", name.lower().rsplit(".", 1)[0]) + " " + doc[0].text[:200]
    return bool(_TITLED.search(title) or _TITLED.search(re.sub(r"[_\-\s]", "", name)))


def verified(tables: list[list[list[str]]], page: Page) -> list[list[list[str]]]:
    """The tables whose every figure the page's hidden text prints. With no
    hidden text, every table (the statement proofs downstream still apply)."""
    if not page.text:
        return tables
    printed = {_plain(t) for t in re.findall(r"\d[\d,]*(?:\.\d+)?", page.text)}
    out = []
    for t in tables:
        cells = [c for row in t for c in row if _CELL_NUMBER.match(c.strip()) and _plain(c)]
        if cells and all(_plain(c) in printed for c in cells):
            out.append(t)
    return out


def to_html(tables: list[list[list[str]]], page: Page) -> str:
    """A page's tables as HTML, with its hidden words before them: the unit
    line ("€, in millions") is read from the words, not from the tables."""
    out = [f"<div><p>{escape(page.text)}</p>"]
    for t in tables:
        out.append("<table>")
        for row in t:
            out.append("<tr>" + "".join(f"<td>{escape(c)}</td>" for c in row) + "</tr>")
        out.append("</table>")
    out.append("</div>")
    return "\n".join(out)


# ---------------------------------------------------------------- the reader

PROMPT = """This image is one page of a company's financial statements, filed with the SEC.
Transcribe every table on the page exactly as printed.

- One entry in "tables" per table; one list per printed row, top to bottom.
- Start each table with its header rows: the period headings ("Three months ended",
  "Nine months ended"), the dates and years, and any unit line such as
  "(Unaudited, €, in millions, except per share data)".
- A heading that spans several columns is repeated in each column it spans, so
  every row of a table has the same number of cells.
- The first cell of a row is its label, as printed. Then one cell per column.
- Copy each figure exactly as printed: keep parentheses, commas, decimal points,
  minus signs and dashes. Never compute, round, convert or infer a figure.
- A cell that is blank on the page is "".
- If the page has no table, return {"tables": []}."""

SCHEMA = {
    "type": "object",
    "properties": {
        "tables": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"rows": {"type": "array", "items": {
                    "type": "array", "items": {"type": "string"}}}},
                "required": ["rows"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["tables"],
    "additionalProperties": False,
}

_MEDIA = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif"}


def client():  # pragma: no cover - network
    """A Claude client, or None when nobody asked for AI or no key is set
    (reader off; see `src/ai.py`)."""
    from src import ai

    return ai.claude()


def parse_reply(text: str) -> list[list[list[str]]]:
    """The tables of a reply, each a list of rows of strings."""
    data = json.loads(text)
    out = []
    for t in data.get("tables", []):
        rows = [[str(c) for c in r] for r in t.get("rows", []) if isinstance(r, list)]
        if rows:
            out.append(rows)
    return out


def read_page(api, image: bytes, name: str) -> list[list[list[str]]]:  # pragma: no cover - network
    """One page's tables, as Claude reads them."""
    media = _MEDIA.get(name.rsplit(".", 1)[-1].lower(), "image/jpeg")
    resp = api.messages.create(
        model=MODEL,
        max_tokens=16000,
        output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": media,
                                         "data": base64.standard_b64encode(image).decode()}},
            {"type": "text", "text": PROMPT}]}],
    )
    if resp.stop_reason == "schema_enforcement_failed":
        # The reply never took the asked shape; asking again can work, so the
        # document is not marked as read.
        raise ValueError("the reply did not match its schema")
    if resp.stop_reason != "end_turn":
        return []  # a refusal or a cut-off reply is no transcription
    text = next((b.text for b in resp.content if b.type == "text"), "")
    return parse_reply(text) if text else []


class Budget:
    """Pages left to read in this run."""

    def __init__(self, pages: int = PAGES_PER_RUN):
        self.left = pages


_BUDGET = Budget()


def set_budget(pages: int) -> None:
    """Start a run in a process that outlives it."""
    global _BUDGET
    _BUDGET = Budget(pages)


class NotRead(Exception):
    """A document that could not be read this run (the page budget is spent,
    or the API failed): it is tried again on the next, not marked as read."""


def transcribe(html: str, fetch, api, budget: Budget | None = None) -> str | None:
    """A statements document of images as HTML tables, or None when nothing
    on it could be read and verified. `fetch(name) -> bytes` gets one of the
    filing's files. Raises `NotRead` when the run cannot finish the document."""
    budget = budget or _BUDGET
    todo = statement_pages(pages(html))
    if len(todo) > budget.left:
        raise NotRead("page budget spent for this run")  # half a document proves less than none
    out = []
    for page in todo:
        budget.left -= 1
        try:
            tables = read_page(api, fetch(page.image), page.image)
        except Exception as exc:  # noqa: BLE001 - retried next run
            raise NotRead(f"{page.image}: {str(exc)[:160]}") from exc
        kept = verified(tables, page)
        if len(kept) < len(tables):
            print(f"[sixk-images] {page.image}: {len(tables) - len(kept)} table(s) dropped, "
                  "a figure not on the page", flush=True)
        if kept:
            out.append(to_html(kept, page))
    if not out:
        return None
    head = f"<html><body><!-- sixk_images {VERSION} {MODEL} -->\n"
    return head + "\n".join(out) + "\n</body></html>"
