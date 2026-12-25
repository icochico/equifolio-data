"""Paid AI runs only for a person's request."""

import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from src import ai
from src.api import auth, deps
from src.api.main import app
from src.api.routes import data
from src.scheduler import JOBS
from src.transform import on_demand

SRC = Path(__file__).parent.parent / "src"


def sdk(monkeypatch, usage=None):
    """The Anthropic package, which the test environment does not carry."""
    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(
        Anthropic=lambda api_key: SimpleNamespace(
            messages=SimpleNamespace(create=lambda **kw: SimpleNamespace(usage=usage)))))


def test_no_key_is_handed_out_unless_someone_asked(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a")
    monkeypatch.setenv("TYPESAFE_API_KEY", "t")
    sdk(monkeypatch)
    assert (ai.key("TYPESAFE_API_KEY"), ai.claude()) == ("", None)
    with ai.on_demand():
        assert ai.key("TYPESAFE_API_KEY") == "t"
        assert ai.claude() is not None
    assert ai.key("TYPESAFE_API_KEY") == ""


def test_nothing_else_reads_the_keys():
    """A new use of AI goes through the door in src/ai.py."""
    direct = re.compile(
        r"environ[^\n]*(ANTHROPIC|TYPESAFE)|getenv\([^\n]*(ANTHROPIC|TYPESAFE)|Anthropic\("
    )
    assert [
        str(p.relative_to(SRC)) for p in SRC.rglob("*.py")
        if p.name != "ai.py" and direct.search(p.read_text())
    ] == []


def test_only_a_press_or_an_operator_opens_the_door():
    """`on_demand()` is entered by the endpoint's module and by `__main__` blocks."""
    for p in SRC.rglob("*.py"):
        text = p.read_text()
        if p.name in ("ai.py", "on_demand.py", "displayed.py") or "on_demand()" not in text:
            continue
        before = text.split('if __name__ == "__main__"')[0]
        assert "with on_demand()" not in before and "ai.on_demand()" not in before, p
    callers = [p.relative_to(SRC) for p in SRC.rglob("*.py")
               if "transform import on_demand" in p.read_text()]
    assert callers == [Path("api/routes/ai.py")]
    # The audit of what the app shows runs behind the same press.
    assert [p.relative_to(SRC) for p in SRC.rglob("*.py") if "displayed.run(" in p.read_text()] == [
        Path("api/routes/ai.py")]


def test_no_scheduled_job_is_an_ai_job():
    assert not {"classify:8k", "derive:segment-markets"} & set(JOBS)


def test_a_press_adds_up_what_its_calls_cost(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a")
    usage = SimpleNamespace(input_tokens=1_000_000, output_tokens=100_000,
                            cache_read_input_tokens=0, cache_creation_input_tokens=None)
    sdk(monkeypatch, usage)
    with ai.on_demand() as spent:
        ai.claude().messages.create(model="claude-opus-5-6")
        ai.claude().messages.create(model="claude-haiku-5-5")
    assert spent.usd == pytest.approx(6.0 + 5 * 0.15)


class CH:
    def query(self, sql, parameters=None):
        return SimpleNamespace(result_rows=[(7,)] if parameters["symbol"] == "ACME" else [])


def test_a_long_haiku_prompt_costs_five_times_as_much():
    use = lambda fresh, cached: SimpleNamespace(
        input_tokens=fresh, output_tokens=1_000, cache_read_input_tokens=cached, cache_creation_input_tokens=0)
    cost = lambda model, u: (spent := ai.Spent(), spent.add(model, u), spent.usd)[2]
    assert cost("claude-haiku-5-5", use(100_000, 0)) == pytest.approx(0.0105)
    assert cost("claude-haiku-5-5", use(100_000, 100_000)) == pytest.approx(0.0575)
    assert cost("claude-opus-5-6", use(200_000, 0)) == pytest.approx(0.82)


def test_a_step_that_fails_does_not_stop_the_others():
    def bad(*a):
        raise RuntimeError("down")

    seen = []
    steps = {"a": bad, "b": lambda ch, s, cik: seen.append((s, cik, ai._pressed.get() is not None)) or 3}
    got = on_demand.refresh(CH(), "ACME", steps=steps)
    assert (got["steps"], got["failed"], seen) == ({"b": 3}, ["a"], [("ACME", 7, True)])
    assert on_demand.refresh(CH(), "ACME", {"b"}, steps)["failed"] == []
    assert on_demand.refresh(CH(), "NONE", steps=steps)["steps"] == {}


@pytest.fixture
def post(monkeypatch):
    asked = []
    monkeypatch.setattr(on_demand, "refresh", lambda ch, s, only=None: asked.append((s, only)) or
                        {"symbol": s, "steps": {"laws": 2}, "failed": [], "cost_usd": 0.4})
    app.dependency_overrides[deps.get_client] = lambda: None

    def go(path, plan):
        app.dependency_overrides[data.require_plan] = lambda: auth.PLANS[plan]
        return TestClient(app).post(path)

    yield go, asked
    app.dependency_overrides.pop(deps.get_client, None)
    app.dependency_overrides.pop(data.require_plan, None)


def test_the_endpoint_is_for_the_app_only(post):
    go, asked = post
    outside = next(n for n, p in auth.PLANS.items() if not p.internal)
    assert go("/v1/ai/refresh/acme", outside).status_code == 403 and asked == []
    r = go("/v1/ai/refresh/acme", "internal")
    assert (r.status_code, r.json()["cost_usd"]) == (200, 0.4)
    assert go("/v1/ai/refresh/acme?only=markets", "internal").status_code == 200
    assert go("/v1/ai/refresh/acme?only=nope", "internal").status_code == 422
    assert asked == [("ACME", None), ("ACME", {"markets"})]
