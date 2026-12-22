"""GET /v1/compare-overlap: each company's market and region mix and every
pair's overlap figures (markets, regions, holders, correlation, named rivals,
ETFs holding both, description similarity)."""
from __future__ import annotations

import math
from datetime import date, timedelta

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from src.api import auth, deps, keys  # noqa: E402
from src.api.main import app  # noqa: E402
from src.api.routes import data as data_routes  # noqa: E402
from src.ingest import iex_hist  # noqa: E402
from src.transform import compare_overlap as co  # noqa: E402
from src.transform.segment_markets import WHOLE, Split  # noqa: E402

# ── pure assembly ────────────────────────────────────────────────────────────

NVDA_SPLIT = Split("product", [("Data Center", 897.0), ("Gaming", 89.0), ("Automotive", 14.0)],
                   1000.0, date(2026, 1, 25), "USD")
NVDA_MAP = {("product", "Data Center"): "AI & data center", ("product", "Gaming"): "PC & gaming",
            ("product", "Automotive"): "Embedded & auto chips"}


def test_company_entry_mapped_sums_dollars_by_market():
    split = Split("segment", [("Client", 300.0), ("Gaming", 120.0), ("Data Center", 580.0)],
                  1000.0, date(2025, 12, 27), "USD")
    mapping = {("segment", "Client"): "PC & gaming", ("segment", "Gaming"): "PC & gaming",
               ("segment", "Data Center"): "AI & data center",
               # a stale row for a label the filing no longer reports, and the
               # other split's row: neither may count
               ("segment", "Enterprise"): "Cloud & infrastructure software",
               ("product", "Client"): "Consumer devices"}
    c = co.company_entry("AMD", 2488, split, mapping, None)
    assert c["status"] == "mapped" and c["split_kind"] == "segment"
    assert c["fiscal_period_end"] == "2025-12-27"
    assert c["markets"]["PC & gaming"] == {"share": pytest.approx(0.42), "dollars": 420.0}
    assert set(c["markets"]) == {"PC & gaming", "AI & data center"}
    assert c["regions"] == {} and c["regions_period_end"] is None


def test_company_entry_without_split_or_mapping():
    none = co.company_entry("JPM", 19617, None, {}, None)
    assert none["status"] == "no_segment_data" and none["markets"] == {}
    assert none["split_kind"] is None and none["fiscal_period_end"] is None
    partial = {k: v for k, v in NVDA_MAP.items() if k[1] != "Automotive"}
    pending = co.company_entry("NVDA", 1045810, NVDA_SPLIT, partial, None)
    assert pending["status"] == "pending" and pending["markets"] == {}
    assert pending["split_kind"] == "product"
    unknown = co.company_entry("ZZZZ", None, None, {}, None)
    assert unknown["status"] == "no_segment_data" and unknown["cik"] is None


def _entry(split, mapping, usd=1.0):
    return co.company_entry("X", 1, split, {(split.kind, k): v for k, v in mapping.items()},
                            None, usd)


def test_revenue_the_split_leaves_unnamed_is_unsplit_past_two_percent():
    lines = [("A", 60.0), ("B", 33.0)]
    m = {"A": "Banking", "B": "Insurance"}
    c = _entry(Split("segment", lines, 100.0, date(2025, 12, 31), "USD"), m)
    assert c["markets"]["Unsplit"]["share"] == pytest.approx(0.07)
    assert "Unsplit" not in _entry(Split("segment", lines, 94.0, date(2025, 12, 31), "USD"),
                                   m)["markets"]


def test_a_company_with_no_split_counts_when_it_is_in_one_market():
    whole = Split("whole", [(WHOLE, 100.0)], 100.0, date(2025, 12, 31), "USD")
    c = _entry(whole, {WHOLE: "Advertising"})
    assert (c["status"], c["split_kind"]) == ("mapped", "whole")
    c = _entry(whole, {WHOLE: "Unsplit"})
    assert c["status"] == "no_segment_data" and c["markets"] == {}


def test_dollars_are_converted_or_absent_never_in_local_currency():
    """TSMC reports 3.8 trillion in Taiwan dollars."""
    twd = Split("product", [("Wafer", 3000.0)], 3000.0, date(2025, 12, 31), "TWD")
    m = {"Wafer": "Chip manufacturing & equipment"}
    assert _entry(twd, m, 0.03)["markets"]["Chip manufacturing & equipment"] == {
        "share": 1.0, "dollars": pytest.approx(90.0)}
    assert _entry(twd, m, None)["markets"]["Chip manufacturing & equipment"]["dollars"] is None


