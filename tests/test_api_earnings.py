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


def test_per_share_figures_are_put_on_todays_share_basis():
    """ServiceNow filed $2.40 on 209m shares, then split 5-for-1 and reports
    $0.29 on 1,034m. Charted together they draw a collapse that never happened."""
    sql, _ = queries.earnings("NOW")
    assert "corporate_actions" in sql and "kind = 'split'" in sql
    assert "eps_diluted / " in sql and "eps_basic / " in sql
    # A split's factor compounds with any earlier one.
    assert "arrayProduct(" in sql


def test_a_company_that_never_split_is_left_alone():
    """arrayProduct of an EMPTY array returns 0, not 1. Dividing by it turned
    every quarter of every company that never split into null."""
    sql, _ = queries.earnings("AAPL")
    assert "if(empty(" in sql


def test_the_adjustment_keys_on_when_the_figure_was_filed():
    """Not on the period it covers: a pre-split quarter restated after the
    split is already on the new basis and must not be divided again."""
    sql, _ = queries.earnings("NOW")
    assert "x.1 > f.first_filed" in sql


def test_net_income_and_revenue_are_not_touched_by_a_split():
    sql, _ = queries.earnings("NOW")
    assert "net_income, revenue, first_filed" in sql


def test_guidance_query_prefers_the_basis_the_actual_is_on():
    sql, params = queries.eps_guidance("abbv")
    assert params["symbol"] == "ABBV"
    assert "basis = 'gaap' DESC" in sql
    assert "FROM eps_guidance FINAL" in sql
