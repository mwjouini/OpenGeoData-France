"""Résolution des territoires, sans réseau (réponses geo.api simulées)."""
import json

import pytest

from OpenGeoDataFR.clients import geo_resolver


@pytest.mark.parametrize("code,expected", [
    ("38185", True), ("2A004", True), ("2b033", True), ("3818", False), ("ABCDE", False), ("", False),
])
def test_is_insee(code, expected):
    assert geo_resolver.is_insee(code) is expected


def _fake_api(routes, calls):
    def fetch(url, timeout_ms=None, **kwargs):
        calls.append(url)
        for fragment, payload in routes.items():
            if fragment in url:
                if isinstance(payload, Exception):
                    raise payload
                return json.dumps(payload).encode("utf-8")
        raise RuntimeError(f"404 not found: {url}")
    return fetch


def test_department_sorted_by_population(monkeypatch):
    calls = []
    routes = {"/departements/38/communes": [
        {"nom": "Petite", "code": "38001", "population": 10},
        {"nom": "Grenoble", "code": "38185", "population": 158000},
    ]}
    monkeypatch.setattr(geo_resolver, "fetch_url_bytes", _fake_api(routes, calls))
    communes = geo_resolver.resolve_communes("dep:38")
    assert [c["code"] for c in communes] == ["38185", "38001"]


def test_region_is_not_enumerated(no_network):
    assert geo_resolver.resolve_communes("reg:84") == []


def test_network_failure_never_invents_a_commune(no_network):
    assert geo_resolver.resolve_communes("Grenoble") == []
    assert geo_resolver.resolve_communes("38185") == []


def test_postal_code_fallback(monkeypatch):
    calls = []
    routes = {"codePostal=38000": [{"nom": "Grenoble", "code": "38185"}]}
    monkeypatch.setattr(geo_resolver, "fetch_url_bytes", _fake_api(routes, calls))
    communes = geo_resolver.resolve_communes("38000")
    assert communes == [{"nom": "Grenoble", "code": "38185"}]
    assert any("/communes/38000" in url for url in calls), "Le code INSEE doit être essayé avant le code postal"


def test_comma_list_is_deduplicated(monkeypatch):
    calls = []
    routes = {"/communes/38185": {"nom": "Grenoble", "code": "38185"}}
    monkeypatch.setattr(geo_resolver, "fetch_url_bytes", _fake_api(routes, calls))
    communes = geo_resolver.resolve_communes("38185, 38185")
    assert [c["code"] for c in communes] == ["38185"]


def test_invalid_epci_is_rejected(no_network):
    assert geo_resolver.resolve_communes("epci:12AB") == []