def test_region_mix_keeps_broad_regions_by_name():
    mix = co.region_mix([("United States", 40.0), ("China", 20.0), ("Hong Kong", 10.0),
                         ("Asia Pacific", 30.0)])
    assert mix == {"United States": pytest.approx(0.4), "China and Hong Kong": pytest.approx(0.3),
                   "Asia Pacific": pytest.approx(0.3)}


def test_common_quarter_skips_a_quarter_still_being_filed():
    nvda = {date(2026, 9, 30): 6026, date(2026, 6, 30): 6000, date(2026, 12, 31): 300}
    amd = {date(2026, 9, 30): 4113, date(2026, 6, 30): 4000, date(2026, 12, 31): 2500}
    assert co.common_quarter(co.reported_quarters(nvda), co.reported_quarters(amd)) == \
        date(2026, 9, 30)
    assert co.common_quarter(co.reported_quarters({}), co.reported_quarters(amd)) is None


def test_holders_entry():
    h = co.holders_entry(6026, 4113, 3984, date(2026, 9, 30))
    assert h["jaccard"] == pytest.approx(3984 / 6155) and h["quarter"] == "2026-09-30"
    assert (h["a"], h["b"], h["both"]) == (6026, 4113, 3984)


def _bars(f, n=140, end=date(2026, 12, 18)):
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return [(d, f(i)) for i, d in enumerate(out[::-1])]


def test_correlation_counts_paired_returns():
    a = _bars(lambda i: 100 * math.exp(0.01 * math.sin(i / 3)))
    c = co.correlation(a, a)
    assert c["value"] == pytest.approx(1.0) and c["days"] == 139
    assert co.correlation(a, []) is None
    assert co.correlation(a[:5], a[:5]) is None  # too few to mean anything


def test_etf_overlap_top_five_holding_both_by_combined_weight():
    held_a = {f"S{i}": (f"Fund {i}", float(i)) for i in range(8)}
    held_a["ONLY_A"] = ("Only A", 50.0)
    held_b = {f"S{i}": (f"Fund {i}", 1.0) for i in range(8)}
    out = co.etf_overlap(held_a, held_b)
    assert [f["fund"] for f in out] == ["Fund 7", "Fund 6", "Fund 5", "Fund 4", "Fund 3"]
    assert out[0] == {"fund": "Fund 7", "weight_a": 7.0, "weight_b": 1.0}


def test_issuer_descriptions_newest_usable_per_cik():
    good = " ".join(f"word{chr(97 + i)}{chr(97 + j)}" for i in range(6) for j in range(6))
    rows = [(1, good, date(2025, 1, 1)), (1, "Too short.", date(2026, 1, 1)),
            (2, good + " extra", date(2024, 1, 1)), (2, good, date(2026, 1, 1))]
    assert co.issuer_descriptions(rows) == {1: good, 2: good}


# ── the route ────────────────────────────────────────────────────────────────

CIK = {"NVDA": 1045810, "AMD": 2488, "GOOG": 1652044, "GOOGL": 1652044, "JPM": 19617,
       "XYZ": 999, "XYZB": 999}
PE = "2026-01-25"
SPLITS = {
    1045810: ("product", {"Data Center": 897.0, "Gaming": 89.0, "Automotive": 14.0}),
    2488: ("segment", {"Data Center": 480.0, "Client": 300.0, "Gaming": 120.0, "Embedded": 100.0}),
    1652044: ("segment", {"Google Services": 700.0, "Google Cloud": 300.0}),
    999: ("segment", {"Widgets": 600.0, "Gadgets": 400.0}),
}
MAPPINGS = [
    (1045810, "product", "Data Center", "AI & data center"),
    (1045810, "product", "Gaming", "PC & gaming"),
    (1045810, "product", "Automotive", "Embedded & auto chips"),
    (2488, "segment", "Data Center", "AI & data center"),
    (2488, "segment", "Client", "PC & gaming"),
    (2488, "segment", "Gaming", "PC & gaming"),
    (2488, "segment", "Embedded", "Embedded & auto chips"),
    (1652044, "segment", "Google Services", "Advertising"),
    (1652044, "segment", "Google Cloud", "Cloud & infrastructure software"),
]


GEO = {1045810: {"United States": 500.0, "Taiwan": 300.0, "China": 200.0},
       2488: {"United States": 400.0, "Taiwan": 350.0, "Japan": 250.0}}


