"""Moteur de recherche en langage naturel, sans réseau."""
import pytest

from OpenGeoDataFR.services.nlp_search_engine import NLPSearchEngine, normalize_text
from OpenGeoDataFR.services.preset_library import PresetLibrary


@pytest.fixture(scope="module")
def engine():
    return NLPSearchEngine(PresetLibrary.get_presets())


def test_normalize_text():
    assert normalize_text("Zones Inondables à Saint-Étienne !") == "zones inondables a saint etienne"


@pytest.mark.parametrize("query,code,scale", [
    ("cadastre loire atlantique", "44", "departement"),
    ("risques en pays de la loire", "reg:52", "region"),
    ("bâtiments du 38", "38", "departement"),
    ("plu dans le 2a", "2A", "departement"),
])
def test_territory_detection(engine, no_network, query, code, scale):
    result = engine.parse(query)
    assert (result.territory_code, result.territory_scale) == (code, scale)


def test_theme_word_is_not_a_commune(engine, no_network):
    result = engine.parse("cadastre")
    assert not result.has_territory()


def test_flood_query_matches_risk_preset(engine, no_network):
    result = engine.parse("zones inondables")
    ids = [getattr(p, "id", p) for p in result.matched_presets]
    assert any("ppr" in str(i) or "risq" in str(i) or "inond" in str(i) for i in ids), ids


def test_empty_query(engine):
    assert not engine.parse("   ").has_territory()
