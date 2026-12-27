"""The President's trades: OGE Form 278-T, from the Office of Government Ethics.

The forms are published as scans. Some carry a text layer an OCR program left,
and it is noisy: "sale" reads "salo", "$" reads "S". So a row is used only when
every part of it can be read for certain: a type, a real date, and an amount
that is one of the form's own ranges. The rest are counted, and the count shown.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

#: The amounts the form allows: low to high.
RANGES = {1001: 15000, 15001: 50000, 50001: 100000, 100001: 250000, 250001: 500000, 500001: 1000000,
          1000001: 5000000, 5000001: 25000000, 25000001: 50000000}
_SIDE = {"purchase": "buy", "sale": "sell", "exchange": "exchange"}
_ROW = re.compile(
    r"^\W{0,3}(?P<n>\d{1,4})\W{0,2}\s+(?P<name>\S.*?)\W+(?P<side>[A-Za-z]{4,9})\W{1,4}"
    r"(?P<date>\d{1,2}\s?/\s?\d{1,2}\s?/\s?(?:20)?\d{2})\b(?P<rest>.*)$")
#: Something that looks like a row even if it cannot be read: a line number and a slashed date.
_LIKE = re.compile(r"^\W{0,3}\d{1,4}\W{0,2}\s+\S.*\d\s?/\s?\d{1,2}\s?/\s?\d{2}")
_BOND = re.compile(r"\b(REV|GO|BDS?|SER|DUE|AUTH|MUN|SCH DIST|CNTY|NOTES?|NTS|DEB|HSG|PERP|PFD|MONEY (?:MARKET )?FUND|UTIL SYS|MTN|B/E|TREAS)\b|\d\.\d+\s?%|%")


def _distance(a: str, b: str) -> int:
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (x != y))
    return row[-1]


def side(word: str) -> str | None:
    """The transaction type a scanned word stands for, or None. Pure."""
    w = word.lower()
    best = min(_SIDE, key=lambda k: _distance(w, k))
    return _SIDE[best] if _distance(w, best) <= (1 if best == "sale" else 2) else None


def amount(text: str) -> tuple[int, int | None] | None:
    """The form's range a scanned amount stands for: both ends must be read and
    belong together. Pure."""
    t = re.sub(r"(?<=[\d.,\s$S])[Oo](?=[\dOo])", "0", text)
    t = re.sub(r"(?<=\d)[.,\s]+(?=\d{3}(?!\d))", "", t)
    nums = [int(x) for x in re.findall(r"\d{4,9}", t)]
    if len(nums) == 2 and RANGES.get(nums[0]) == nums[1]:
        return nums[0], nums[1]
    if len(nums) == 1 and nums[0] in (50000000, 50000001) and re.search(r"over", t, re.I):
        return 50000001, None
    return None


def read(text: str, filed: date) -> tuple[list[dict], int]:
    """(trades, rows seen but not read for certain) of a form's text. Pure."""
    rows, unread = [], 0
    for raw in text.splitlines():
        line = raw.strip()
        m = _ROW.match(line)
        way, traded, span = None, None, None
        if m:
            way, span = side(m["side"]), amount(m["rest"])
            mo, d, y = (int(x) for x in re.split(r"\s?/\s?", m["date"]))
            try:
                traded = date(y + 2000 if y < 100 else y, mo, d)
            except ValueError:
                traded = None
            # A trade is reported within weeks; a year out is a misread digit.
            if traded and not filed - timedelta(days=400) <= traded <= filed:
                traded = None
        if m and way and traded and span:
            name = re.sub(r"\s+", " ", m["name"]).strip(" .,-|·•")
            rows.append({"line": int(m["n"]), "asset": name, "kind": kind(name),
                         "side": way, "traded": traded, "low": span[0], "high": span[1]})
        elif _LIKE.match(line):
            unread += 1
    return rows, unread


_WORTH = r"\$[\d,]+ ?- ?\$[\d,]+|Over \$[\d,]+|None \(or less than \$1,001\)"
_HELD = re.compile(rf"^(?P<n>\d+(?:\.\d+)*)\s+(?P<name>\S.*?)\s+(?:N/A|Yes|No)\s+(?P<value>{_WORTH})(?:\s|$)")
_TRADED = re.compile(r"^(?P<n>\d+)\s+(?P<name>\S.*?)\s+(?P<side>purchase|sale|exchange)\s+(?P<date>\d{1,2}/\d{1,2}/\d{4})\s+(?P<amount>.*)$",
                     re.I)


