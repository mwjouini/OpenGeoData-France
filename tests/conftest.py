"""Configuration pytest : démarre une QgsApplication hors écran et rend le plugin importable."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qgis.testing import start_app  # noqa: E402

QGIS_APP = start_app()


class NetworkBlocked(RuntimeError):
    """Levée quand un test tente un accès réseau non simulé."""


@pytest.fixture
def no_network(monkeypatch):
    """Coupe tout accès réseau du plugin : chaque appel lève NetworkBlocked."""
    from OpenGeoDataFR.utils import ssl_helper
    from OpenGeoDataFR.clients import geo_resolver
    from OpenGeoDataFR.services import nlp_search_engine

    def blocked(url, *args, **kwargs):
        raise NetworkBlocked(url)

    for module in (ssl_helper, geo_resolver, nlp_search_engine):
        monkeypatch.setattr(module, "fetch_url_bytes", blocked, raising=False)
    return blocked
