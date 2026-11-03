"""Pins the news feed's sources (spec §12): every host the news code names is an allowed
official source, the GDELT Project or the Gemini API, and the press-release wires and FRED
appear nowhere in src/."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NEWS = ROOT / "src" / "news"

ALLOWED = {
    "sec.gov", "www.sec.gov", "efts.sec.gov",
    "api.bls.gov", "www.bls.gov", "bls.gov",
    "apps.bea.gov", "www.bea.gov", "bea.gov",
    "www.federalreserve.gov", "federalreserve.gov",
    "api.fiscaldata.treasury.gov", "fiscaldata.treasury.gov",
    "data.gdeltproject.org", "www.gdeltproject.org", "gdeltproject.org",
    "generativelanguage.googleapis.com",
}
FORBIDDEN = ("businesswire.com", "prnewswire.com", "globenewswire.com",
             "fred.stlouisfed.org", "api.stlouisfed.org")
_HOST = re.compile(r"https?://([A-Za-z0-9.-]+)")


def test_news_code_names_only_allowed_hosts():
    files = sorted(NEWS.glob("*.py"))
    assert files, f"no news modules under {NEWS}"
    hosts = {(p.name, h.lower().rstrip(".")) for p in files for h in _HOST.findall(p.read_text())}
    assert hosts, "no host literals found: the scan is not reading the news code"
    assert sorted((f, h) for f, h in hosts if h not in ALLOWED) == []


def test_no_code_anywhere_names_an_excluded_source():
    files = sorted((ROOT / "src").rglob("*.py"))
    assert files
    hits = [(str(p.relative_to(ROOT)), h) for p in files for h in FORBIDDEN if h in p.read_text()]
    assert hits == []


MACRO_ALLOWED = {"home.treasury.gov", "www.federalreserve.gov", "api.bls.gov", "apps.bea.gov",
                 "api.census.gov", "oui.doleta.gov"}


def test_macro_series_names_only_allowed_hosts():
    """The macro series module (spec 2026-11-03 §3) reads only the agencies' own hosts."""
    text = (ROOT / "src" / "ingest" / "macro_series.py").read_text()
    hosts = {h.lower().rstrip(".") for h in _HOST.findall(text)}
    assert hosts, "no host literals found: the scan is not reading the macro module"
    assert sorted(hosts - MACRO_ALLOWED) == []
