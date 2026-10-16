"""Life insurers' book swings with unrealised bond gains and losses; analysts
value them on book excluding AOCI, so the line must be mapped. ROTE is on
income to common: preferred dividends belong to the preferred holders."""
import yaml


def _map():
    with open("src/transform/gaap_map.yaml") as fh:
        return {e["field"]: e for e in yaml.safe_load(fh) if isinstance(e, dict) and "field" in e}


def test_aoci_is_mapped_from_its_us_gaap_tag():
    e = _map()["aoci"]
    assert e["statement"] == "balance" and e["sign"] == "as_reported"
    assert "AccumulatedOtherComprehensiveIncomeLossNetOfTax" in e["tags"]


def test_income_to_common_and_preferred_dividends_are_mapped():
    m = _map()
    assert "NetIncomeLossAvailableToCommonStockholdersBasic" in m["net_income_to_common"]["tags"]
    assert "PreferredStockDividendsIncomeStatementImpact" in m["preferred_dividends"]["tags"]
