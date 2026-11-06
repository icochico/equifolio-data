"""/v1/research reads each analyst placement once."""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from src.api import auth, deps, keys  # noqa: E402
from src.api.main import app  # noqa: E402


class _CH:
    def __init__(self):
        self.sql: list[str] = []

    def query(self, sql, parameters=None):
        self.sql.append(sql)
        return type("R", (), {"result_rows": []})()


def test_research_reads_placements_with_final():
    """analyst_placements is a replacing merge tree keyed on the placement: a
    re-extracted row sits beside its earlier copy until a merge, and the
    endpoint counted both."""
    fake = _CH()
    app.dependency_overrides[deps.get_client] = lambda: fake
    try:
        key, h = auth.mint_key()
        keys.store(h, "pro", "pro@example.com")
        r = TestClient(app).get("/v1/research/AAPL", headers={"X-API-Key": key})
    finally:
        app.dependency_overrides.pop(deps.get_client, None)
    assert r.status_code == 200
    assert any("FROM analyst_placements FINAL" in s for s in fake.sql), fake.sql
