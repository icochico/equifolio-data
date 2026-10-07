from src import prod_guard

GOOD = {
    "APP_ENV": "production",
    "POSTGRES_PASSWORD": "x" * 24,
    "CLICKHOUSE_PASSWORD": "y" * 24,
    "REDIS_PASSWORD": "z" * 24,
    "ADMIN_TOKEN": "t" * 40,
    "SEC_USER_AGENT": "Equifolio ops ops@equifolio.ai",
}


def test_outside_production_nothing_is_refused():
    assert prod_guard.problems({"POSTGRES_PASSWORD": "change_me"}) == []


def test_a_complete_production_environment_passes():
    assert prod_guard.problems(GOOD) == []


def test_repository_placeholders_are_refused():
    for key, value in [("POSTGRES_PASSWORD", "change_me"), ("ADMIN_TOKEN", "ci-admin-token"),
                       ("REDIS_PASSWORD", ""), ("CLICKHOUSE_PASSWORD", "short")]:
        assert len(prod_guard.problems({**GOOD, key: value})) == 1, key


def test_an_anonymous_sec_user_agent_is_refused():
    assert prod_guard.problems({**GOOD, "SEC_USER_AGENT": "findata/0.1 (contact: dev@example.com)"})
