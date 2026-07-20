"""Schedule 13D/G cover-page parser (boilerplate rows + CUSIP -> symbol)."""
from __future__ import annotations

from src.ingest.activist import filing_type, parse_13dg

# Two reporting persons on the cover; the parser takes the largest stake.
COVER = """<html><body>
<p>(11) AGGREGATE AMOUNT BENEFICIALLY OWNED BY EACH REPORTING PERSON 4,036,163</p>
<p>(13) PERCENT OF CLASS REPRESENTED BY AMOUNT IN ROW (11) 5.63%</p>
<p>(11) AGGREGATE AMOUNT BENEFICIALLY OWNED BY EACH REPORTING PERSON 1,000,000</p>
<p>(13) PERCENT OF CLASS REPRESENTED BY AMOUNT IN ROW (11) 1.40%</p>
<p>SCHEDULE 13D CUSIP No. 844895102</p>
</body></html>"""


def test_filing_type_from_form():
    assert filing_type("SC 13D/A") == "13D"
    assert filing_type("SC 13G") == "13G"


def test_parse_takes_largest_stake_and_resolves_cusip():
    rows = parse_13dg(COVER, filer_name="ICAHN CARL C", form="SC 13D/A",
                      cusip_map={"844895102": "SWX"})
    assert len(rows) == 1
    r = rows[0]
    assert r["symbol"] == "SWX"          # resolved from CUSIP
    assert r["filer_name"] == "ICAHN CARL C"
    assert r["filing_type"] == "13D"
    assert r["pct_of_class"] == 5.63     # the larger of 5.63 / 1.40
    assert r["shares"] == 4036163.0


def test_no_percent_row_yields_no_rows():
    assert parse_13dg("<html>no cover here</html>", filer_name="X",
                      form="SC 13G", cusip_map={}) == []
