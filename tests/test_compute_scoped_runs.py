"""A scoped metrics run does the work of its scope: no whole-table merges or
cache drops for the five-minute ownership refresh, and no universe-wide
valuation pass for a handful of symbols."""
from __future__ import annotations

import re


class _Recorder:
    def __init__(self):
        self.commands: list[str] = []

    def command(self, sql, *a, **kw):
        self.commands.append(sql)

    def query(self, sql, *a, **kw):
        class _R:
            result_rows: list = []
        return _R()


def _inserts(client, metric):
    return [c for c in client.commands if f"'{metric}' AS metric" in c]


def test_the_ownership_refresh_merges_nothing_and_keeps_the_caches():
    from src.load import compute

    client = _Recorder()
    compute.materialize(client, metrics=compute.ownership_metric_ids())
    assert not any(c.startswith("OPTIMIZE TABLE metric_values") for c in client.commands)
    assert not any(c.startswith("SYSTEM DROP") for c in client.commands)


def test_a_symbol_scoped_run_merges_nothing_and_values_only_its_symbols():
    from src.load import compute

    client = _Recorder()
    compute.materialize(client, symbols=["AAA", "BBB"])
    assert not any(c.startswith("OPTIMIZE TABLE metric_values") for c in client.commands)
    assert not any(c.startswith("SYSTEM DROP") for c in client.commands)
    (mc,) = _inserts(client, "market_cap")
    assert re.search(r"WHERE symbol IN \('AAA', 'BBB'\)", mc), "valuation for the targets only"
    # Insider windows move with the day: the ownership family stays universe-wide,
    # and so do the percentile scores, which rank every symbol.
    assert "WHERE symbol IN" not in _inserts(client, "insider_confidence_score")[0]
    assert "symbol IN ('AAA'" not in _inserts(client, "growth_score")[0]


_MERGE_FACTS = "OPTIMIZE TABLE financials_std FINAL"


def test_a_full_run_merges_the_facts_before_it_reads_them():
    """Only the nightly job did, so `compute-metrics` run by hand after a
    reload could compute from the superseded version of a figure."""
    from src.load import compute

    client = _Recorder()
    compute.materialize(client)
    merges = [i for i, c in enumerate(client.commands) if c.startswith(_MERGE_FACTS)]
    reads = [i for i, c in enumerate(client.commands) if "financials_std" in c and i not in merges]
    assert len(merges) == 1 and merges[0] < min(reads)


def test_a_scoped_run_does_not_merge_the_facts():
    """The pollers run these every few minutes."""
    from src.load import compute

    for scope in ({"symbols": ["AAA", "BBB"]}, {"metrics": ["market_cap"]}):
        client = _Recorder()
        compute.materialize(client, **scope)
        assert not any(c.startswith(_MERGE_FACTS) for c in client.commands), scope


def test_a_facts_merge_that_fails_does_not_stop_the_metrics():
    from src.load import compute

    class _NoMerge(_Recorder):
        def command(self, sql, *a, **kw):
            if sql.startswith(_MERGE_FACTS):
                raise RuntimeError("no disk space for the merge")
            super().command(sql)

    client = _NoMerge()
    compute.materialize(client)
    assert _inserts(client, "market_cap")


def test_a_full_run_still_merges_and_drops_caches():
    from src.load import compute

    client = _Recorder()
    compute.materialize(client)
    assert any(c.startswith("OPTIMIZE TABLE metric_values__build") for c in client.commands)
    assert any(c.startswith("SYSTEM DROP") for c in client.commands)


