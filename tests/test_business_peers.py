"""Peers by what companies do, from their filed business descriptions."""
from src.transform import business_peers as bp

DOCS = {
    "SPCX": "We design, manufacture and launch advanced rockets and spacecraft. Our Starlink "
            "satellite broadband constellation serves customers. Launch services for payloads.",
    "RKLB": "Rocket Lab is an end-to-end space company delivering launch services, spacecraft "
            "manufacturing and satellite components for payloads to orbit.",
    "KO": "The Coca-Cola Company is a total beverage company selling sparkling soft drinks, "
          "water, juice and coffee through bottling partners.",
    "KDP": "Keurig Dr Pepper is a beverage company selling soft drinks, coffee and juice "
           "through bottling and distribution partners.",
    "MSFT": "This report contains forward-looking statements. Actual results may differ. "
            "We develop software, cloud computing and productivity applications.",
    "BANK": "This report contains forward-looking statements. Actual results may differ. "
            "We take deposits and make commercial loans to small businesses.",
}


def test_same_business_ranks_first_whatever_the_code():
    sims = bp.similar(bp.vectors(DOCS, min_terms=1), floor=0.0)
    assert sims["SPCX"][0][0] == "RKLB"
    assert sims["KO"][0][0] == "KDP"


def test_boilerplate_does_not_make_companies_alike():
    """Microsoft's Item 1 opens with a forward-looking notice; a bank carrying
    the same notice must not read as its peer."""
    sims = dict(bp.similar(bp.vectors(DOCS, min_terms=1), floor=0.0)["MSFT"])
    assert sims.get("BANK", 0) < 0.05


def _r(sym, sic, sim=None, cik=None, cap=1e10):
    return {"symbol": sym, "sic": sic, "cik": cik or sym, "similarity": sim, "market_cap": cap}


def test_description_leads_when_the_code_disagrees_with_the_business():
    """SpaceX files under 7370 (software); its business matches are 3760s."""
    sic = [_r("META", "7370"), _r("GOOGL", "7370"), _r("MSFT", "7372")]
    biz = [_r("RKLB", "3760", 0.17, cap=43e9), _r("PL", "3812", 0.10), _r("LUNR", "3760", 0.09)]
    got = bp.merge_peers("7370", sic, biz, 5, own_cap=830e9)
    # 7370 is a catch-all: its same-code companies are not peers once overruled.
    assert [r["symbol"] for r in got] == ["RKLB", "PL", "LUNR"]
    assert got[0]["basis"] == "business"


def test_the_code_leads_when_it_agrees_and_descriptions_replace_the_filler():
    """NVIDIA's code is right: AMD and Broadcom first, then description matches,
    then the sector filler."""
    sic = [_r("AMD", "3674"), _r("AVGO", "3674"), _r("ORCL", "7372")]
    biz = [_r("RMBS", "3674", 0.11), _r("SMCI", "3571", 0.11),
           _r("IREN", "6199", 0.14, cap=13e9), _r("CRWV", "7374", 0.12, cap=46e9)]
    got = [r["symbol"] for r in bp.merge_peers("3674", sic, biz, 7, own_cap=5.4e12)]
    # Six real peers: the sector filler (ORCL) is not needed.
    assert got == ["AMD", "AVGO", "RMBS", "SMCI", "IREN", "CRWV"]
    thin = [r["symbol"] for r in bp.merge_peers("3674", sic, biz[:1], 7, own_cap=5.4e12)]
    assert thin == ["AMD", "AVGO", "RMBS", "ORCL"]


def test_one_issuer_takes_one_slot():
    sic = [_r("GOOGL", "7370", cik=1), _r("GOOG", "7370", cik=1)]
    got = bp.merge_peers("7370", sic, [], 5)
    assert [r["symbol"] for r in got] == ["GOOGL"]


def test_one_same_group_match_is_evidence_for_the_code():
    """Gallagher (6411): Brown & Brown shares its code; insurers do not overrule it."""
    biz = [_r("BRO", "6411", 0.14), _r("UVE", "6331", 0.14), _r("CNA", "6331", 0.12)]
    assert not bp.code_disagrees("6411", 1e10, biz)


def test_decisive_matches_must_agree_with_each_other():
    """AES: a cement maker and an office REIT say nothing coherent."""
    incoherent = [_r("EXP", "3241", 0.17), _r("BXP", "6798", 0.13)]
    assert not bp.code_disagrees("4991", 1e10, incoherent)
    coherent = [_r("A", "3760", 0.15), _r("B", "3761", 0.13)]
    assert bp.code_disagrees("4991", 1e10, coherent)


