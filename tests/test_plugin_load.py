"""Chaque module s'importe, et le plugin se charge puis se décharge dans QGIS."""
import importlib
import os
import pkgutil

import OpenGeoDataFR

PLUGIN_DIR = os.path.dirname(OpenGeoDataFR.__file__)


def test_every_module_imports():
    failures = []
    for module in pkgutil.walk_packages([PLUGIN_DIR], "OpenGeoDataFR."):
        try:
            importlib.import_module(module.name)
        except Exception as err:  # noqa: BLE001
            failures.append(f"{module.name}: {err!r}")
    assert not failures, "\n".join(failures)


def test_class_factory_init_and_unload(no_network):
    from qgis.testing.mocked import get_iface

    plugin = OpenGeoDataFR.classFactory(get_iface())
    plugin.initGui()
    plugin.unload()


def test_dock_builds_and_cleans_up(no_network):
    from qgis.testing.mocked import get_iface
    from OpenGeoDataFR.ui.opengeodata_fr_dock import OpenGeoDataFRDock

    dock = OpenGeoDataFRDock(get_iface(), None)
    try:
        assert dock.table.rowCount() > 0, "Les préréglages doivent s'afficher au démarrage"
    finally:
        dock.cleanup()
        dock.deleteLater()
