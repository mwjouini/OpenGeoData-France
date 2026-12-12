"""Fonctions de sécurité et de construction d'URI du service d'import."""
import os
import urllib.parse
import zipfile

import pytest

from OpenGeoDataFR.services import import_manager as im_module
from OpenGeoDataFR.services.import_manager import ImportManager, UnsafeArchiveError


@pytest.mark.parametrize("value,expected", [
    ("../../etc/passwd", "etc_passwd"),
    ("Cadastre Grenoble (38185)", "Cadastre_Grenoble_38185"),
    ("", "data"),
    ("///", "data"),
])
def test_safe_filename(value, expected):
    assert im_module._safe_filename(value) == expected


def test_short_hash_is_stable():
    assert im_module._short_hash("abc") == im_module._short_hash("abc")
    assert len(im_module._short_hash("abc")) == 12


def test_admin_express_url_strips_injection():
    url = im_module._admin_express_outline_url("departement", "38' OR 1=1 --")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert query["CQL_FILTER"] == ["code_insee='38OR11'"]
    assert query["TYPENAMES"] == ["ADMINEXPRESS-COG-CARTO.LATEST:departement"]


def test_provider_uri_keeps_url_readable_by_qgis():
    uri = im_module._provider_uri([("type", "xyz"), ("url", "https://tile.example/{z}/{x}/{y}.png?a=1&b=2"), ("zmax", 19)])
    assert uri.startswith("type=xyz&")
    assert "zmax=19" in uri
    from qgis.core import QgsRasterLayer
    layer = QgsRasterLayer(uri, "xyz", "wms")
    assert layer.dataProvider() is not None


def _make_zip(path, members):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return path


@pytest.fixture
def manager(tmp_path):
    return ImportManager(cache_dir=str(tmp_path / "cache"))


def test_safe_extract_rejects_zip_slip(manager, tmp_path):
    archive = _make_zip(tmp_path / "evil.zip", {"../evil.txt": "x"})
    with pytest.raises(UnsafeArchiveError):
        manager._safe_extract(str(archive), str(tmp_path / "out"))
    assert not (tmp_path / "evil.txt").exists()


def test_safe_extract_limits_nesting(manager, tmp_path):
    level = _make_zip(tmp_path / "l0.zip", {"data.txt": "x"})
    for depth in range(1, 5):
        level = _make_zip(tmp_path / f"l{depth}.zip", {f"l{depth - 1}.zip": level.read_bytes()})
    with pytest.raises(UnsafeArchiveError):
        manager._safe_extract(str(level), str(tmp_path / "out"))


def test_safe_extract_member_budget(manager, tmp_path, monkeypatch):
    monkeypatch.setattr(ImportManager, "MAX_ARCHIVE_MEMBERS", 3)
    archive = _make_zip(tmp_path / "many.zip", {f"f{i}.txt": "x" for i in range(5)})
    with pytest.raises(UnsafeArchiveError):
        manager._safe_extract(str(archive), str(tmp_path / "out"))


def test_safe_extract_normal_archive(manager, tmp_path):
    inner = _make_zip(tmp_path / "inner.zip", {"b.txt": "b"})
    archive = _make_zip(tmp_path / "ok.zip", {"a.txt": "a", "inner.zip": inner.read_bytes()})
    out = tmp_path / "out"
    manager._safe_extract(str(archive), str(out))
    assert (out / "a.txt").read_text() == "a"
    assert (out / "inner" / "b.txt").read_text() == "b"


def test_quote_helpers_escape_quotes():
    assert ImportManager._quote_ident('a"b') == '"a""b"'
    assert ImportManager._quote_literal("l'eau") == "'l''eau'"


def test_netex_rejects_doctype(tmp_path):
    xml = tmp_path / "netex.xml"
    xml.write_text('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e "boom">]><root>&e;</root>', encoding="utf-8")
    assert ImportManager._xml_has_dtd(str(xml))
    clean = tmp_path / "clean.xml"
    clean.write_text('<?xml version="1.0"?><root/>', encoding="utf-8")
    assert not ImportManager._xml_has_dtd(str(clean))
    assert os.path.exists(clean)


def test_default_cache_in_qgis_profile():
    from qgis.core import QgsApplication
    path = ImportManager.default_cache_dir()
    assert path.startswith(QgsApplication.qgisSettingsDirPath())
    assert path.endswith(os.path.join("opengeodata_fr", "cache"))
