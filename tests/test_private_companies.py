"""Naming the company behind a fund's private position. Every case is a real
title from an N-PORT filing."""
import pytest

from src.transform.private_companies import company_key, company_of


@pytest.mark.parametrize("issuer, title, want", [
    # Robinhood Ventures Fund I: the class in parentheses.
    ("Databricks, Inc. (Series L Preferred Stock)", "", "Databricks, Inc"),
    ("Revolut Group Holdings Ltd (United Kingdom) (Ordinary Shares)", "", "Revolut Group Holdings Ltd"),
    ("Mercor.io Corporation (Series C Preferred Stock)", "", "Mercor"),
    ("Eleven Labs Inc. (Series D-1 Preferred Stock)", "", "ElevenLabs"),
    ("Space Exploration Technologies Corp (Class A Common Stock)", "", "SpaceX"),
    # Fundrise: the class after a comma or a dash, and a trade name.
    ("Ramp Business Corp.", "Ramp Business Corp., Series A-2 - Preferred", "Ramp Business Corp"),
    ("Intercom, Inc.", "Intercom, Inc. - Common", "Intercom, Inc"),
    ("Stryder Corp. dba Handshake", "Stryder Corp. dba Handshake, Series C", "Handshake"),
    ("Flock Group, Inc.", "Flock Group, Inc., Class A First SAFE - Preferred", "Flock Group, Inc"),
    # Destiny Tech100: the vehicle names what it holds.
    ("DXYZ SpaceX I LLC", "DXYZ SpaceX I LLC (economic exposure to Space Exploration Technologies Corp., "
     "96% Common units & stock eq.;3% Series E, 1% Series C preferred shares)", "SpaceX"),
    ("Magnitude ANC III, LLC", "Magnitude ANC III, LLC (economic exposure to Anthropic PBC. Series B Preferred Shares)",
     "Anthropic PBC"),
    ("Lemonade 18, LLC", "Lemonade 18, LLC (invested in Monzo Bank Holding Group Limited F Ordinary Shares)",
     "Monzo Bank Holding Group Limited"),
    ("DXYZ OAI I LLC", "DXYZ OAI I LLC (economic exposure to OpenAI Global LLC, Profit Participation Units)",
     "OpenAI Global LLC"),
    ("Prive Tens, LLC", "Prive Tens, LLC (invested in Tenstorrent Holdings Inc., 15.00% 12/31/2026)",
     "Tenstorrent Holdings Inc"),
    ("Hermeus Corporation - Series C Preferred Stock", "", "Hermeus Corporation"),
    ("Prive Tens, LLC", "Prive Tens, LLC (invested in Tenstorrent Holdings Inc., subordinated convertible promissory note)",
     "Tenstorrent Holdings Inc"),
    ("Axiom Space, Inc. Series C-1 Preferred Stock", "", "Axiom Space, Inc"),
])
def test_company_of(issuer, title, want):
    assert company_of(issuer, title) == want


def test_one_company_under_different_legal_names_groups_together():
    assert company_key("OpenAI Group PBC") == company_key("OpenAI Global LLC") == "openai"
    assert company_key("Databricks, Inc") == company_key("Databricks Inc.") == "databricks"
    assert company_key("Anthropic PBC") == company_key("Anthropic, PBC")


def test_a_name_that_is_only_a_suffix_word_survives():
    assert company_key("Global") == "global"


def test_a_vehicle_reads_as_one():
    from src.transform.private_companies import is_vehicle_name

    for name in ("FSTK FR, LP", "RWL AI, LLC", "AI-LLM, LLC", "SaxeCap Advisors VIII, LP", "Gaingels Fund II"):
        assert is_vehicle_name(name), name
    for name in ("Anthropic, PBC", "Ramp Business Corp", "Epic Games, Inc", "Fivetran, Inc"):
        assert not is_vehicle_name(name), name
