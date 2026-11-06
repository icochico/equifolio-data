"""Peers by SIC industry and size, from filings."""
from __future__ import annotations

from src.api import queries


def test_industry_matches_come_before_sector_fillers():
    """Scoring the two together reads as more sophisticated and is worse:
    Coca-Cola's peers picked up Procter & Gamble, GE Vernova and Merck ahead of
    Keurig Dr Pepper, because a $300bn company in the same broad sector scored
    better than a $45bn one in the same actual industry."""
    sql, _ = queries.peers("KO")
    # Three tiers now: exact SIC code (0), SIC three-digit industry group (1),
    # sector filler (2). The exact code must still outrank both.
    assert "multiIf(p.sic != '' AND p.sic = (SELECT sic FROM me), 0," in sql
    assert "substring(p.sic, 1, 3)" in sql, "the industry-group tier must exist"
    order = sql.rsplit("ORDER BY", 1)[1]
    assert order.index("sic_tier") < order.index("abs(log("), (
        "the industry tier must be the first sort key")


def test_size_closeness_is_measured_on_a_log_scale():
    """On a linear scale every megacap's peers would be the other megacaps and
    nothing else would rank at all."""
    sql, _ = queries.peers("AAPL")
    # Asserted on the intent, not the column alias: the ranking moved into a
    # subquery for the per-issuer dedupe, and pinning `c.mcap` made a pure
    # refactor look like a behaviour change.
    assert "abs(log(" in sql and "log((SELECT mcap FROM my_cap))" in sql


def test_a_company_is_not_its_own_peer():
    sql, _ = queries.peers("AAPL")
    assert "p.symbol != {symbol:String}" in sql


def test_companies_without_a_market_cap_cannot_be_ranked():
    sql, _ = queries.peers("AAPL")
    assert "c.mcap > 0" in sql


def test_a_blank_sic_never_counts_as_an_industry_match():
    """Two companies the SEC has no code for are not in the same industry."""
    sql, _ = queries.peers("AAPL")
    assert "p.sic != '' AND p.sic = (SELECT sic FROM me)" in sql


def test_the_subject_identity_is_read_directly():
    """Deriving it from the first peer would label every peer 'same industry'
    whenever the top match came from the sector filler."""
    sql, params = queries.peer_identity("aapl")
    assert "FROM company_profiles" in sql and "LIMIT 1" in sql
    assert params == {"symbol": "AAPL"}


def test_gross_margin_ranks_between_industry_and_size():
    """Two companies can share a SIC code and sell a different dollar of revenue.

    T1 Energy earns 19.6% gross margin; its SIC neighbours included one name at
    85% and another stored at 2996%. Ranking those alongside real solar
    manufacturers is what put an 11x sales multiple on a company the market
    prices at 2.1x.
    """
    sql, params = queries.peers("TE", limit=10)
    assert "gross_margin" in sql, "margin must take part in the ranking"
    # The LAST ORDER BY is the one that ranks the output; an earlier one now
    # belongs to the window function that picks a single ticker per issuer.
    order = sql.rsplit("ORDER BY", 1)[1]
    assert order.index("sic") < order.index("gm") < order.index("mcap"), (
        "industry outranks margin, margin outranks size"
    )
    assert params["symbol"] == "TE"


def test_gross_margin_is_a_tier_not_a_filter():
    """An off-band peer still ranks, just below the comparable ones — otherwise
    a thin SIC code would return an empty list rather than a rough one."""
    sql, _ = queries.peers("TE")
    where = sql.split("ORDER BY")[0].split("WHERE")[1]
    assert "gm" not in where, f"margin must not narrow the result set: {where}"


def test_an_impossible_margin_is_not_ranked_on():
    """A margin stored as 2996% is a data fault, not a business to compare to."""
    sql, _ = queries.peers("TE")
    assert "g.gm > 1" in sql and "g.gm < 95" in sql


def test_a_company_is_not_its_own_peer_through_another_share_class():
    """The subject's own siblings share its CIK, and a symbol check misses them.

    Alphabet was returned as a peer of Alphabet (GOOG beside GOOGL), and Core
    Scientific filled three of CleanSpark's slots with CORZ, CORZZ and CORZW —
    one company's common, its second class and its warrant, none of them a
    comparable business.
    """
    sql, _ = queries.peers("GOOG")
    assert "p.cik != (SELECT cik FROM me)" in sql, "same-issuer siblings must be excluded"


