"""ECB FX parser: gesmes XML -> EUR-based rate rows (daily + history shapes)."""
from __future__ import annotations

from src.ingest.fx import parse_ecb_xml

DAILY = """<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01"
 xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
 <gesmes:subject>Reference rates</gesmes:subject>
 <Cube>
  <Cube time="2026-07-16">
   <Cube currency="USD" rate="1.0850"/>
   <Cube currency="JPY" rate="163.20"/>
   <Cube currency="GBP" rate="0.8410"/>
  </Cube>
 </Cube>
</gesmes:Envelope>
"""

HIST = """<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01"
 xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
 <Cube>
  <Cube time="2026-07-16"><Cube currency="USD" rate="1.0850"/></Cube>
  <Cube time="2026-07-15"><Cube currency="USD" rate="1.0830"/></Cube>
 </Cube>
</gesmes:Envelope>
"""


def test_daily_parses_all_currencies_as_eur_based():
    rows = parse_ecb_xml(DAILY)
    assert len(rows) == 3
    usd = next(r for r in rows if r["quote"] == "USD")
    assert usd == {"base": "EUR", "quote": "USD", "dt": "2026-07-16", "rate": 1.0850}


def test_history_yields_a_row_per_day_per_currency():
    rows = parse_ecb_xml(HIST)
    assert len(rows) == 2
    assert {r["dt"] for r in rows} == {"2026-07-16", "2026-07-15"}
    assert all(r["base"] == "EUR" and r["quote"] == "USD" for r in rows)


def test_non_numeric_rate_is_skipped():
    xml = DAILY.replace('rate="163.20"', 'rate="N/A"')
    assert len(parse_ecb_xml(xml)) == 2   # JPY dropped, USD+GBP kept