def test_a_symbol_scoped_run_builds_the_valuation_views_for_its_symbols_then_restores_them():
    """Scoped after the fact, each of the eleven valuation inserts rebuilt the
    snapshot from all of financials_std for a five-symbol refresh."""
    from src.load import compute

    client = _Recorder()
    compute.materialize(client, symbols=["AAA", "BBB"])
    views = [c for c in client.commands
             if c.startswith(("CREATE OR REPLACE VIEW fundamentals_snapshot",
                              "CREATE OR REPLACE VIEW cover_shares"))]
    scoped, restored = views[:2], views[2:]
    for v in scoped:
        # Every read of financials_std carries the scope, and only those do.
        # The new listings' rows (`_ipo_balance_sql`) read only the listings
        # it names, under the scope, once.
        assert v.count("FROM financials_std") == (
            v.count("symbol IN ('AAA', 'BBB')")
            + v.count("symbol IN (SELECT symbol FROM ipo_listings)")) > 0
    assert len(restored) == 2 and not any("'AAA'" in v for v in restored)
    first_mc = next(i for i, c in enumerate(client.commands) if "'market_cap' AS metric" in c)
    last_snap = max(i for i, c in enumerate(client.commands)
                    if c.startswith("CREATE OR REPLACE VIEW fundamentals_snapshot"))
    assert first_mc < last_snap, "valued before the universe views came back"


def test_every_compute_insert_is_memory_bounded():
    """Past its join, group-by and sort thresholds a compute insert spills to
    disk; without them 831 of the poller's inserts failed in one afternoon."""
    from src.load import compute

    client = _Recorder()
    compute.materialize(client)
    inserts = [c for c in client.commands if c.startswith("INSERT INTO")]
    assert inserts
    for sql in inserts:
        settings = sql.rsplit("\nSETTINGS ", 1)[1]
        assert "join_algorithm = 'grace_hash,full_sorting_merge,hash'" in settings
        assert "max_bytes_before_external_group_by" in settings and "max_threads = 4" in settings


def test_a_large_symbol_run_reads_the_universe_views_and_filters_only_its_insert():
    """2,860 re-normalised symbols inlined into every financials_std read made a
    1.2 MB snapshot view, over ClickHouse's 256 KiB max_query_size."""
    from src.load import compute

    syms = [f"S{i:05d}" for i in range(compute.SCOPED_GRID_MAX_SYMBOLS + 1)]
    client = _Recorder()
    compute.materialize(client, symbols=syms)
    views = [c for c in client.commands if c.startswith("CREATE OR REPLACE VIEW fundamentals_snapshot")]
    assert views and not any("'S00000'" in v for v in views)
    assert all("'S00000'" in c for c in _inserts(client, "market_cap"))


def test_the_scoped_views_at_the_cap_fit_the_default_max_query_size():
    from src.load import compute

    syms = [f"SYMBL{i:05d}" for i in range(compute.SCOPED_GRID_MAX_SYMBOLS)]
    for sql in (compute._fundamentals_snapshot_sql(syms), compute._prices_sql(syms, latest_iex=True),
                compute._cover_shares_sql(syms)):
        assert len("CREATE OR REPLACE VIEW fundamentals_snapshot AS " + sql) < 200_000


class _WithTables(_Recorder):
    def __init__(self, tables):
        super().__init__()
        self.tables = tables

    def query(self, sql, *a, **kw):
        if sql.startswith("EXISTS TABLE "):
            hit = sql.split()[-1] in self.tables

            class _E:
                result_rows = [[1 if hit else 0]]
            return _E()
        return super().query(sql, *a, **kw)


def test_enterprise_value_needs_no_cover_table_before_its_first_build():
    """Every EV and EV multiple failed on a database without `class_shares`
    (a fresh environment): the Up-C test read it unconditionally."""
    from src.load import compute

    bare = _WithTables(set())
    compute.materialize(bare, symbols=["AAA", "BBB"])
    (ev,) = _inserts(bare, "enterprise_value")
    assert "class_shares" not in ev and "coalesce(f.nci_claims, 0)" in ev
    built = _WithTables({"class_shares"})
    compute.materialize(built, symbols=["AAA", "BBB"])
    (ev,) = _inserts(built, "enterprise_value")
    assert "SELECT symbol FROM class_shares" in ev
