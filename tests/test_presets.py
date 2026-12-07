"""Intégrité de la bibliothèque de préréglages."""
import urllib.parse

from OpenGeoDataFR.services.preset_library import PresetLibrary


def _presets():
    return PresetLibrary.get_presets()


def test_presets_not_empty():
    assert len(_presets()) >= 30


def test_preset_ids_unique():
    ids = [p.id for p in _presets()]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    assert not duplicates, duplicates


def test_preset_urls_are_https():
    insecure = []
    for preset in _presets():
        for url in [preset.url] + [v for k, v in (preset.extra or {}).items() if k.endswith("url") and isinstance(v, str)]:
            if not url:
                continue
            parsed = urllib.parse.urlparse(url)
            if parsed.scheme != "https" or not parsed.netloc:
                insecure.append(f"{preset.id}: {url}")
    assert not insecure, "\n".join(insecure)


def test_every_preset_has_title_and_source():
    incomplete = [p.id for p in _presets() if not (p.title and p.source)]
    assert not incomplete, incomplete
