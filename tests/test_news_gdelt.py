"""GDELT geo and coverage items.

Fixtures under tests/fixtures/news/gdelt are real rows of GDELT 2.0 slot 20261023000000
(export and GKG, uncompressed, trimmed to the rows the tests exercise; unused heavy GKG
columns blanked) and the real lastupdate.txt. Nothing here touches the network.
"""
from __future__ import annotations

import dataclasses
import io
import json
import re
import types
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from src.news import gdelt, items

FIX = Path(__file__).parent / "fixtures" / "news" / "gdelt"
SLOT = datetime(2026, 10, 23, 0, 0)


def _text(name):
    return (FIX / name).read_text()


def _events():
    return gdelt.parse_events(_text("20261023000000.export.CSV").splitlines())


def _gkg_fixture():
    return gdelt.parse_gkg(_text("20261023000000.gkg.csv").splitlines())


def _ev(a1="USA", a2="CHN", root="19", domain="a.com", n=1, root_event="1", quad="4",
        added="20261023001500", day="20261023"):
    return {"IsRootEvent": root_event, "EventRootCode": root, "QuadClass": quad, "Actor1CountryCode": a1,
            "Actor2CountryCode": a2, "NumArticles": str(n), "SQLDATE": day, "DATEADDED": added,
            "SOURCEURL": f"https://{domain}/story"}


def _gkg(org="alphabet", domains=("a.com", "b.com"), titles=None, themes="", date_="20261023001500"):
    rows = []
    for i, d in enumerate(domains):
        t = (titles or {}).get(d)
        rows.append({"DATE": date_, "SourceCommonName": d, "DocumentIdentifier": f"https://{d}/x{i}",
                     "Themes": themes, "V2Locations": "", "V2Organizations": f"{org},10;other,99",
                     "Extras": f"<PAGE_TITLE>{t}</PAGE_TITLE>" if t else ""})
    return rows


def _hit(titles=("Nvidia shares tumble as rules tighten",), cik=1045810, symbols=("NVDA",),
         domains=("a.com", "b.com", "c.com", "d.com")):
    seen = {f"https://{d}/s": datetime(2026, 10, 23, 0, i) for i, d in enumerate(domains)}
    return gdelt.CoverageHit(cik=cik, symbols=list(symbols), day=date(2026, 10, 23), urls=list(seen),
                             titles=list(titles), seen=seen)


def _cluster(**kw):
    seen = {f"https://{d}/s": datetime(2026, 10, 23, 0, i) for i, d in
            enumerate(("a.com", "b.com", "a.com", "c.com", "d.com"))}
    base = dict(key="USA|CHN|19|2026-10-23", day=date(2026, 10, 23), countries=("USA", "CHN"), root_code="19",
                articles=12, urls=list(seen), seen=seen)
    base.update(kw)
    return gdelt.GeoCluster(**base)


def _fake_model(text, cites=("c1",)):
    raw = json.dumps({"sentences": [{"text": text, "cites": list(cites)}]})
    return lambda prompt: raw


def _zip(name, text):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, text)
    return buf.getvalue()


# --- slots -------------------------------------------------------------------

def test_slots_due_caps_at_eight_hours_and_skips_unpublished():
    now = datetime(2026, 10, 23, 12, 7)
    slots = gdelt.slots_due(None, now)
    assert slots[0] == datetime(2026, 10, 23, 4, 15) and slots[-1] == datetime(2026, 10, 23, 11, 45)
    assert all(b - a == timedelta(minutes=15) for a, b in zip(slots, slots[1:]))
    assert gdelt.slots_due(datetime(2026, 10, 23, 11, 30), now) == [datetime(2026, 10, 23, 11, 45)]
    assert gdelt.slots_due(datetime(2026, 10, 23, 11, 45), now) == []
    # exactly 15 minutes old is publishable
    assert gdelt.slots_due(datetime(2026, 10, 23, 11, 45), datetime(2026, 10, 23, 12, 15)) == [datetime(2026, 10, 23, 12, 0)]
    # a long outage backfills only eight hours
    assert gdelt.slots_due(datetime(2026, 10, 20), now)[0] == datetime(2026, 10, 23, 4, 15)


# --- geo -----------------------------------------------------------------------