def _year(cik):
    """One issuer's rows as `queries.overlap_annual_breakdown` selects them."""
    if cik not in SPLITS:
        return []
    kind, parts = SPLITS[cik]

    def row(k, label, v):
        return (cik, "acc-1", "10-K", date(2026, 2, 20), label, k,
                f"x:{label.replace(' ', '')}Member" if label else "", "", "", v * 1e6, "Revenues",
                date(2025, 1, 27), date(2026, 1, 25), 12, "USD", 1e6)

    return ([row("total", "", 1000.0)] + [row(kind, x, v) for x, v in parts.items()]
            + [row("geography", x, v) for x, v in GEO.get(cik, {}).items()])


FILERS = [("NVDA", date(2026, 9, 30), 6026), ("NVDA", date(2026, 6, 30), 6000),
          ("AMD", date(2026, 9, 30), 4113), ("AMD", date(2026, 6, 30), 4000)]
NAMED = [(1045810, 2488, 4), (2488, 50863, 2)]  # NVIDIA names AMD; AMD names Intel
ETFS = ([(f"S{i}", f"Fund {i}", "NVDA", float(10 - i)) for i in range(7)]
        + [(f"S{i}", f"Fund {i}", "AMD", 1.0) for i in range(7)]
        + [("SX", "Only NVDA", "NVDA", 40.0)])
_WORDS = [f"term{chr(97 + i)}{chr(97 + j)}" for i in range(8) for j in range(8)]
DOCS = [(1045810, " ".join(_WORDS[:40]), date(2026, 2, 20)),
        (2488, " ".join(_WORDS[20:60]), date(2026, 2, 1))]
TERMS = {t: 2 for t in _WORDS}


def _cal(n=140):
    out, d = [], date.today()
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


CAL = _cal()
BARS = ([("NVDA", d, 100 * math.exp(0.01 * math.sin(i / 3) + 0.001 * i)) for i, d in enumerate(CAL)]
        + [("AMD", d, 50 * math.exp(0.02 * math.cos(i / 5))) for i, d in enumerate(CAL)])


class _Res:
    def __init__(self, rows):
        self.result_rows = rows


class _FakeCH:
    def __init__(self):
        self.calls = []

    def query(self, sql, parameters=None):
        p = parameters or {}
        self.calls.append((sql, p))
        if "eod_bars_iex" in sql:
            return _Res([b for b in BARS if b[0] in set(p["syms"])])
        if "corporate_actions" in sql:
            return _Res([])
        if "FROM revenue_breakdown" in sql:
            return _Res([r for c in p["ciks"] for r in _year(c)])
        if "FROM company_profiles" in sql:
            return _Res([(s, CIK[s]) for s in p["syms"] if s in CIK])
        if "FROM segment_markets" in sql:
            return _Res([m for m in MAPPINGS if m[0] in set(p["ciks"])])
        if "uniqExact(holder_cik)" in sql:
            return _Res([f for f in FILERS if f[0] in set(p["syms"])])
        if "FROM institutional_holdings" in sql:
            if {p["a"], p["b"]} == {"NVDA", "AMD"}:
                n = {"NVDA": 6026, "AMD": 4113}
                return _Res([(n[p["a"]], n[p["b"]], 3984)])
            return _Res([(0, 0, 0)])
        if "DISTINCT cik FROM named_competitors" in sql:
            return _Res(sorted({(c,) for c, _, _ in NAMED if c in set(p["ciks"])}))
        if "FROM named_competitors" in sql:
            return _Res(NAMED)
        if "FROM etf_holdings" in sql:
            return _Res([e for e in ETFS if e[2] in set(p["syms"])])
        if "FROM company_narrative" in sql:
            return _Res([d for d in DOCS if d[0] in set(p["ciks"])])
        if "FROM description_terms" in sql:
            return _Res([(t, TERMS[t], 100) for t in p["terms"] if t in TERMS])
        raise AssertionError(sql)


@pytest.fixture
def ch(monkeypatch):
    fake = _FakeCH()
    app.dependency_overrides[deps.get_client] = lambda: fake
    started = []
    monkeypatch.setattr(data_routes, "start_mapping", lambda sym, cik: started.append((sym, cik)))
    monkeypatch.setattr(data_routes, "_mapping_started", {})
    monkeypatch.setattr(data_routes, "_mapping_failed", {})
    fake.started = started
    yield fake
    app.dependency_overrides.pop(deps.get_client, None)


