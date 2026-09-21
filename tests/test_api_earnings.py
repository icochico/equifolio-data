"""The earnings route: EPS as filed, with the date it was filed."""
from src.api import queries


def test_query_reads_the_filed_figure_and_the_original_filing_date():
    sql, params = queries.earnings("hive")
    assert params["symbol"] == "HIVE"
    assert "period_type = 'quarterly'" in sql
    # The newest restatement is the figure that stands...
    assert "argMaxIf(toNullable(value), filed, field = 'eps_diluted')" in sql
    # ...but the ORIGINAL filing is when the quarter became public.
    assert "min(filed) AS first_filed" in sql
    assert "ORDER BY period_end DESC" in sql


def test_absent_fields_stay_null_rather_than_becoming_zero():
    """argMaxIf over no matching rows returns 0 for a plain Float64; a quarter
    that reported no EPS must not serve an EPS of exactly zero."""
    sql, _ = queries.earnings("AAPL")
    for field in ("eps_diluted", "eps_basic", "net_income", "revenue"):
        assert f"argMaxIf(toNullable(value), filed, field = '{field}')" in sql


def test_a_quarter_with_no_earnings_line_is_not_returned():
    sql, _ = queries.earnings("AAPL")
    assert "HAVING isNotNull(eps_diluted) OR isNotNull(eps_basic) OR isNotNull(net_income)" in sql


def test_history_floor_and_limit_are_applied():
    sql, params = queries.earnings("AAPL", since="2020-01-01", limit=8)
    assert "period_end >= {since:Date}" in sql and params["since"] == "2020-01-01"
    assert params["lim"] == 8