def test_geo_keeps_conflict_roots_with_three_domains():
    cl = {(c.countries, c.root_code): c for c in gdelt.geo_clusters(_events())}
    assert set(cl) == {(("USA", "USA"), "17"), (("USA", "USA"), "19")}   # DOM/ECU has one domain; "04" and non-root dropped
    c17 = cl[(("USA", "USA"), "17")]
    assert c17.day == date(2026, 10, 23) and c17.articles == 2 + 3 + 2 + 4 + 2 + 2 + 10
    assert c17.key == "USA|USA|17|2026-10-23"
    assert len({gdelt.domain_of(u) for u in c17.urls}) == 6 and len(c17.urls) == 6   # kesq twice, one URL
    assert min(c17.seen.values()) == datetime(2026, 10, 23, 0, 0)


def test_geo_drops_two_domain_clusters_and_non_root_events():
    two = [_ev(domain="a.com"), _ev(domain="b.com"), _ev(domain="b.com")]
    assert gdelt.geo_clusters(two) == []
    three = two + [_ev(domain="c.com", n=4)]
    [c] = gdelt.geo_clusters(three)
    assert c.articles == 7 and c.countries == ("USA", "CHN")
    assert gdelt.geo_clusters([_ev(domain=d, root_event="0") for d in "abc"]) == []
    assert gdelt.geo_clusters([_ev(domain=d, root="04", quad="1") for d in "abc"]) == []
    # quad class 4 keeps a conflict event whose root is outside 16-20 (15: exhibit force posture)
    assert len(gdelt.geo_clusters([_ev(domain=d, root="15", quad="4") for d in "abc"])) == 1
    # an event with no country on either side says nothing about where
    assert gdelt.geo_clusters([_ev(a1="", a2="", domain=d) for d in "abc"]) == []


def test_geo_key_is_deterministic_per_countries_root_and_day():
    evs = [_ev(domain=d) for d in "abc"]
    k1 = gdelt.geo_clusters(evs)[0].key
    k2 = gdelt.geo_clusters(list(reversed(evs)) + [_ev(domain="z.com")])[0].key
    assert k1 == k2
    other_day = [_ev(domain=d, added="20261024001500", day="20261024") for d in "abc"]
    assert gdelt.geo_clusters(other_day)[0].key != k1


def test_geo_themes_are_gkg_names_and_cluster_by_theme_and_day():
    assert gdelt.GEO_THEMES == ("SANCTIONS", "ECON_TRADE_DISPUTE", "BLOCKADE", "ARMEDCONFLICT")
    rows = _gkg_fixture()
    th = {c.root_code: c for c in gdelt.theme_clusters(rows)}
    assert set(th) == {"SANCTIONS", "BLOCKADE", "ARMEDCONFLICT"}    # ECON_TRADE_DISPUTE: one domain
    assert th["SANCTIONS"].key == "theme|SANCTIONS|2026-10-23" and th["SANCTIONS"].articles == 5 and len(th["SANCTIONS"].domains) == 5


# --- aliases and coverage ------------------------------------------------------

def test_alias_drops_short_names_and_keeps_distinct_ones():
    m = gdelt.aliases([("AAPL", 1, "Apple Inc"), ("APLE", 2, "Apple Hospitality REIT Inc"),
                       ("A", 3, "Agilent Technologies Inc")])
    assert "apple" not in m                      # 1 token, 5 chars
    assert m["apple hospitality reit"] == 2 and m["agilent technologies"] == 3


def test_alias_shared_by_two_ciks_is_dropped():
    assert gdelt.aliases([("X", 1, "Acme Widgets Inc"), ("Y", 2, "Acme Widgets Corp")]) == {}


def test_alias_strips_suffixes_classes_and_stoplist():
    m = gdelt.aliases([("GOOGL", 1652044, "Alphabet Inc. Class A"), ("GOOG", 1652044, "Alphabet Inc. Class C"),
                       ("NFLX", 1065280, "NETFLIX, INC."), ("TGT", 27419, "Target Corporation"),
                       ("BRKB", 1067983, "Berkshire Hathaway Inc Class B"), ("X", 5, "Foo Holdings Group Ltd")])
    assert m["alphabet"] == 1652044 and m["netflix"] == 1065280
    assert m["berkshire hathaway"] == 1067983
    assert "target" not in m and "foo" not in m   # stoplist; "foo" is 3 chars