def test_corporate_particulars_are_not_the_business():
    text = ("AT&T Inc. is a holding company incorporated under the laws of the State of Delaware. "
            "Its principal executive offices are in Dallas. We provide wireless and fiber broadband.")
    assert "Delaware" not in bp.clean(text) and "fiber broadband" in bp.clean(text)


def test_a_confirmed_code_puts_described_companies_first():
    from src.transform.business_peers import merge_peers
    sic_rows = [dict(symbol=s, name=s, sic="3690", industry="", sector="", market_cap=c, cik=i)
                for i, (s, c) in enumerate([("SPB", 2e9), ("ENR", 2e9), ("EOSE", 3e9)], 1)]
    biz = [dict(symbol="EOSE", name="", sic="3690", industry="", sector="", market_cap=3e9,
                cik=3, similarity=0.14),
           dict(symbol="CWEN", name="", sic="4911", industry="", sector="", market_cap=6e9, cik=9,
                similarity=0.21),
           dict(symbol="GLD", name="", sic="6221", industry="", sector="", market_cap=9e9, cik=8,
                similarity=0.20)]
    got = [r["symbol"] for r in merge_peers("3690", sic_rows, biz, 10, own_cap=1.4e9)]
    assert got[:4] == ["EOSE", "CWEN", "SPB", "ENR"]
    assert got.index("GLD") > got.index("ENR")  # a commodity trust is never promoted


def test_competitors_the_filing_names_lead_whatever_their_code():
    """Viavi files under 3674, so its code ranked semiconductor makers by size;
    its 10-K names Keysight and NetScout. A named giant far off its size
    (SIZE_RATIO) is no comparable."""
    from src.transform.business_peers import merge_peers

    sic = [{"symbol": s, "cik": i, "sic": "3674", "market_cap": 8e9} for i, s in
           enumerate(["QRVO", "SWKS", "SLAB", "RMBS", "CRUS", "SMTC"], start=10)]
    named = [{"symbol": "KEYS", "cik": 1, "sic": "3823", "market_cap": 30e9, "named": 1},
             {"symbol": "NTCT", "cik": 2, "sic": "7373", "market_cap": 1.8e9, "named": 1},
             {"symbol": "HUGE", "cik": 3, "sic": "3823", "market_cap": 900e9, "named": 1}]
    got = merge_peers("3674", sic, [], 5, own_cap=8e9, named_rows=named)
    assert [r["symbol"] for r in got] == ["KEYS", "NTCT", "QRVO", "SWKS", "SLAB"]
    assert [r["basis"] for r in got[:2]] == ["named", "named"]


def test_a_same_business_match_of_comparable_size_outranks_a_code_neighbour():
    """LightPath (infrared optics, $0.7bn) files under 3674, so its code ranked
    solar makers by size ahead of Fabrinet and Coherent, whose descriptions
    match its own (0.10, 0.08) — they never reached the top ten. A strong
    match of comparable size is the same business; a code neighbour whose
    description does not match is only the same code."""
    from src.transform.business_peers import merge_peers

    sic = [{"symbol": s, "cik": i, "sic": "3674", "market_cap": c} for i, (s, c) in
           enumerate([("DQ", 1.6e9), ("CSIQ", 1.0e9), ("ARRY", 1.1e9)], start=10)]
    biz = [{"symbol": "FN", "cik": 1, "sic": "3679", "market_cap": 12e9, "similarity": 0.104},
           {"symbol": "COHR", "cik": 2, "sic": "3827", "market_cap": 15e9, "similarity": 0.084},
           {"symbol": "HUGE", "cik": 3, "sic": "3827", "market_cap": 900e9, "similarity": 0.09}]
    got = [r["symbol"] for r in merge_peers("3674", sic, biz, 10, own_cap=7e8)]
    assert got[:5] == ["FN", "COHR", "DQ", "CSIQ", "ARRY"]
    # Far off its size it is still listed, but after the code's companies.
    assert got.index("HUGE") > got.index("ARRY")


def test_the_size_floor_follows_the_subject_down():
    """A flat $500m floor left a $50m company (Energous) with no description
    matches at all, and LightPath without Optex and Frequency Electronics. The
    floor follows the subject down to a fiftieth of its size (SIZE_RATIO),
    never below $10m and never above $500m."""
    from src.api import queries as q

    assert q.business_floor(None) == q.BUSINESS_MIN_CAP
    assert q.business_floor(1e11) == q.BUSINESS_MIN_CAP
    assert q.business_floor(7e8) == 7e8 / bp.SIZE_RATIO
    assert q.business_floor(5e7) == q.SMALL_PEER_MIN_CAP


