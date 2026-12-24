"""The policy endpoint against a real ClickHouse engine (chdb)."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest

chdb = pytest.importorskip("chdb")

from fastapi.testclient import TestClient  # noqa: E402

from src.api import auth, deps  # noqa: E402
from src.api.main import app  # noqa: E402
from src.api.routes import data  # noqa: E402

DDL = Path(__file__).parent.parent / "src/db/clickhouse/ddl"


class Client:
    """The driver's interface over a chdb session."""

    def __init__(self, s):
        self.s = s

    def query(self, sql, parameters=None):
        for k, v in (parameters or {}).items():
            sql = sql.replace("{" + k + ":String}", f"'{v}'")
        import pyarrow as pa

        raw = self.s.query(sql, "Arrow").bytes()
        rows = pa.ipc.open_file(raw).read_all().to_pylist() if raw else []
        return type("R", (), {"result_rows": [tuple(r.values()) for r in rows]})


@pytest.fixture
def api():
    from chdb import session

    s = session.Session()
    s.query("DROP DATABASE IF EXISTS pol")
    s.query("CREATE DATABASE pol ENGINE = Atomic")
    s.query("USE pol")
    for f in ("064_policy.sql", "057_revenue_breakdown.sql"):
        text = re.sub(r"--[^\n]*", "", (DDL / f).read_text())
        for stmt in filter(str.strip, text.split(";")):
            s.query(stmt)
    s.query("CREATE TABLE company_profiles (symbol String, cik UInt64) ENGINE = Memory")
    s.query("INSERT INTO company_profiles VALUES ('CHIP', 1)")
    today = date.today()

    def event(i, stage="presented", at="10:00:00", mechanism="export_control"):
        s.query(
            "INSERT INTO policy_events (id, source, title, url, published, stage, stage_date, "
            "status, mechanism, direction, novelty, countries, updated_at) VALUES "
            f"('{i}','congress','{i}','u','{today}','{stage}','{today}','live','{mechanism}',"
            f"'restricts','new',['China'],'2026-12-24 {at}')"
        )

    def impact(i, basis="b2", at="11:00:00", band="some"):
        s.query(
            "INSERT INTO policy_impacts (cik, event_id, country, share, band, basis, "
            "period_end, updated_at) VALUES "
            f"(1,'{i}','China',0.2,'{band}','{basis}','{today}','2026-12-24 {at}')"
        )

    app.dependency_overrides[deps.get_client] = lambda: Client(s)
    app.dependency_overrides[data.require_plan] = lambda: next(iter(auth.PLANS.values()))
    yield s, event, impact, lambda sym="CHIP": TestClient(app).get(f"/v1/policy/{sym}").json()
    app.dependency_overrides.pop(deps.get_client, None)
    app.dependency_overrides.pop(data.require_plan, None)
    # An open session is shared by every later chdb test in the process.
    s.close()


def test_a_measure_is_served_at_its_newest_stage_with_its_size(api):
    s, event, impact, get = api
    event("act")
    impact("act")
    m = get()["measures"][0]
    assert (m["status"], m["sized"], m["revenue_at_risk"]) == ("pending", "judged", 0.06)
    event("act", stage="enacted", at="12:00:00")
    assert get()["measures"][0]["status"] == "in_force"
    event("act", stage="vetoed", at="13:00:00")
    assert get()["measures"] == []


def test_only_the_latest_assessment_counts(api):
    s, event, impact, get = api
    event("old")
    event("act")
    impact("old", basis="b1", at="09:00:00")
    impact("act")
    assert [m["id"] for m in get()["measures"]] == ["act"]


def test_country_risk_is_named_only_where_the_company_sells(api):
    s, event, impact, get = api
    today = date.today()
    for seq, (kind, member, value) in enumerate(
        [("total", "", 100), ("geography", "country:CN", 20), ("geography", "country:IL", 1)]
    ):
        s.query(
            "INSERT INTO revenue_breakdown (cik, accession, form, filed, kind, member, label, "
            f"value, period_start, period_end, months, seq) VALUES (1,'a','10-Q','{today}',"
            f"'{kind}','{member}','',{value},'{today}','{today}',3,{seq})"
        )
    s.query(
        "INSERT INTO country_risk VALUES ('China','2026-11-01',1.5,0.8,now()),"
        "('Israel','2026-11-01',3,0.99,now())"
    )
    assert [(c["country"], c["share"]) for c in get()["country_risk"]] == [("China", 0.2)]


def test_a_company_nothing_reaches_is_empty(api):
    assert api[3]("NONE") == {"symbol": "NONE", "measures": [], "country_risk": []}