def test_share_classes_map_to_every_symbol_of_the_cik():
    hits = gdelt.coverage(_gkg(org="alphabet", domains=("a.com", "b.com", "c.com")), {"alphabet": 1652044}, {1652044: ["GOOG", "GOOGL"]})
    assert hits[0].symbols == ["GOOG", "GOOGL"]


def test_coverage_needs_two_domains():
    one = _gkg(org="alphabet", domains=("a.com", "a.com", "a.com"))
    assert gdelt.coverage(one, {"alphabet": 1}, {1: ["GOOG"]}) == []
    [h] = gdelt.coverage(_gkg(org="alphabet", domains=("a.com", "b.com", "c.com")), {"alphabet": 1}, {1: ["GOOG"]})
    assert h.cik == 1 and h.day == date(2026, 10, 23) and len(h.urls) == 3


def test_coverage_matches_names_exactly_and_one_hit_per_cik_and_day():
    rows = _gkg(org="alphabet google") + _gkg(org="alphabet", domains=("a.com", "b.com", "c.com"), date_="20261024010000")
    assert [h.day for h in gdelt.coverage(rows, {"alphabet": 1}, {1: ["GOOG"]})] == [date(2026, 10, 24)]
    hits = gdelt.coverage(_gkg(org="alphabet", domains=("a.com", "b.com", "c.com")) + _gkg(org="alphabet", domains=("d.com", "e.com")),
                          {"alphabet": 1}, {1: ["GOOG"]})
    assert len(hits) == 1 and len(hits[0].urls) == 5


def test_coverage_on_real_rows_takes_titles_from_extras():
    am = {"netflix": 1065280, "walmart": 104169, "walt disney": 1744489}
    hits = {h.cik: h for h in gdelt.coverage(_gkg_fixture(), am, {1065280: ["NFLX"], 104169: ["WMT"], 1744489: ["DIS"]})}
    assert set(hits) == {1065280, 1744489, 104169}
    assert hits[1065280].symbols == ["NFLX"] and len({gdelt.domain_of(u) for u in hits[1065280].urls}) == 3
    assert all(t and "<" not in t for h in hits.values() for t in h.titles)


# --- items -----------------------------------------------------------------------

def test_items_never_store_titles():
    it = gdelt.coverage_item(_hit(titles=["Nvidia shares tumble as rules tighten"]),
                             _fake_model("Reports said Nvidia drew wide coverage this week."), None)
    assert "tumble" not in json.dumps(dataclasses.asdict(it), default=str)
    assert it.title == "Reports said Nvidia drew wide coverage this week."
    assert it.summary == "" and it.source == "gdelt" and it.author == "model" and it.kind == "coverage"
    assert it.symbols == ["NVDA"] and it.id == items.item_id("gdelt", "cov:1045810:2026-10-23")
    assert len(it.links) == 3 and len({l.domain for l in it.links}) == 3
    assert all(l.at is not None for l in it.links) and it.occurred_at == datetime(2026, 10, 23, 0, 0)


def test_coverage_line_must_be_hedged_and_cite_a_fact():
    ch = _Rejects()
    assert gdelt.coverage_item(_hit(), _fake_model("Nvidia drew wide coverage this week."), ch) is None
    assert ch.rows and "hedge_coverage" in ch.rows[0][2][0]
    assert gdelt.coverage_item(_hit(), _fake_model("Reports said Nvidia drew coverage.", cites=("nope",)), None) is None


def test_item_without_our_line_is_not_stored():
    assert gdelt.coverage_item(_hit(), None, None) is None
    assert gdelt.geo_item(_cluster(), None, None) is None
    assert gdelt.geo_item(_cluster(), lambda p: '{"sentences": []}', None) is None


def test_geo_item_cites_a_geo_fact_and_prefers_distinct_domains():
    seen = {}

    def model(prompt):
        seen["p"] = prompt
        return json.dumps({"sentences": [{"text": "GDELT shows heightened fighting between the USA and CHN.",
                                          "cites": ["g1"]}]})
    it = gdelt.geo_item(_cluster(), model, None)
    assert it.kind == "geo" and it.symbols == [] and it.author == "model" and it.source == "gdelt"
    assert it.id == items.item_id("gdelt", "USA|CHN|19|2026-10-23") and it.summary == ""
    assert [l.domain for l in it.links] == ["b.com", "a.com", "c.com"]   # earliest seen first, 3 domains
    assert '"kind": "geo"' in seen["p"] and "'fight'" in seen["p"] and "USA" in seen["p"]
    assert it.meta["articles"] == 12 and it.meta["root_code"] == "19"


