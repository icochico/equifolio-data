"""/v1/statements: stored statement names, caller spellings, and loud failures."""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from src.api import deps  # noqa: E402
from src.api.main import app  # noqa: E402

seen: list[dict] = []


class _FakeClient:
    def query(self, sql, parameters=None):
        seen.append(dict(parameters or {}))

        class R:
            result_rows = [("2026-06-30", "operating_cash_flow", 1.0, "2026-08-05")]
        return R()


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "s3cret")
    app.dependency_overrides[deps.get_client] = lambda: _FakeClient()
    c = TestClient(app)
    key = c.post("/v1/admin/keys", json={"email": "stmt@x.com", "plan": "pro"},
                 headers={"X-Admin-Token": "s3cret"}).json()["key"]
    yield c, {"X-API-Key": key}
    app.dependency_overrides.pop(deps.get_client, None)


def test_cash_flow_spelling_reads_the_stored_cashflow_rows(client):
    """The app asks for "cash_flow"; rows are stored as "cashflow". That mismatch
    returned an empty statement for every company for as long as it existed."""
    c, h = client
    for spelling in ("cash_flow", "cashflow"):
        seen.clear()
        r = c.get("/v1/statements/IREN", params={"statement": spelling, "period": "annual"}, headers=h)
        assert r.status_code == 200 and r.json()["rows"]
        assert seen[-1]["statement"] == "cashflow"


def test_an_unknown_statement_or_period_is_an_error_not_an_empty_list(client):
    c, h = client
    assert c.get("/v1/statements/IREN", params={"statement": "cashflows"}, headers=h).status_code == 400
    assert c.get("/v1/statements/IREN", params={"period": "a"}, headers=h).status_code == 400


def test_the_cover_page_share_count_is_reachable():
    """`dei` is not a financial statement but it is the only place the filed
    share count lives, and callers need it as a point-in-time series: a
    percent-of-shares figure computed against today's count misstates every
    earlier period for a company buying back or issuing stock."""
    from src.api.routes.data import _STATEMENTS
    assert _STATEMENTS.get("dei") == "dei"
