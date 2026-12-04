"""
Construit l'archive installable du plugin : dist/OpenGeoDataFR-<version>.zip.

L'archive contient le dossier OpenGeoDataFR/ à sa racine, comme l'attend
« Extensions > Installer depuis un ZIP » et le dépôt plugins.qgis.org.
"""
import configparser
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN = "OpenGeoDataFR"
EXCLUDED_DIRS = {"__pycache__", ".pytest_cache", ".ruff_cache"}
EXCLUDED_EXT = (".pyc", ".pyo", ".log", ".tmp")


def plugin_version():
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(os.path.join(ROOT, PLUGIN, "metadata.txt"), encoding="utf-8")
    return parser["general"]["version"].strip()


def build(dest_dir):
    version = plugin_version()
    os.makedirs(dest_dir, exist_ok=True)
    target = os.path.join(dest_dir, f"{PLUGIN}-{version}.zip")
    count = 0
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for folder, dirs, files in os.walk(os.path.join(ROOT, PLUGIN)):
            dirs[:] = sorted(d for d in dirs if d not in EXCLUDED_DIRS)
            for name in sorted(files):
                if name.endswith(EXCLUDED_EXT):
                    continue
                path = os.path.join(folder, name)
                archive.write(path, os.path.relpath(path, ROOT))
                count += 1
    print(f"{target} ({count} fichiers)")
    return target


if __name__ == "__main__":
    build(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "dist"))
