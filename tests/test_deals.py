"""Acquisitions and disposals read from 8-K items. Texts are real filings,
trimmed to the item."""
from src.ingest.deals import parse_deal, self_names


def test_a_completed_all_stock_acquisition_counts_the_shares():
    d = parse_deal(
        "Item 2.01 Completion of Acquisition or Disposition of Assets. As previously announced, on "
        "June 16, 2026, Space Exploration Technologies Corp. (the “Company”), X67 Inc., a wholly "
        "owned subsidiary of the Company (“Merger Sub”), and Anysphere, Inc. (“Cursor”) entered "
        "into an Agreement and Plan of Merger (the “Merger Agreement”), which provided for the "
        "merger of Merger Sub with and into Cursor, with Cursor surviving the merger as a wholly "
        "owned subsidiary of the Company. On August 14, 2026 the Merger became effective, and the "
        "shares of Cursor’s common stock were converted into the right to receive an aggregate of "
        "389,289,254 shares of the Company’s Class A common stock, based on an implied equity "
        "value of Cursor of $60.0 billion. Item 3.02 Unregistered Sales of Equity Securities. "
        "The information set forth in Item 2.01 is incorporated by reference.",
        "Space Exploration Technologies Corp.")
    assert (d["status"], d["role"], d["counterparty"]) == \
        ("completed", "acquirer", "Anysphere, Inc.")
    assert (d["consideration"], d["shares_issued"], d["form"]) == (60e9, 389_289_254, "stock")


def test_an_acquisition_announced_only_under_item_3_02():
    d = parse_deal(
        "Item 3.02 Unregistered Sales of Equity Securities On September 26, 2026, Advanced Micro "
        "Devices, Inc. (the “Company”) entered into an Agreement and Plan of Merger (the “Merger "
        "Agreement”) to acquire all of the equity interests in World Labs Technologies, Inc. "
        "(“World Labs”) (the “Acquisition”) for a total purchase price of approximately $8.2 "
        "billion to be paid in shares of the Company’s common stock.",
        "ADVANCED MICRO DEVICES INC")
    assert (d["status"], d["role"], d["counterparty"]) == \
        ("announced", "acquirer", "World Labs Technologies, Inc.")
    assert (d["consideration"], d["form"]) == (8.2e9, "stock")


def test_the_filer_by_its_own_short_name():
    text = ("Item 2.01. Completion of Acquisition or Disposition of Assets. On November 10, 2025, "
            "Parker-Hannifin Corporation (“Parker”) entered into an Agreement and Plan of Merger "
            "with Prosper Merger Sub Corp., a Delaware corporation and wholly owned subsidiary of "
            "Parker (“Merger Sub”), Filtration Group Corporation, a Delaware corporation "
            "(“Filtration Group”). Parker agreed to acquire Filtration Group for a cash purchase "
            "price of $9.25 billion. On August 13, 2026, Parker completed the Merger.")
    assert "Parker" in self_names(text, "PARKER-HANNIFIN CORP")
    d = parse_deal(text, "PARKER-HANNIFIN CORP")
    assert (d["role"], d["counterparty"], d["cash"], d["form"]) == \
        ("acquirer", "Filtration Group Corporation", 9.25e9, "cash")


def test_a_counterparty_described_as_a_company_is_not_the_filer():
    d = parse_deal(
        "Item 2.01 Completion of Acquisition or Disposition of Assets On June 8, 2026, the "
        "Company, Novanta Medical Technologies Corp., a Delaware corporation and an indirect "
        "subsidiary of the Company (“ Buyer ”), Runway Midco, LLC, a Delaware limited liability "
        "company (“ Seller ”), entered into an Equity Purchase Agreement, pursuant to which Buyer "
        "agreed to acquire from Seller all of the issued and outstanding equity interests for a "
        "cash purchase price of $1.2 billion.", "Novanta Inc")
    assert d["role"] == "acquirer"


def test_contingent_payments_are_kept_apart_from_the_price():
    d = parse_deal(
        "Item 1.01. Entry into a Material Definitive Agreement. On August 3, 2026, Harrow, Inc. "
        "(the “Company”) entered into an Asset Purchase Agreement with Viatris Inc. (“Viatris”), "
        "pursuant to which the Company agreed to acquire the global rights to TYRVAYA. As "
        "consideration for the Acquisition, the Company will pay Viatris thirty million dollars "
        "($30,000,000) in cash at the closing and has agreed to pay up to an additional seventy "
        "million dollars ($70,000,000) in contingent milestone payments.", "Harrow, Inc.")
    assert (d["role"], d["consideration"], d["contingent"], d["form"]) == \
        ("acquirer", 30e6, 70e6, "cash")


