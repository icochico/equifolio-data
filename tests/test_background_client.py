"""The pipeline's own ClickHouse client leaves cores for the API's queries.

The scheduler's metrics compute ran at 950% CPU on ten cores, and every page
of the app waited behind it: JPM's Overview took 34-37s while it ran.
"""
import sys
import types


def test_the_background_client_caps_its_threads(monkeypatch):
    seen = {}
    fake = types.SimpleNamespace(get_client=lambda **kw: seen.update(kw) or object())
    monkeypatch.setitem(sys.modules, "clickhouse_connect", fake)
    from src import cli
    cli._ch_client()
    assert seen["settings"]["max_threads"] == 6


def test_the_cap_can_be_set(monkeypatch):
    seen = {}
    fake = types.SimpleNamespace(get_client=lambda **kw: seen.update(kw) or object())
    monkeypatch.setitem(sys.modules, "clickhouse_connect", fake)
    monkeypatch.setenv("CLICKHOUSE_BACKGROUND_MAX_THREADS", "4")
    from src import cli
    cli._ch_client()
    assert seen["settings"]["max_threads"] == 4