def test_geo_line_over_140_chars_is_rejected():
    assert gdelt.geo_item(_cluster(), _fake_model("x " * 80, cites=("g1",)), None) is None


def test_feed_items_credit_gdelt():
    it = gdelt.coverage_item(_hit(), _fake_model("Reports said Nvidia drew wide coverage."), None)
    assert items.credits_for([it]) == [items.CREDITS["gdelt"]]


class _Rejects:
    def __init__(self):
        self.rows = []

    def insert(self, table, data, column_names, settings=None):
        self.rows += data


# --- run ---------------------------------------------------------------------------

chdb = pytest.importorskip("chdb")

from src.load import migrate  # noqa: E402

_DT = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d")


class _Client:
    def __init__(self, sess):
        self.sess = sess

    def query(self, sql, parameters=None):
        for k, v in (parameters or {}).items():
            sql = re.sub(r"\{" + k + r":[^}]+\}", lambda _m, v=v: _lit(v), sql)
        out = str(self.sess.query(sql, "JSONEachRow")).strip()

        def conv(v):
            return datetime.fromisoformat(v) if isinstance(v, str) and _DT.fullmatch(v) else v
        return types.SimpleNamespace(result_rows=[
            tuple(conv(v) for v in json.loads(line).values()) for line in out.splitlines()] if out else [])

    def insert(self, table, data, column_names, settings=None):
        vals = ", ".join("(" + ", ".join(_lit(v) for v in row) + ")" for row in data)
        self.sess.query(f"INSERT INTO {table} ({', '.join(column_names)}) VALUES {vals}")


def _lit(v):
    if v is None:
        return "NULL"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_lit(x) for x in v) + "]"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, datetime):
        return f"'{v.strftime('%Y-%m-%d %H:%M:%S')}'"
    if isinstance(v, date):
        return f"'{v.isoformat()}'"
    return "'" + str(v).replace("\\", "\\\\").replace("'", "\\'") + "'"


@pytest.fixture
def ch():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS gdelt_t")
    s.query("CREATE DATABASE gdelt_t ENGINE = Atomic")
    s.query("USE gdelt_t")
    for f in ("006_company_profiles.sql", "045_news.sql"):
        for stmt in migrate.statements(f"{migrate.DDL_DIR}/{f}"):
            s.query(stmt)
    c = _Client(s)
    s.query("INSERT INTO company_profiles (symbol, cik, name, fetched_at) VALUES "
            "('NFLX', 1065280, 'NETFLIX INC', now()), ('DIS', 1744489, 'Walt Disney Co', now()), "
            "('WMT', 104169, 'Walmart Inc.', now())")
    return c


def _model(prompt):
    if '"kind": "geo"' in prompt:
        return json.dumps({"sentences": [{"text": "GDELT shows heightened conflict reporting.", "cites": ["g1"]}]})
    return json.dumps({"sentences": [{"text": "Reports said the company drew wide coverage today.", "cites": ["c1"]}]})


def _fetcher(missing=(), lastupdate=None, calls=None):
    export, gkg = _text("20261023000000.export.CSV"), _text("20261023000000.gkg.csv")

    def fetch(url):
        if calls is not None:
            calls.append(url)
        if url == gdelt.LASTUPDATE:
            return (lastupdate or _text("lastupdate.txt")).encode()
        m = re.search(r"/(\d{14})\.(export|gkg)\.", url)
        if m is None:
            raise AssertionError(url)
        if m.group(1) in missing:
            raise gdelt.NotFound(url)
        return _zip(f"{m.group(1)}.{m.group(2)}.csv", export if m.group(2) == "export" else gkg)
    return fetch


def _progress(ch):
    return [(r[0], r[1]) for r in ch.query("SELECT slot, files FROM news_gdelt_progress FINAL ORDER BY slot").result_rows]


