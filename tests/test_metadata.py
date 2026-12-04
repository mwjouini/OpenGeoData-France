"""Cohérence de metadata.txt, lu par le dépôt officiel des extensions QGIS."""
import configparser
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_DIR = os.path.join(ROOT, "OpenGeoDataFR")
REQUIRED = ("name", "qgisMinimumVersion", "description", "about", "version", "author", "email",
            "repository", "tracker", "icon")


def _metadata():
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(os.path.join(PLUGIN_DIR, "metadata.txt"), encoding="utf-8")
    return parser["general"]


def test_required_keys_present():
    meta = _metadata()
    missing = [key for key in REQUIRED if not meta.get(key, "").strip()]
    assert not missing, f"Clés manquantes dans metadata.txt : {missing}"


def test_version_is_semver_and_in_changelog():
    meta = _metadata()
    version = meta["version"].strip()
    assert re.fullmatch(r"\d+\.\d+\.\d+", version), version
    assert meta.get("changelog", "").lstrip().startswith(version), "Le changelog doit commencer par la version courante"


def test_qt6_and_version_range():
    meta = _metadata()
    assert meta.get("supportsQt6", "").strip() == "True"
    assert meta["qgisMinimumVersion"].strip() == "3.22"
    assert meta.get("qgisMaximumVersion", "").strip().startswith("4.")


def test_icon_exists():
    assert os.path.isfile(os.path.join(PLUGIN_DIR, _metadata()["icon"].strip()))