_TRADE_LIKE = re.compile(r"^\d+\s+\S.*\b(purchase|sale|exchange)\b.*\d/\d", re.I)


def annual(text: str) -> tuple[list[dict], list[dict], int]:
    """(holdings, trades, trades that could not be read) of a yearly report, Form 278e, which is typed and not
    scanned: Part 6 lists what was held at the year's end, Part 7 the year's
    trades. The same stock in several accounts is several rows. Pure."""
    held, traded, unread = [], [], 0
    for i, raw in enumerate(text.splitlines()):
        line = raw.strip()
        if m := _TRADED.match(line):
            span = amount(m["amount"])
            mo, d, y = (int(x) for x in m["date"].split("/"))
            try:
                day = date(y, mo, d)
            except ValueError:
                span = None
            if not span:
                unread += 1
            else:
                traded.append({"line": i, "asset": m["name"], "kind": kind(m["name"]), "side": _SIDE[m["side"].lower()],
                               "traded": day, "low": span[0], "high": span[1]})
        elif (m := _HELD.match(line)) and not m["value"].startswith("None") and (span := amount(m["value"])):
            held.append({"line": i, "asset": m["name"], "kind": kind(m["name"]), "low": span[0], "high": span[1]})
        elif _TRADE_LIKE.match(line):
            unread += 1
    return held, traded, unread


def merge(ocr: tuple[list[dict], int], layer: tuple[list[dict], int]) -> tuple[list[dict], int]:
    """Two readings of the same scan, ours and the one the file came with. A row
    they read differently is not used; one only the other has is added, unless
    ours holds it under a misread line number. Pure."""
    ours, theirs = ({r["line"]: r for r in rows} for rows in (ocr[0], layer[0]))

    def same(r):
        return r["side"], r["traded"], r["low"], name_key(r["asset"])[:5]

    out = [r for n, r in ours.items() if n not in theirs or same(r)[:3] == same(theirs[n])[:3]]
    spare: dict[tuple, int] = {}
    for n, r in ours.items():
        if n not in theirs:
            spare[same(r)] = spare.get(same(r), 0) + 1
    for n, r in theirs.items():
        if n in ours:
            continue
        if spare.get(same(r)):
            spare[same(r)] -= 1
        else:
            out.append(r)
    seen = max(len(ocr[0]) + ocr[1], len(layer[0]) + layer[1], len(out))
    return sorted(out, key=lambda r: r["line"]), seen - len(out)


def trump_media(text: str) -> int | None:
    """The Trump Media shares in the President's trust, which the report states
    in words and not in the table. Pure."""
    m = re.search(r"all\s+([\d,]{9,})\s+shares\s+of\s+Common\s+Stock\s+of\s+Trump\s+Media", text)
    return int(m[1].replace(",", "")) if m else None


# --- reading the pictures -------------------------------------------------------

def _runs(dark, n: int):
    """Pixels inside an unbroken dark run at least `n` long, along the rows."""
    import numpy as np

    c = np.pad(np.cumsum(dark, 1, dtype=np.int32), ((0, 0), (1, 0)))
    if dark.shape[1] <= n:
        return np.zeros_like(dark)
    full = (c[:, n:] - c[:, :-n]) >= n * 0.97
    f = np.pad(np.cumsum(full, 1, dtype=np.int32), ((0, 0), (n, n - 1)), mode="edge")
    f[:, :n] = 0
    return (f[:, n:] - f[:, :-n]) > 0


def ocr(pdf: bytes, dpi: int = 300) -> str:
    """The scan's text by Tesseract, once the table's ruled lines are rubbed out:
    with them in, it reads almost nothing. Empty when Tesseract is not there."""
    import shutil
    import subprocess

    import numpy as np
    import pypdfium2
    from PIL import Image

    if not shutil.which("tesseract"):
        return ""
    import io
    import os
    from concurrent.futures import ThreadPoolExecutor

    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}

    def read_png(png: bytes) -> str:
        return subprocess.run(["tesseract", "-", "-", "--psm", "6", "-l", "eng"], input=png, env=env, capture_output=True,
                              timeout=180, check=False).stdout.decode("utf8", "ignore")

    # Pages are drawn one at a time (the PDF library is not thread-safe) and
    # read four at a time.
    jobs = []
    with ThreadPoolExecutor(4) as pool:
        for page in pypdfium2.PdfDocument(pdf):
            g = np.array(page.render(scale=dpi / 72).to_pil().convert("L"))
            dark = g < 170
            rule = _runs(dark, 140) | _runs(dark.T, 75).T
            wide = rule.copy()
            for s in (1, 2):
                wide[s:] |= rule[:-s]
                wide[:-s] |= rule[s:]
                wide[:, s:] |= rule[:, :-s]
                wide[:, :-s] |= rule[:, s:]
            g[wide] = 255
            buf = io.BytesIO()
            Image.fromarray(g).save(buf, "PNG", compress_level=1)
            jobs.append(pool.submit(read_png, buf.getvalue()))
        return "\n".join(j.result() for j in jobs)