def test_run_writes_top_three_geo_and_coverage_items_and_records_the_slot(ch):
    ch.insert("news_gdelt_progress", [[datetime(2026, 10, 22, 23, 45), 2]], ["slot", "files"])
    n = gdelt.run(ch, datetime(2026, 10, 23, 0, 20), fetch=_fetcher(), complete=_model, state={})
    got = items.read_items(ch)
    geo = [i for i in got if i.kind == "geo"]
    cov = {i.symbols[0]: i for i in got if i.kind == "coverage"}
    assert n == len(got) and len(geo) == 3 and set(cov) == {"NFLX", "DIS", "WMT"}
    assert _progress(ch) == [(datetime(2026, 10, 22, 23, 45), 2), (datetime(2026, 10, 23, 0, 0), 2)]
    assert all(i.source == "gdelt" and i.author == "model" and i.summary == "" for i in got)
    blob = json.dumps([dataclasses.asdict(i) for i in got], default=str)
    assert "<PAGE_TITLE>" not in blob and "Halloweentown" not in blob


def test_run_does_not_refetch_done_slots_and_missing_files_are_skipped(ch):
    calls = []
    ch.insert("news_gdelt_progress", [[datetime(2026, 10, 22, 23, 15), 2]], ["slot", "files"])
    now = datetime(2026, 10, 23, 6, 0)
    lu = "1 x http://data.gdeltproject.org/gdeltv2/20261023044500.export.CSV.zip\n"
    # 23:30 was never published (old 404: recorded and moved past), 23:45 and 00:00 are fine
    gdelt.run(ch, now, fetch=_fetcher(missing=("20261022233000",), lastupdate=lu, calls=calls),
              complete=_model, state={})
    slots = [s for s, _ in _progress(ch)]
    assert datetime(2026, 10, 22, 23, 30) in slots and dict(_progress(ch))[datetime(2026, 10, 22, 23, 30)] == 0
    assert datetime(2026, 10, 23, 4, 45) in slots and datetime(2026, 10, 23, 5, 45) not in slots
    calls.clear()
    gdelt.run(ch, now, fetch=_fetcher(lastupdate=lu, calls=calls), complete=_model, state={})
    assert not [c for c in calls if "20261022233000" in c or "20261023000000" in c]


def test_a_fresh_missing_file_stops_the_run_and_is_retried_next_time(ch):
    ch.insert("news_gdelt_progress", [[datetime(2026, 10, 22, 23, 45), 2]], ["slot", "files"])
    now = datetime(2026, 10, 23, 0, 40)
    gdelt.run(ch, now, fetch=_fetcher(missing=("20261023000000",)), complete=_model, state={})
    assert [s for s, _ in _progress(ch)] == [datetime(2026, 10, 22, 23, 45)]
    gdelt.run(ch, now, fetch=_fetcher(), complete=_model, state={})
    assert datetime(2026, 10, 23, 0, 0) in [s for s, _ in _progress(ch)]


def test_rerun_rewrites_the_same_ids_as_a_cluster_grows(ch):
    st = {}
    ch.insert("news_gdelt_progress", [[datetime(2026, 10, 22, 23, 45), 2]], ["slot", "files"])
    gdelt.run(ch, datetime(2026, 10, 23, 0, 20), fetch=_fetcher(), complete=_model, state=st)
    first = {i.id: i for i in items.read_items(ch)}
    # the same events seen again in a later slot: ids unchanged, article counts grow
    gdelt.run(ch, datetime(2026, 10, 23, 0, 40), fetch=_fetcher(), complete=_model, state=st)
    second = {i.id: i for i in items.read_items(ch)}
    assert set(second) == set(first)
    geo1 = {i.id: i.meta["articles"] for i in first.values() if i.kind == "geo"}
    assert all(second[k].meta["articles"] == 2 * v for k, v in geo1.items())
    # a fresh process (empty state) continues from what is stored, not from zero
    lu = "1 x http://data.gdeltproject.org/gdeltv2/20261023004500.export.CSV.zip\n"
    gdelt.run(ch, datetime(2026, 10, 23, 0, 50), fetch=_fetcher(lastupdate=lu), complete=_model, state={})
    third = {i.id: i for i in items.read_items(ch)}
    assert all(third[k].meta["articles"] == 3 * v for k, v in geo1.items())


def test_run_without_a_model_fetches_nothing_and_leaves_the_slots_for_later(ch):
    calls = []
    ch.insert("news_gdelt_progress", [[datetime(2026, 10, 22, 23, 45), 2]], ["slot", "files"])
    assert gdelt.run(ch, datetime(2026, 10, 23, 0, 20), fetch=_fetcher(calls=calls), complete=None, state={}) == 0
    assert items.read_items(ch) == [] and len(_progress(ch)) == 1 and calls == []


