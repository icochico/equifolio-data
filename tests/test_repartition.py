"""scripts/repartition.py: the copy's DDL keeps everything but the partition key."""
import importlib.util
import os

import pytest

_spec = importlib.util.spec_from_file_location(
    "repartition", os.path.join(os.path.dirname(__file__), "..", "scripts", "repartition.py"))
rp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rp)

CREATE = """CREATE TABLE findata.metric_values
(
    `symbol` LowCardinality(String),
    `dt` Date,
    `ingested_at` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(ingested_at)
PARTITION BY toYYYYMM(dt)
ORDER BY (metric, symbol, dt)
SETTINGS index_granularity = 8192"""


def test_drops_only_the_partition_key_and_renames():
    out = rp.unpartitioned_ddl(CREATE, "metric_values", "metric_values__repart")
    assert out.splitlines()[0] == "CREATE TABLE findata.metric_values__repart"
    assert "PARTITION BY" not in out
    for kept in ("ReplacingMergeTree(ingested_at)", "ORDER BY (metric, symbol, dt)",
                 "`ingested_at` DateTime DEFAULT now()", "index_granularity = 8192"):
        assert kept in out


def test_refuses_a_header_for_another_table():
    with pytest.raises(ValueError):
        rp.unpartitioned_ddl(CREATE, "financials_std", "x")