def kind(name: str) -> str:
    return "bond" if _BOND.search(name.upper()) else "stock"


_DROP = {"INC", "CORP", "CO", "COMPANY", "LTD", "PLC", "LP", "LLC", "THE", "COM", "COMMON", "STOCK", "CLASS", "CL", "EQUITY",
         "NEW", "ADR", "SPONSORED", "ORD", "SHS", "HLDGS", "HLDG", "HOLDINGS", "HOLDING", "GROUP", "GRP", "CORPORATION", "DEL", "F", "EQU", "REIT", "TR",
         "UNSOLICITED", "SOLICITED", "PUBLIC", "LIMITED", "I", "IP", "SER", "SA", "NV", "AG", "ORDINARY", "SHARES", "CAP", "STK"}


#: Names no fund filing spells this way.
ALIASES = {"SPDR PORTFOLIO S&P 500 ETF": "SPYM", "ISHARES EXPANDED TECH SECTOR ETF": "IGM",
           "VANGUARD CONSUMER DISCRETIONARY ETF": "VCR", "INVESCO S&P 500 QUALITY": "SPHQ", "BLUE OWL CAP CORP": "OBDC",
           "SPDR PORTFOLIO HIGH YIELD BOND ETF": "SPHY", "ROYAL CARIBBEAN CRUISES": "RCL", "ROSS STORES": "ROST",
           "WILLIS TOWERS WATSON": "WTW"}


def name_key(name: str) -> str:
    """A company name without its legal dress, to match one spelling with
    another. The share class stays: GOOG is not GOOGL. Pure."""
    name = re.sub(r"\bCL([ABC])\b", r"CL \1", re.sub(r"[.'’]", "", name.upper()))
    words = re.sub(r"[^A-Z0-9 ]", " ", name).split()
    cls = next((b for a, b in zip(words, words[1:], strict=False) if a in ("CL", "CLASS") and b in ("A", "B", "C")), "")
    kept = [w for w in words if w not in _DROP and not (len(w) == 1 and w == cls)]
    return "".join(kept) + (f"/{cls}" if cls else "")


def tickers(names: dict[str, tuple[str, float]]):
    """A look-up from a scanned name to a ticker. `names` are the issuers' names
    as fund filings write them, each with its ticker and its weight; a key that
    two companies share is left out. Pure."""
    by: dict[str, dict[str, float]] = {}
    for name, (symbol, weight) in names.items():
        k = name_key(name)
        for key in {k, k.split("/")[0]}:
            if len(key) >= 3:
                by.setdefault(key, {}).setdefault(symbol, 0)
                by[key][symbol] += weight
    sure = {k: max(v, key=v.get) for k, v in by.items() if max(v.values()) >= 0.9 * sum(v.values())}

    def find(name: str) -> str:
        # What a scan makes of a letter: 1QVIA, 0 REILLY, HLOGS.
        name = re.sub(r"^1(?=[A-Z]{2})", "I", re.sub(r"^0(?=[ -]?[A-Z]{3})", "O", name)).replace("HLOGS", "HLDGS")
        upper = re.sub(r"\s+", " ", name.upper())
        if hit := next((s for a, s in ALIASES.items() if a in upper), ""):
            return hit
        if m := re.match(r"(3M CO|HP INC|[1I]BM CORP)\b", upper):
            return {"3": "MMM", "H": "HPQ"}.get(m[1][0], "IBM")
        k = name_key(name)
        # Some lists lose their spaces: TESLAMOTORSINC.
        glued = re.sub(r"(INC|CORP|CORPORATION|CO|COMPANY|PLC|LTD|COM|HLDGS?|HLDGSINC)(CL[AB])?$", "", re.sub(r"^THE", "", k))
        plain = "" if re.search(r"/[BC]$", k) else k.split("/")[0]
        return sure.get(k) or sure.get(plain) or (sure.get(glued, "") if len(glued) >= 4 else "")

    return find