def _key(plan: str = "internal") -> dict:
    key, h = auth.mint_key()
    keys.store(h, plan, f"{plan}@example.com")
    return {"X-API-Key": key}


def _get(symbols: str):
    return TestClient(app).get(f"/v1/compare-overlap?symbols={symbols}", headers=_key())


def _pair(body, a, b):
    return next(p for p in body["pairs"] if {p["a"], p["b"]} == {a, b})


def test_nvda_amd(ch):
    r = _get("NVDA,AMD")
    assert r.status_code == 200, r.text
    body = r.json()
    # sorted by symbol, as the cache key is: the same answer for either order
    assert [c["symbol"] for c in body["companies"]] == ["AMD", "NVDA"]
    nvda = body["companies"][1]
    assert nvda["status"] == "mapped"
    assert nvda["split_kind"] == "product" and nvda["fiscal_period_end"] == PE
    assert nvda["markets"]["AI & data center"]["share"] == pytest.approx(0.897)
    assert nvda["regions"]["Taiwan"] == pytest.approx(0.3)
    assert nvda["regions_period_end"] == "2026-01-25"
    p = body["pairs"][0]
    assert (p["a"], p["b"], p["same_company"]) == ("AMD", "NVDA", False)
    assert p["markets"]["value"] == pytest.approx(0.583, abs=1e-3)
    assert p["markets"]["upper_bound"] is False
    assert p["regions"]["value"] == pytest.approx(0.7) and p["regions"]["upper_bound"] is False
    assert p["holders"]["jaccard"] == pytest.approx(3984 / 6155)
    assert p["holders"]["quarter"] == "2026-09-30"
    assert p["named"] == {"a_names_b": 0, "b_names_a": 4}
    assert p["holders"]["a"] == 4113 and p["holders"]["b"] == 6026
    assert -1 <= p["correlation"]["value"] <= 1 and p["correlation"]["days"] == 139
    assert p["similarity"] is not None and 0 < p["similarity"] <= 1
    assert ch.started == []


def test_etfs_at_most_five_holding_both_by_combined_weight(ch):
    etfs = _get("NVDA,AMD").json()["pairs"][0]["etfs"]
    assert [e["fund"] for e in etfs] == ["Fund 0", "Fund 1", "Fund 2", "Fund 3", "Fund 4"]
    assert etfs[0] == {"fund": "Fund 0", "weight_a": 1.0, "weight_b": 10.0}


def test_no_segment_data_gives_null_markets(ch):
    body = _get("NVDA,JPM").json()
    jpm = next(c for c in body["companies"] if c["symbol"] == "JPM")
    assert jpm["status"] == "no_segment_data" and jpm["markets"] == {}
    p = _pair(body, "NVDA", "JPM")
    assert p["markets"] is None and p["regions"] is None
    assert p["holders"] is None and p["correlation"] is None and p["etfs"] == []
    assert p["similarity"] is None


def test_named_is_unknown_without_a_named_competitors_build(ch):
    """JPM names no one in the latest build and S0 has no CIK: whether either
    names the other is unknown (null), not a count of 0."""
    body = _get("NVDA,JPM").json()
    assert _pair(body, "JPM", "NVDA")["named"] == {"a_names_b": None, "b_names_a": 0}
    body = _get("JPM,S0").json()
    assert _pair(body, "JPM", "S0")["named"] is None
    assert _pair(_get("NVDA,AMD").json(), "AMD", "NVDA")["named"] == {
        "a_names_b": 0, "b_names_a": 4}


def test_a_known_mention_survives_the_other_company_being_unread():
    base = {"markets": {}, "regions": {}}
    companies = [{"symbol": "A", "cik": 1, **base}, {"symbol": "B", "cik": 2, **base},
                 {"symbol": "C", "cik": None, **base}]
    pairs = co.build_pairs(companies, holders={}, closes={}, named={(1, 2): 3},
                           named_built={1, 2}, etfs={}, docs={}, df={}, n_docs=0)
    by = {(p["a"], p["b"]): p["named"] for p in pairs}
    assert by[("A", "B")] == {"a_names_b": 3, "b_names_a": 0}
    assert by[("A", "C")] is None  # C has no CIK: a mention of it cannot be told
    pairs = co.build_pairs(companies[:2], holders={}, closes={}, named={(1, 2): 3},
                           named_built={1}, etfs={}, docs={}, df={}, n_docs=0)
    assert pairs[0]["named"] == {"a_names_b": 3, "b_names_a": None}