def test_theme_clusters_name_the_most_mentioned_places():
    rows = [dict(r, V2Locations="4#Moscow, Russia#RS#x#1#2#3;1#Ukraine#UP#x#1#2#3;4#Kyiv, Ukraine#UP#x#1#2#3")
            for r in _gkg(org="", domains=("a.com", "b.com", "c.com"), themes="SANCTIONS;TAX")]
    [c] = gdelt.theme_clusters(rows)
    assert c.places == ("Russia", "Ukraine") and c.articles == 3


# --- fix round 1 ---------------------------------------------------------------------

def _partial_fetcher(gkg_missing):
    base = _fetcher()

    def fetch(url):
        m = re.search(r"/(\d{14})\.gkg\.", url)
        if m and m.group(1) in gkg_missing:
            raise gdelt.NotFound(url)
        return base(url)
    return fetch


def test_a_slot_with_a_late_gkg_is_not_counted_twice(ch):
    st = {}
    ch.insert("news_gdelt_progress", [[datetime(2026, 10, 22, 23, 45), 2]], ["slot", "files"])
    now = datetime(2026, 10, 23, 0, 40)
    gdelt.run(ch, now, fetch=_partial_fetcher({"20261023001500"}), complete=_model, state=st)
    assert [s for s, _ in _progress(ch)][-1] == datetime(2026, 10, 23, 0, 0)      # 00:15 not accepted
    gdelt.run(ch, now, fetch=_fetcher(), complete=_model, state=st)
    got = {i.id: i for i in items.read_items(ch)}
    once = {**gdelt._group_events(_events()), **gdelt._group_themes(_gkg_fixture())}
    geo = [i for i in got.values() if i.kind == "geo"]
    assert got[items.item_id("gdelt", "USA|USA|17|2026-10-23")].meta["articles"] == 50
    assert len(geo) == 3 and all(i.meta["articles"] == 2 * once[i.meta["key"]].articles for i in geo)


def test_state_is_not_committed_when_progress_cannot_be_recorded(ch):
    class Broken:
        def __init__(self, inner):
            self.inner = inner

        def query(self, *a, **k):
            return self.inner.query(*a, **k)

        def insert(self, table, *a, **k):
            if table == "news_gdelt_progress":
                raise RuntimeError("down")
            return self.inner.insert(table, *a, **k)
    ch.insert("news_gdelt_progress", [[datetime(2026, 10, 22, 23, 45), 2]], ["slot", "files"])
    st = {}
    with pytest.raises(RuntimeError):
        gdelt.run(Broken(ch), datetime(2026, 10, 23, 0, 20), fetch=_fetcher(), complete=_model, state=st)
    assert not st.get("geo") and not st.get("cov")


def test_cited_sources_never_become_aliases():
    m = gdelt.aliases([("NDAQ", 1, "Nasdaq Inc"), ("NYT", 2, "New York Times Co"), ("TRI", 3, "Thomson Reuters Corp"),
                       ("MCO", 4, "Moody's Corporation"), ("SPGI", 5, "S&P Global Inc"),
                       ("ICE", 6, "Intercontinental Exchange Inc")])
    assert set(m) == {"intercontinental exchange"}
    assert "general motors co" not in gdelt.STOPLIST


def test_single_token_alias_needs_three_domains_multi_token_two():
    one = {"alphabet": 1}
    assert gdelt.coverage(_gkg(org="alphabet", domains=("a.com", "b.com")), one, {1: ["GOOG"]}) == []
    assert len(gdelt.coverage(_gkg(org="alphabet", domains=("a.com", "b.com", "c.com")), one, {1: ["GOOG"]})) == 1
    two = {"walt disney": 2}
    assert len(gdelt.coverage(_gkg(org="walt disney", domains=("a.com", "b.com")), two, {2: ["DIS"]})) == 1