def test_one_ticker_per_issuer_survives():
    """Otherwise a single company occupies several slots inside the LIMIT and
    crowds out real peers."""
    sql, _ = queries.peers("CLSK")
    assert "PARTITION BY p.cik" in sql
    assert "WHERE rn = 1" in sql
    # Highest market cap wins, which is always the common stock: a warrant or a
    # thin second class never carries the larger capitalisation.
    assert "ORDER BY c.mcap DESC" in sql


def test_an_industry_group_outranks_a_bare_sector_match():
    """SIC's four-digit code is finer than an industry.

    Lumentum is the only company in 3669 above $9bn; Ciena and Fabrinet sit in
    3661 and Coherent in 3827. With only an exact-code tier and a sector filler,
    the filler matched on size across all of Technology and returned Electronic
    Arts — a video-game publisher — as a peer of an optical-components maker.
    """
    sql, _ = queries.peers("LITE")
    # The middle tier admits the three-digit group...
    assert "substring(p.sic, 1, 3) " in sql
    assert "= substring((SELECT sic FROM me), 1, 3), 1," in sql
    # ...and a sector-only match outranks neither industry tier while the
    # industry peer is within a hundredfold of the subject's size.
    assert "sic_code_tier > 1 AND size_tier = 0, 4," in sql


def test_a_hundredfold_size_gap_drops_an_industry_match_below_the_sector():
    """Apple's exact code, 3571, holds One Stop Systems and Zepp at a few
    hundred million dollars, and JPMorgan's 6021 holds community banks. Ranked
    ahead of every same-sector company of comparable scale, they filled the
    peer lists of the two largest companies in their industries.
    """
    sql, _ = queries.peers("AAPL")
    assert f"<= {queries._FAR_SIZE_LOG}, 1, 2) AS size_tier" in sql
    # Industry within 100x ranks first; comparable-size sector next (4); an
    # industry match beyond 100x only after that (5, 6).
    assert "sic_code_tier <= 1 AND size_tier <= 1, size_tier * 2 + sic_code_tier" in sql
    assert "sic_code_tier <= 1, 5 + sic_code_tier" in sql


def test_size_outranks_code_exactness_inside_an_industry():
    """Turtle Beach shares Lumentum's exact SIC code at 0.3% of its size.

    A $0.2bn company does not price like a $67bn one whatever the code says, so
    a same-GROUP peer of comparable scale (Ciena) must rank above a same-CODE
    microcap — while neither is ever beaten by a bare sector match.
    """
    sql, _ = queries.peers("LITE")
    assert "size_tier * 2 + sic_code_tier" in sql, (
        "inside a real industry match, scale must outrank code exactness"
    )
    assert "abs(log(c.mcap) - log((SELECT mcap FROM my_cap)))" in sql


def test_an_exchange_traded_note_is_not_a_peer():
    """UBS AG's ETRACS notes share the bank's CIK, SIC and market value; UCIB
    ranked as a JPMorgan peer. UiPath must not match iPath."""
    import re

    sql, _ = queries.peers("JPM")
    assert "NOT IN (SELECT DISTINCT symbol FROM fails_to_deliver" in sql
    pattern = queries._NOTE_PATTERN.replace("\\\\", "\\")
    assert re.search(pattern, "UBS AG LONDON BRETRACS UBS BLO")
    assert re.search(pattern, "BARCLAYS BK PLC IPATH ETN LKD")
    assert not re.search(pattern, "UIPATH INC CL A")
    assert not re.search(pattern, "JPMORGAN CHASE & CO COM STK")


def test_the_note_check_reads_only_the_candidates_fails():
    """It scanned two years of every symbol's fails file, a regex per row,
    for one company's peers; symbol leads the table's key."""
    sql, _ = queries.peers("JPM")
    ftd = sql[sql.index("FROM fails_to_deliver"):]
    ftd = ftd[:ftd.index("c.mcap > 0")]
    assert "symbol IN (SELECT symbol FROM company_profiles" in ftd
