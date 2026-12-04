"""Détection du type de ressource data.gouv.fr."""
import pytest

from OpenGeoDataFR.clients.data_gouv_client import DataGouvClient


@pytest.mark.parametrize("fmt,url,expected", [
    ("csv", "https://x.fr/tableau.csv", "table"),
    ("", "https://x.fr/data/tableau.csv", "table"),
    ("geojson", "https://x.fr/a.json", "file_vector"),
    ("", "https://data.geopf.fr/wms-r/ows?SERVICE=WMS", "wms"),
    ("", "https://x.fr/geoserver/ows?service=WFS&typename=tab", "wfs"),
    ("", "https://x.fr/archive.zip", "file_vector"),
    ("tif", "https://x.fr/mnt", "file_raster"),
])
def test_detect_format_type(fmt, url, expected):
    assert DataGouvClient()._detect_format_type(fmt, url) == expected