def test_geo_clusters_rank_by_distinct_domains_not_raw_counts(ch):
    big_articles = _cluster(key="USA|CHN|19|2026-10-23", articles=500, urls=[], seen={
        f"https://{d}/s": datetime(2026, 10, 23) for d in ("a.com", "b.com", "c.com")})
    many_domains = _cluster(key="theme|SANCTIONS|2026-10-23", countries=("", ""), root_code="SANCTIONS", articles=6,
                            urls=[], seen={f"https://{d}/s": datetime(2026, 10, 23) for d in "abcdef"})
    filler = [_cluster(key=f"F{i}|X|19|2026-10-23", articles=400 + i, urls=[],
                       seen={f"https://{d}.com/s": datetime(2026, 10, 23) for d in "abc"}) for i in range(3)]
    for c in (big_articles, many_domains, *filler):
        c.urls = list(c.seen)
    assert gdelt.score(many_domains) == 6 and gdelt.score(big_articles) == 3
    top = gdelt.top_per_day([big_articles, many_domains, *filler])
    assert top[0].key == many_domains.key and len(top) == 3
    assert gdelt._geo_base(many_domains, "t", 6).meta["score"] == 6


def test_meta_keeps_at_most_ten_urls_distinct_domains_first():
    seen = {f"https://a.com/{i}": datetime(2026, 10, 23, 0, i) for i in range(20)}
    seen["https://z.com/x"] = datetime(2026, 10, 23, 5)
    m = gdelt._meta_urls(seen)
    assert len(m) == 10 and "https://z.com/x" in m


# --- model-call budget and recent rejections --------------------------------------------

RUN_AT = datetime(2026, 10, 23, 0, 20)


def _counting(model=None):
    calls = []

    def complete(prompt):
        calls.append(prompt)
        return (model or _model)(prompt)
    complete.calls = calls
    return complete


def test_run_caps_its_model_calls(ch):
    ch.insert("news_gdelt_progress", [[datetime(2026, 10, 22, 23, 45), 2]], ["slot", "files"])
    model = _counting()
    gdelt.run(ch, RUN_AT, fetch=_fetcher(), complete=model, state={}, max_calls=2)
    assert len(model.calls) == 2
    assert len(items.read_items(ch)) == 2


def test_rejection_subjects_match_the_skip_keys(ch):
    ch.insert("news_gdelt_progress", [[datetime(2026, 10, 22, 23, 45), 2]], ["slot", "files"])
    gdelt.run(ch, RUN_AT, fetch=_fetcher(), complete=lambda p: "not json", state={})
    got = {(r[0], r[1]) for r in ch.query("SELECT task, subject FROM news_rejections").result_rows}
    assert ("gdelt:coverage", gdelt.coverage_subject(1065280, date(2026, 10, 23))) in got
    assert {t for t, _ in got} == {"gdelt:geo", "gdelt:coverage"}


def test_keys_rejected_in_the_last_six_hours_are_not_asked_again(ch):
    ch.insert("news_gdelt_progress", [[datetime(2026, 10, 22, 23, 45), 2]], ["slot", "files"])
    first = _counting()
    gdelt.run(ch, RUN_AT, fetch=_fetcher(), complete=first, state={})
    geo_keys = [i.meta["key"] for i in items.read_items(ch, kinds=("geo",))]
    ch.sess.query("TRUNCATE TABLE news_items")
    ch.sess.query("TRUNCATE TABLE news_gdelt_progress")
    ch.insert("news_gdelt_progress", [[datetime(2026, 10, 22, 23, 45), 2]], ["slot", "files"])
    rows = [["gdelt:coverage", gdelt.coverage_subject(1065280, date(2026, 10, 23)), ["x"], "raw",
             RUN_AT - timedelta(hours=1)],                                                # NFLX: recent, skipped
            ["gdelt:coverage", gdelt.coverage_subject(1744489, date(2026, 10, 23)), ["x"], "raw",
             RUN_AT - timedelta(hours=7)],                                                # DIS: too old to skip
            ["gdelt:geo", geo_keys[0], ["x"], "raw", RUN_AT - timedelta(hours=2)]]
    ch.insert("news_rejections", rows, ["task", "subject", "reasons", "raw", "at"])
    again = _counting()
    gdelt.run(ch, RUN_AT, fetch=_fetcher(), complete=again, state={})
    assert len(again.calls) == len(first.calls) - 2
    cov = {i.symbols[0] for i in items.read_items(ch, kinds=("coverage",))}
    assert "NFLX" not in cov and "DIS" in cov
    assert geo_keys[0] not in [i.meta["key"] for i in items.read_items(ch, kinds=("geo",))]