def test_a_sale_and_a_takeover_are_the_other_sides():
    sold = parse_deal(
        "Item 2.01 Completion of Acquisition or Disposition of Assets On June 24, 2026, SSR Mining "
        "Inc. (the “Company”) completed the previously announced sale of its ownership stake in "
        "the Çöpler mine to Cengiz Holding A.Ş. for a purchase price of approximately $1.49 "
        "billion in cash.", "SSR MINING INC.")
    assert (sold["role"], sold["consideration"]) == ("seller", 1.49e9)
    taken = parse_deal(
        "Item 1.01 Entry into a Material Definitive Agreement. Centerspace (the “Company”) entered "
        "into an Agreement and Plan of Merger with Independence Realty Trust, Inc. (“IRT”), "
        "pursuant to which a wholly owned subsidiary of IRT would merge with and into Centerspace, "
        "with Centerspace surviving the Company Merger as a wholly owned subsidiary of IRT.",
        "Centerspace")
    assert (taken["role"], taken["counterparty"]) == ("target", "Independence Realty Trust, Inc.")


def test_financings_and_cross_references_are_not_deals():
    notes = ("Item 1.01. Entry into a Material Definitive Agreement. On July 14, 2026, AutoZone, "
             "Inc. (the “Company”) completed the sale of $850,000,000 aggregate principal amount "
             "of its 4.950% Senior Notes due 2031 pursuant to a Purchase Agreement.")
    assert parse_deal(notes, "AUTOZONE INC") is None
    placement = ("Item 1.01. Entry into a Material Definitive Agreement On August 12, 2026, the "
                 "Company entered into a securities purchase agreement with certain investors, "
                 "under which the Company agrees to sell to the investors 21,520,803 shares in a "
                 "private placement for an aggregate purchase price of approximately $30 million.")
    assert parse_deal(placement, "Singularity Future Technology Ltd.") is None


def test_a_closing_reported_beside_its_loan_is_a_completed_deal():
    """Viavi closed Spirent's test business under Item 1.01 with the term loan
    that paid for it, and filed no Item 2.01. The seller named in the closing
    sentence ("from Keysight") is not the business bought."""
    text = ("Item 1.01 Entry into a Material Definitive Agreement. On October 16, 2025 (the "
            "“Closing Date”), Viavi Solutions Inc. (the “Company”) completed its previously "
            "announced acquisition of Spirent Communications plc’s high-speed ethernet, network "
            "security and channel emulation testing business from Keysight Technologies, Inc. "
            "(the “Transaction”). In connection with the closing of the Transaction on the Closing "
            "Date, the Company entered into a term loan credit agreement (the “Term Loan Credit "
            "Agreement”) with Wells Fargo Bank, National Association (“Wells Fargo”), as agent, "
            "and the lenders party thereto, in an aggregate principal amount of $600 million.")
    deal = parse_deal(text, "VIAVI SOLUTIONS INC.")
    assert (deal["status"], deal["role"], deal["counterparty"]) == (
        "completed", "acquirer", "Spirent Communications")


def test_a_past_acquisition_mentioned_in_a_loan_is_not_this_filings_deal():
    text = ("Item 1.01 Entry into a Material Definitive Agreement. On March 2, 2026, the Company "
            "entered into a credit agreement with Bank of America, N.A., as agent, providing a "
            "$500 million revolving facility for general corporate purposes. " * 6
            + "In 2023 the Company completed its acquisition of Acme Widgets, Inc.")
    assert parse_deal(text, "Example Corp") is None


def test_a_buyer_called_parent_is_not_the_target():
    """CrowdStrike, Vertex, Gilead and six more stood as the targets of their
    own acquisitions: "the Company" was the other party."""
    d = parse_deal(
        "Item 1.01. Entry into a Material Definitive Agreement. On November 22, 2026, CrowdStrike Holdings, "
        "Inc., a Delaware corporation (“ Parent ”), entered into an Agreement and Plan of Merger (the “ Merger "
        "Agreement ”) among Parent, Neon Speedway, Inc., a Delaware corporation and a wholly owned direct "
        "Subsidiary of Parent (“ Merger Sub ”), and Zscaler, Inc., a Delaware corporation (the “ Company ”), "
        "pursuant to which Merger Sub will merge with and into the Company (the “ Merger ”), with the Company "
        "surviving as a direct, wholly owned Subsidiary of Parent.", "CrowdStrike Holdings, Inc.")
    assert (d["role"], d["counterparty"]) == ("acquirer", "Zscaler, Inc.")


def test_the_target_of_a_merger_is_still_the_target():
    d = parse_deal(
        "Item 1.01. Entry into a Material Definitive Agreement. On August 6, 2026, Zscaler, Inc., a Delaware "
        "corporation (the “Company”), entered into an Agreement and Plan of Merger with CrowdStrike Holdings, "
        "Inc., a Delaware corporation (“Parent”), and Neon Speedway, Inc. (“Merger Sub”). Merger Sub will merge "
        "with and into the Company (the “Merger”), with the Company surviving as a wholly owned subsidiary of "
        "Parent.", "Zscaler, Inc.")
    assert d["role"] == "target" and "Merger Sub" not in d["counterparty"]


