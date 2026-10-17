import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("rekey", Path("scripts/rekey_metric_values.py"))
rekey = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rekey)

CREATE = """CREATE TABLE findata.metric_values
(
    `symbol` LowCardinality(String),
    `metric` LowCardinality(String),
    `dt` Date,
    `period_type` LowCardinality(String),
    `value` Float64,
    `map_version` LowCardinality(String),
    `ingested_at` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (metric, symbol, dt)
SETTINGS index_granularity = 8192"""


def test_the_new_table_keys_on_period_type():
    ddl = rekey.rekeyed_ddl(CREATE, "metric_values__rekey")
    assert "CREATE TABLE findata.metric_values__rekey" in ddl
    assert "ORDER BY (metric, symbol, period_type, dt)" in ddl
    assert "ORDER BY (metric, symbol, dt)" not in ddl
    assert "ReplacingMergeTree(ingested_at)" in ddl


def test_an_already_rekeyed_table_is_left_alone():
    assert rekey.needs_rekey(CREATE)
    assert not rekey.needs_rekey(CREATE.replace("(metric, symbol, dt)", "(metric, symbol, period_type, dt)"))


def test_an_unexpected_key_is_refused():
    with pytest.raises(ValueError):
        rekey.rekeyed_ddl(CREATE.replace("ORDER BY (metric, symbol, dt)", "ORDER BY (symbol, dt)"), "x")
