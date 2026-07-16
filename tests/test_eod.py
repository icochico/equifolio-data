"""Provider-agnostic EOD: registry, licensing gate, scraper drives any adapter."""
from __future__ import annotations

import pytest

from src.ingest.eod import (
    PROVIDERS,
    EodProvider,
    EodScraper,
    get_provider,
    redistributable_providers,
)


def test_registry_selection_and_unknown_provider():
    assert get_provider("tiingo").name == "tiingo"
    assert get_provider(None).name == "tiingo"  # default
    with pytest.raises(KeyError):
        get_provider("bogus")


def test_free_adapters_are_not_redistributable():
    # Dev feeds must be gated out of the paid tier until a licensed feed is added.
    assert PROVIDERS["tiingo"].redistributable is False
    assert PROVIDERS["stooq"].redistributable is False
    assert redistributable_providers() == []


def test_env_selects_provider(monkeypatch):
    monkeypatch.setenv("EOD_PROVIDER", "stooq")
    assert get_provider().name == "stooq"


def test_scraper_drives_a_custom_provider_and_filters_to_date(tmp_path):
    pytest.importorskip("polars")
    import polars as pl

    fake = EodProvider(
        name="fake", redistributable=True, license="public domain",
        fetch_raw=lambda sym, date, full: f"RAW:{sym}",
        parse=lambda text, sym: [
            {"symbol": sym, "dt": "2026-07-14", "open": 1.0, "high": 2.0, "low": 1.0,
             "close": 1.5, "volume": 10, "adj_close": 1.5, "source": "fake"},
            {"symbol": sym, "dt": "2026-07-15", "open": 1.5, "high": 2.5, "low": 1.4,
             "close": 2.0, "volume": 20, "adj_close": 2.0, "source": "fake"},
        ],
        ext="txt",
    )
    silver = EodScraper(["AAPL"], provider=fake, data_dir=tmp_path).run("2026-07-15")

    # bronze written under the provider's name for provenance
    assert (tmp_path / "bronze" / "fake" / "eod" / "dt=2026-07-15" / "AAPL.txt").exists()
    df = pl.read_parquet(silver)
    assert df.height == 1 and df["dt"][0] == "2026-07-15"  # incremental filter
    assert df["close"][0] == 2.0 and df["source"][0] == "fake"
