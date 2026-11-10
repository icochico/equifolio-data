"""The code peers are ranked by: a listed filer's category, else its SIC."""
from src.ingest import sic_overrides


def test_a_listed_miner_is_ranked_with_the_other_miners_not_the_lenders():
    bitdeer, riot = sic_overrides.peer_code(1899123, "6199"), sic_overrides.peer_code(1167419, "6199")
    assert bitdeer == riot and sic_overrides.is_category(bitdeer)
    # Walker & Dunlop, a lender, keeps its filed code.
    assert sic_overrides.peer_code(1497770, "6199") == "6199"
    # Three characters: no SIC's three-digit group can join it.
    assert len(bitdeer) == 3 and not bitdeer[0].isdigit()


def test_the_categories_never_share_a_code():
    codes = {sic_overrides.peer_code(cik, "6199") for cik in sic_overrides.OVERRIDES}
    assert len(codes) == len({o.category for o in sic_overrides.OVERRIDES.values()})


def test_the_sql_expression_agrees_with_the_python():
    from chdb import session

    s = session.Session()
    expr = sic_overrides.peer_code_sql("cik", "sic")
    for cik, sic in ((1899123, "6199"), (1497770, "6199"), (320193, "3571")):
        got = s.query(f"SELECT {expr} FROM (SELECT toUInt64({cik}) AS cik, '{sic}' AS sic)", "CSV")
        assert str(got).strip().strip('"') == sic_overrides.peer_code(cik, sic)
