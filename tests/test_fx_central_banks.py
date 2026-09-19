"""Central-bank FX parsers, and translation for currencies outside the ECB set."""
from __future__ import annotations

from src.ingest import fx_central_banks as cb
from src.transform.fx import FxRates


def test_bcra_parses_ars_per_usd():
    txt = ('{"results":[{"fecha":"2025-12-31","detalle":[{"codigoMoneda":"USD",'
           '"tipoCotizacion":1455.0}]}]}')
    assert cb.parse_bcra(txt) == [{"base": "USD", "quote": "ARS", "dt": "2025-12-31", "rate": 1455.0}]


def test_bcrp_parses_spanish_dates_and_skips_holidays():
    txt = ('{"periods":[{"name":"26.Dic.25","values":["n.d."]},'
           '{"name":"31.Dic.25","values":["3.3636"]},{"name":"02.Set.25","values":["3.5"]}]}')
    got = cb.parse_bcrp(txt)
    assert [r["dt"] for r in got] == ["2025-12-31", "2025-09-02"]
    assert got[0]["rate"] == 3.3636


def test_trm_is_stored_at_the_start_of_its_validity():
    txt = '[{"valor":"3757.08","vigenciadesde":"2025-12-31T00:00:00.000","vigenciahasta":"2026-01-02T00:00:00.000"}]'
    assert cb.parse_trm(txt)[0] == {"base": "USD", "quote": "COP", "dt": "2025-12-31", "rate": 3757.08}


def test_nbk_reads_the_usd_rate():
    xml = "<item><title>EUR</title><description>590.1</description><quant>1</quant></item>" \
          "<item><title>USD</title><description>502.57</description><quant>1</quant></item>"
    assert cb.parse_nbk(xml, "2025-12-31")[0]["rate"] == 502.57


def rates():
    return FxRates([
        ("USD", "PEN", "2025-01-02", 3.70), ("USD", "PEN", "2025-12-31", 3.36),
        ("USD", "ARS", "2025-01-02", 1030.0), ("USD", "ARS", "2025-12-31", 1455.0),
    ])


def test_usd_quoted_currency_translates_a_flow_at_the_average():
    """Peru is not hyperinflationary: revenue uses the year's average rate."""
    usd, rate = rates().to_usd(3_530, "PEN", "2025-12-31", "2025-01-01")
    assert round(rate, 6) == round(1 / ((3.70 + 3.36) / 2), 6)


def test_usd_quoted_currency_translates_an_instant_at_the_close():
    usd, rate = rates().to_usd(3_360, "PEN", "2025-12-31")
    assert round(usd, 2) == 1_000.00


def test_hyperinflationary_flows_use_the_closing_rate():
    """IAS 21.42: an Argentine filer has restated to period-end purchasing power
    under IAS 29, so its revenue translates at the closing rate, not the average.
    Averaging would divide restated pesos by rates from when a peso bought more."""
    usd, rate = rates().to_usd(1_455_000, "ARS", "2025-12-31", "2025-01-01")
    assert round(usd, 2) == 1_000.00
    assert round(rate, 8) == round(1 / 1455.0, 8)


def test_hyperinflation_applies_only_from_its_effective_date():
    """Argentina became hyperinflationary for periods ending on or after 1 July 2018."""
    r = FxRates([("USD", "ARS", "2017-01-02", 16.0), ("USD", "ARS", "2017-12-29", 18.0)])
    _, rate = r.to_usd(1, "ARS", "2017-12-31", "2017-01-01")
    assert round(rate, 6) == round(1 / 17.0, 6), "2017 is before IAS 29 applied: average"


def test_ecb_path_is_unchanged_for_eur_quoted_currencies():
    r = FxRates([("USD", "2025-12-31", 1.20), ("CAD", "2025-12-31", 1.50)])
    assert round(r.to_usd(1_500, "CAD", "2025-12-31")[0], 2) == 1_200.00


def test_nightly_rates_sit_beside_the_ecb_file(tmp_path, monkeypatch):
    """The nightly load reads every parquet in dt=<as_of>; the central-bank file
    must land there under its own name, never over the ECB's data.parquet."""
    from src.ingest import fx_central_banks as cb

    monkeypatch.setattr(cb, "FETCHERS", {"PEN": lambda a, b: [cb._row("PEN", "2026-09-17", 3.36)],
                                         "ARS": lambda a, b: (_ for _ in ()).throw(RuntimeError("down"))})
    ecb = tmp_path / "silver" / "fx" / "dt=2026-09-18" / "data.parquet"
    ecb.parent.mkdir(parents=True)
    ecb.write_bytes(b"ecb")
    assert cb.ingest_nightly("2026-09-18", tmp_path) == 1          # ARS outage isolated
    assert ecb.read_bytes() == b"ecb"
    assert (ecb.parent / "part-cb.parquet").exists()
