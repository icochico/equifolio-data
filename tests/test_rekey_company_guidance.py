import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("rekey_cg", Path("scripts/rekey_company_guidance.py"))
rekey = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rekey)

CREATE = """CREATE TABLE findata.company_guidance
(
    `symbol` LowCardinality(String),
    `scope` LowCardinality(String),
    `period_end` Date,
    `ingested_at` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, metric, basis, period_end, filed, accession)
SETTINGS index_granularity = 8192"""


def test_the_new_table_keys_on_scope():
    ddl = rekey.rekeyed_ddl(CREATE, "company_guidance__rekey")
    assert ddl.startswith("CREATE TABLE findata.company_guidance__rekey\n")
    assert "ORDER BY (symbol, metric, basis, scope, period_end, filed, accession)" in ddl
    assert "ReplacingMergeTree(ingested_at)" in ddl


def test_an_unexpected_key_is_refused():
    with pytest.raises(ValueError):
        rekey.rekeyed_ddl(CREATE.replace("basis, period_end", "period_end"), "x")


def test_the_shipped_ddl_already_has_the_new_key():
    ddl = Path("src/db/clickhouse/ddl/024_company_guidance.sql").read_text()
    assert rekey.NEW_KEY in ddl and not rekey.needs_rekey(ddl)