def test_a_purchase_through_a_subsidiary_named_purchaser():
    d = parse_deal(
        "Item 1.01 Entry into a Material Definitive Agreement. On December 19, 2026, Trane Technologies plc (the "
        "“Company”) and its wholly owned indirect subsidiary, Trane Camden Holding Company LLC, a Delaware limited "
        "liability company (the \"Purchaser\"), entered into an Equity Purchase Agreement with Amsted Industries "
        "Incorporated, a Delaware corporation (the \"Seller Parent\"), and Baltimore Aircoil Company, Inc., a "
        "Delaware corporation (\"BAC\"). The Purchaser will acquire from the Seller 100% of the shares of BAC, based "
        "on an enterprise base purchase price of $6,750,000,000.", "Trane Technologies plc")
    assert (d["role"], d["consideration"]) == ("acquirer", 6.75e9)


def test_a_termination_fee_and_a_slip_are_not_the_price():
    def price(words):
        d = parse_deal(
            "Item 1.01 Entry into a Material Definitive Agreement. On June 10, 2026, Figure Technology Solutions, "
            "Inc., a Nevada corporation (the “Company”), entered into an Agreement and Plan of Merger with Kiavi, "
            "Inc., a Delaware corporation (“Kiavi”). The Company agreed to acquire Kiavi. " + words,
            "Figure Technology Solutions, Inc.")
        return d["consideration"], d["cash"]
    assert price("The Company would pay Kiavi a termination fee of $650,000,000 in cash.") == (None, None)
    assert price("The Company will pay $532,426,000 million in cash.") == (None, None)
    assert price("The Company will pay $30,000,000 in cash.") == (30e6, 30e6)
    # With shares paid as well the cash is a part of the price.
    assert price("It will pay $14.1 billion in cash and 144.5 million shares of common stock.") == (None, 14.1e9)


def test_a_closing_reported_only_for_the_shares_it_issued_is_completed():
    d = parse_deal(
        "Item 3.02 Unregistered Sales of Equity Securities. University of Chicago Transaction The "
        "information set forth under Item 8.01 of the Current Report on Form 8-K filed by IonQ, Inc. "
        "is incorporated by reference into this Item 3.02. " + "The issuance was made in reliance on "
        "the private offering exemption of Section 4(a)(2) of the Securities Act of 1933. " * 7 +
        "Skyloom Global Acquisition On January 26, "
        "2026, the Company completed its previously announced acquisition (the “Skyloom Acquisition”) "
        "of all of the issued and outstanding shares of common stock of Skyloom Global Corp., a "
        "Delaware corporation (“Skyloom”), pursuant to the terms of the Agreement and Plan of Merger, "
        "dated as of November 6, 2025, by and among the Company, Skyloom, Saxophone Intermediary Sub "
        "Inc., a Delaware corporation and a wholly-owned subsidiary of the Company.", "IonQ, Inc.")
    assert (d["status"], d["role"], d["counterparty"]) == ("completed", "acquirer", "Skyloom Global Corp.")


_TALEN = ("Introductory Note As previously announced on July 17, 2025, Talen Energy Corporation (the “Company”), "
          "through its wholly owned subsidiary, Talen Generation, LLC (“Talen Generation”), entered into two purchase "
          "and sale agreements (collectively, the “Purchase Agreements”) with affiliates of Caithness Energy, L.L.C., "
          "pursuant to which Talen Generation agreed to purchase the (i) Freedom Generating Station for $1.46 billion "
          "in cash (the “Freedom Acquisition”) and (ii) Guernsey Power Station for $2.33 billion in cash (the "
          "“Guernsey Acquisition” and together with the Freedom Acquisition, the “Acquisitions”). On November 25, 2025 "
          "(the “Closing Date”), the Company consummated the Acquisitions. Item 2.01. Completion of Acquisition or "
          "Disposition of Assets. The disclosure set forth under the Introductory Note of this Report is incorporated "
          "into this Item 2.01 by reference.")


def test_two_purchases_consummated_through_a_subsidiary():
    d = parse_deal(_TALEN, "Talen Energy Corp")
    assert (d["status"], d["role"], d["form"]) == ("completed", "acquirer", "cash")
    assert d["consideration"] == d["cash"] == 3.79e9
    assert d["counterparty"] != "Talen Generation, LLC"  # its own subsidiary


def test_shares_of_the_company_named_after_their_par_value():
    d = parse_deal(
        "Item 2.01. Completion of Acquisition or Disposition of Assets. Talen Energy Corporation (the “Company”) "
        "entered into an Agreement and Plan of Merger pursuant to which the Company agreed to indirectly acquire all "
        "of the equity interests of certain affiliates of ECP. The purchase price was $3.45 billion, comprised of (a) "
        "approximately $2.55 billion in cash, and (b) 2,399,998 shares of common stock, par value $0.001 per share, "
        "of the Company. On June 15, 2026, the Company consummated the Acquisition.", "Talen Energy Corp")
    assert (d["status"], d["role"], d["form"]) == ("completed", "acquirer", "mixed")
    assert (d["consideration"], d["cash"], d["shares_issued"]) == (3.45e9, 2.55e9, 2_399_998)