def test_below_the_flat_floor_a_peer_must_have_revenue():
    """The flat floor kept shells out: a shell can describe the business it
    hopes to have in the same words as the real one. Under it, a match must
    have reported revenue in two consecutive years."""
    from src.api import queries as q

    for build in (q.business_peers, q.named_competitors):
        sql, params = build("WATT", own_cap=5e7)
        assert params["floor"] == q.SMALL_PEER_MIN_CAP
        assert params["flat"] == q.BUSINESS_MIN_CAP
        assert "revenue_growth_yoy" in sql
        assert build("NVDA")[1]["floor"] == q.BUSINESS_MIN_CAP
        # Above ~$25bn every match clears the flat floor: no revenue subquery.
        assert "revenue_growth_yoy" not in build("NVDA", own_cap=4e12)[0]


def test_named_competitors_are_not_cut_before_the_size_filter():
    """Alphabet is named by hundreds of filers; keeping the 30 most frequent
    before the size filter (in merge_peers) cut Meta and kept small names."""
    from src.api import queries as q
    assert q.named_competitors("GOOG")[1]["lim"] >= 200


def test_a_listed_category_ranks_its_members_before_description_matches():
    """Keel (Bitfarms) matched argenx, a biotech, at 0.107 on both describing a
    redomiciliation; the reviewed miner category outranks a similarity score."""
    from src.ingest import sic_overrides

    miners = sic_overrides.peer_code(1812477, "6199")
    sic = [_r("CLSK", miners, cap=1.8e9), _r("MARA", miners, cap=2.6e9), _r("RIOT", miners, cap=6.6e9)]
    biz = [_r("ARGX", "2836", 0.107, cap=59e9), _r("CLSK", miners, 0.145, cap=1.8e9)]
    got = [r["symbol"] for r in bp.merge_peers(miners, sic, biz, 10, own_cap=1.2e9)]
    assert got == ["CLSK", "MARA", "RIOT", "ARGX"]


def test_under_a_catch_all_code_a_business_match_outranks_a_code_neighbour_by_size():
    """SharonAI (7374, an AI cloud) listed TaskUs, LegalZoom and Yext, its
    code's companies by size, before Applied Digital, whose description matches
    and which shares the code."""
    sic = [_r("TASK", "7374", cap=8e8), _r("LZ", "7374", cap=8e8), _r("APLD", "7374", cap=5e9)]
    biz = [_r("IREN", "X01", 0.11, cap=9e9), _r("APLD", "7374", 0.09, cap=5e9)]
    got = [r["symbol"] for r in bp.merge_peers("7374", sic, biz, 10, own_cap=8.6e8)]
    assert got == ["IREN", "APLD", "TASK", "LZ"]


# ---- pairwise similarity from stored document frequencies --------------------

def test_pair_similarity_matches_the_stored_top_list_score():
    df, n = bp.document_frequencies(DOCS, min_terms=1)
    sims = bp.similar(bp.vectors(DOCS, min_terms=1), floor=0.0)
    for a, matches in sims.items():
        for b, s in matches:
            got = bp.pair_similarity(DOCS[a], DOCS[b], df, n, min_terms=1)
            assert abs(got - s) < 1e-9


def test_pair_similarity_of_identical_texts_is_one():
    df, n = bp.document_frequencies(DOCS, min_terms=1)
    assert abs(bp.pair_similarity(DOCS["KO"], DOCS["KO"], df, n, min_terms=1) - 1.0) < 1e-9


def test_pair_similarity_of_texts_sharing_only_common_words_is_zero():
    a = "alpha bravo charlie delta echo foxtrot golf hotel"
    b = "alpha bravo charlie india juliet kilo lima mike"
    ta = set(bp.terms(a)) | set(bp.terms(b))
    n = 10
    df = {t: n for t in ta}  # every term in every document: too common to count
    assert bp.pair_similarity(a, b, df, n, min_terms=1) == 0.0


def test_pair_similarity_of_an_unusable_text_is_none():
    df, n = bp.document_frequencies(DOCS, min_terms=1)
    assert bp.pair_similarity("Item 1. Item 2. Item 3. Item 4. rockets", DOCS["KO"], df, n) is None
    assert bp.pair_similarity(DOCS["KO"], "too short", df, n) is None


def test_document_frequencies_count_usable_documents_once_per_term():
    docs = dict(DOCS, JUNK="Item 1. Item 2. Item 3. Item 4.")
    df, n = bp.document_frequencies(docs, min_terms=1)
    assert n == len(DOCS)
    assert df["beverage"] == 2