def test_pending_starts_one_mapping_per_ten_minutes(ch, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(data_routes, "_clock", lambda: now[0])
    body = _get("NVDA,XYZ").json()
    xyz = next(c for c in body["companies"] if c["symbol"] == "XYZ")
    assert xyz["status"] == "pending" and xyz["split_kind"] == "segment"
    assert _pair(body, "NVDA", "XYZ")["markets"] is None
    _get("XYZ,NVDA")
    assert ch.started == [("XYZ", 999)]
    now[0] += 601
    _get("NVDA,XYZ")
    assert ch.started == [("XYZ", 999), ("XYZ", 999)]


def test_share_classes_are_the_same_company(ch):
    body = _get("GOOG,GOOGL").json()
    p = body["pairs"][0]
    assert p["same_company"] is True and p["markets"] is None and p["regions"] is None


def test_symbol_count_limits(ch):
    assert _get("NVDA").status_code == 422
    assert _get("NVDA,nvda").status_code == 422
    assert _get(",".join(f"S{i}" for i in range(9))).status_code == 422
    assert _get(",".join(f"S{i}" for i in range(8))).status_code == 200


def test_eight_symbols_give_28_pairs(ch):
    body = _get(",".join(f"S{i}" for i in range(8))).json()
    assert len(body["pairs"]) == 28


def test_cached_unless_pending(ch, monkeypatch):
    store = {}
    monkeypatch.setattr(data_routes.cache, "get", lambda k: store.get(k))
    monkeypatch.setattr(data_routes.cache, "set", lambda k, v, ttl=0: store.update({k: (v, ttl)}))
    _get("XYZ,NVDA")
    assert store == {}
    _get("AMD,NVDA")
    assert len(store) == 1 and next(iter(store.values()))[1] == 600
    # the key is the sorted symbols: the other order reads the same entry
    n = len(ch.calls)
    monkeypatch.setattr(data_routes.cache, "get",
                        lambda k: store[k][0] if k in store else None)
    assert _get("NVDA,AMD").status_code == 200 and len(ch.calls) == n


def test_iex_attribution(ch):
    body = _get("NVDA,AMD").json()
    assert body["attribution"] == iex_hist.ATTRIBUTION
    assert body["attribution_url"] == iex_hist.ATTRIBUTION_URL


def test_failed_mapping_reads_unmapped_for_a_day_then_retries_once(ch, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(data_routes, "_clock", lambda: now[0])
    assert _xyz(_get("NVDA,XYZ").json())["status"] == "pending"
    data_routes.mapping_failed(999)  # what the background thread records
    now[0] += 3600
    body = _get("NVDA,XYZ").json()
    xyz = _xyz(body)
    assert xyz["status"] == "unmapped" and xyz["markets"] == {}
    assert _pair(body, "NVDA", "XYZ")["markets"] is None
    assert ch.started == [("XYZ", 999)]
    now[0] += 24 * 3600
    assert _xyz(_get("NVDA,XYZ").json())["status"] == "pending"
    assert ch.started == [("XYZ", 999), ("XYZ", 999)]
    assert _xyz(_get("NVDA,XYZ").json())["status"] == "pending"
    assert len(ch.started) == 2


def test_a_mapping_that_fails_at_once_reads_unmapped(ch, monkeypatch):
    calls = []

    def failing(sym, cik):
        calls.append(sym)
        data_routes.mapping_failed(cik)

    monkeypatch.setattr(data_routes, "start_mapping", failing)
    assert _xyz(_get("NVDA,XYZ").json())["status"] == "unmapped"
    assert _xyz(_get("NVDA,XYZ").json())["status"] == "unmapped"
    assert calls == ["XYZ"]


def test_one_mapping_per_issuer_across_share_classes(ch):
    _get("NVDA,XYZ")
    _get("NVDA,XYZB")
    _get("XYZ,XYZB")
    assert ch.started == [("XYZ", 999)]


def test_unmapped_response_is_cached(ch, monkeypatch):
    store = {}
    monkeypatch.setattr(data_routes.cache, "get", lambda k: None)
    monkeypatch.setattr(data_routes.cache, "set", lambda k, v, ttl=0: store.update({k: v}))
    data_routes.mapping_failed(999)
    _get("NVDA,XYZ")
    assert len(store) == 1
    assert _xyz(next(iter(store.values())))["status"] == "unmapped"


def _xyz(body):
    return next(c for c in body["companies"] if c["symbol"] == "XYZ")
