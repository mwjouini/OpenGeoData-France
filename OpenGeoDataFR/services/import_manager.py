# -*- coding: utf-8 -*-
"""
Gestionnaire d'importation universel et résilient pour OpenGeoData France.
Prend en charge tous les formats géographiques et tabulaires :
- Flux WMS (GéoPlateforme IGN, Géorisques, BRGM, GPU, CRIGEs)
- Flux WFS (Admin Express, IRIS, BD TOPO, ZNIEFF, Natura 2000, GPU)
- Fonds XYZ (OpenStreetMap, etc.)
- Documents d'urbanisme CNIG (PLU, PLUi, POS, CC, SUP)
- Formats vectoriels standards (GeoPackage, Shapefile, GeoJSON, KML, GML, FlatGeoBuf, TAB, DXF, GPX)
- Formats raster (GeoTIFF, ECW, JP2, ASC, DEM, MNT)
- Données de transport (GTFS : stops + shapes, NeTEx XML / Transmodel)
- Tables et fichiers délimités (CSV, TSV, Parquet, JSON tabulaire COG INSEE, SIRENE)
- Détection par Magic Bytes, désarchivage récursif et découpage spatial territorial par commune / EPCI.
"""

import os
import json
import gzip
import shutil
import zipfile
import tempfile
import urllib.request
import urllib.parse
import urllib.error
import csv
import re
import time
import hashlib
import concurrent.futures
import xml.etree.ElementTree as ET  # nosec B405 - DOCTYPE/ENTITY rejetés avant parsing
from ..models import DataItem
from .qgis_compat import geometry_type_name, sublayer_separator

try:
    from qgis.core import (
        QgsProject,
        QgsVectorLayer,
        QgsRasterLayer,
        QgsCoordinateReferenceSystem,
        QgsCoordinateTransform,
        QgsCoordinateTransformContext,
        QgsDataSourceUri,
        QgsGeometry,
        QgsFeature,
        QgsJsonUtils,
        QgsFeatureRequest,
        QgsWkbTypes,
        QgsInvertedPolygonRenderer,
        QgsSingleSymbolRenderer,
        QgsFillSymbol,
        QgsSymbol,
        QgsRendererCategory,
        QgsCategorizedSymbolRenderer,
        QgsMessageLog,
        Qgis
    )
except ImportError:
    class _MockQgis:
        class MessageLevel:
            Info = 0
            Warning = 1
            Critical = 2
    Qgis = _MockQgis
    class _MockQgsMessageLog:
        @staticmethod
        def logMessage(msg, tag="", level=0):
            pass
    QgsMessageLog = _MockQgsMessageLog
    QgsProject = None
    QgsVectorLayer = None
    QgsRasterLayer = None
    QgsCoordinateReferenceSystem = None
    QgsCoordinateTransform = None
    QgsCoordinateTransformContext = None
    QgsDataSourceUri = None
    QgsGeometry = None
    QgsFeature = None
    QgsJsonUtils = None
    QgsFeatureRequest = None
    QgsWkbTypes = None
    QgsInvertedPolygonRenderer = None
    QgsSingleSymbolRenderer = None
    QgsFillSymbol = None
    QgsSymbol = None
    QgsRendererCategory = None
    QgsCategorizedSymbolRenderer = None

from ..utils.ssl_helper import get_secure_ssl_context, fetch_url_bytes


LOG_TAG = "OpenGeoData France"


def _log(msg, level=None):
    """Journalisation centralisée dans le panneau des messages QGIS (onglet OpenGeoData France)."""
    if level is None:
        level = Qgis.MessageLevel.Info
    try:
        QgsMessageLog.logMessage(str(msg), LOG_TAG, level)
    except Exception:  # nosec B110 - la journalisation ne doit jamais interrompre un import
        pass


def _safe_filename(value, default="data", max_len=80):
    """Nom de fichier sûr (ASCII alphanumérique, '_' et '-'), sans séparateur de chemin."""
    raw = str(value or "")
    cleaned = re.sub(r'[^A-Za-z0-9_-]+', '_', raw).strip('_-')
    cleaned = re.sub(r'_+', '_', cleaned)[:max_len].strip('_-')
    return cleaned or default


def _short_hash(value):
    """Empreinte courte et stable entre sessions (contrairement à hash())."""
    data = str(value).encode('utf-8')
    try:
        digest = hashlib.sha1(data, usedforsecurity=False)
    except TypeError:  # Python < 3.9
        digest = hashlib.sha1(data)  # nosec B324 - usage non cryptographique
    return digest.hexdigest()[:12]


def _admin_express_outline_url(level, code):
    """Contour officiel (Admin Express COG Carto, IGN) d'un département ou d'une région, en GeoJSON WGS84."""
    params = {
        "SERVICE": "WFS", "VERSION": "2.0.0", "REQUEST": "GetFeature",
        "TYPENAMES": f"ADMINEXPRESS-COG-CARTO.LATEST:{level}",
        "outputFormat": "application/json", "SRSNAME": "EPSG:4326",
        "CQL_FILTER": f"code_insee='{re.sub(r'[^0-9A-Za-z]', '', str(code))}'",
    }
    return "https://data.geopf.fr/wfs/ows?" + urllib.parse.urlencode(params)


def _provider_uri(params):
    """URI de fournisseur WMS/XYZ encodée comme le fait QGIS (QgsDataSourceUri.encodedUri)."""
    uri = QgsDataSourceUri()
    for key, value in params:
        uri.setParam(key, str(value))
    return bytes(uri.encodedUri()).decode('utf-8')


def _quote_all(value):
    """Encode intégralement une valeur pour une URI de fournisseur QGIS (WMS/XYZ, délimité)."""
    return urllib.parse.quote(str(value), safe='')


_NO_TERRITORY = ("", "france", "toutes les échelles", "all")

GTFS_TXT_FILES = {
    'agency.txt', 'stops.txt', 'routes.txt', 'trips.txt', 'stop_times.txt', 'calendar.txt',
    'calendar_dates.txt', 'fare_attributes.txt', 'fare_rules.txt', 'fare_media.txt',
    'fare_products.txt', 'fare_leg_rules.txt', 'fare_transfer_rules.txt', 'areas.txt',
    'stop_areas.txt', 'networks.txt', 'route_networks.txt', 'shapes.txt', 'frequencies.txt',
    'transfers.txt', 'pathways.txt', 'levels.txt', 'location_groups.txt',
    'location_group_stops.txt', 'booking_rules.txt', 'translations.txt', 'feed_info.txt',
    'attributions.txt', 'timeframes.txt', 'rider_categories.txt',
}

_DOC_FILE_RE = re.compile(
    r'(^|[_\-. ])(readme|lisez[_\-]?moi|licen[cs]e|licence|copying|notice|changelog|'
    r'metadata|metadonnees|métadonnées)([_\-. ]|$)',
    re.IGNORECASE
)

_LAT_NAMES = ('lat', 'latitude', 'y', 'stop_lat', 'lat_wgs84', 'y_wgs84', 'ylat', 'y_lat', 'coord_y', 'y_l93', 'y_lambert93')
_LON_NAMES = ('lon', 'lng', 'long', 'longitude', 'x', 'stop_lon', 'lon_wgs84', 'x_wgs84', 'xlong', 'x_long', 'coord_x', 'x_l93', 'x_lambert93')
_WKT_NAMES = ('wkt', 'geom', 'geometry', 'the_geom', 'geometrie', 'geo_point_2d', 'coordonnees')


class UnsafeArchiveError(RuntimeError):
    """Archive refusée (traversée de répertoire, bombe ZIP, imbrication trop profonde)."""


class ImportManager:
    """Gestionnaire universel d'importation de couches géographiques et tabulaires dans QGIS."""

    DEFAULT_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36 OpenGeoDataFR/1.1.0"

    # Limites de sécurité (modifiables par sous-classe ou par instance)
    MAX_DOWNLOAD_BYTES = 2 * 1024 ** 3          # 2 Go par téléchargement
    MAX_UNCOMPRESSED_BYTES = 4 * 1024 ** 3      # 4 Go décompressés au total par archive
    MAX_ARCHIVE_MEMBERS = 50000
    MAX_ARCHIVE_DEPTH = 2                       # ZIP dans ZIP dans ZIP au maximum
    MAX_WFS_FEATURES = 50000
    WFS_PAGE_SIZE = 5000
    MAX_CAPABILITIES_BYTES = 64 * 1024 ** 2

    # Substitutions d'URL connues : préfixe exact de l'URL d'origine -> URL de remplacement
    KNOWN_URL_FALLBACKS = (
        ("https://static.data.gouv.fr/resources/amenagements-cyclables-france-metropolitaine/",
         "https://static.data.gouv.fr/resources/amenagements-cyclables-france-metropolitaine/20260807-093353/france-20260807.geojson"),
        ("https://ressources.data.sncf.com/api/explore/v2.1/catalog/datasets/formes-des-lignes-du-rfn/",
         "https://ressources.data.sncf.com/api/explore/v2.1/catalog/datasets/formes-des-lignes-du-rfn/exports/geojson"),
        ("https://static.data.gouv.fr/resources/base-nationale-des-lieux-de-covoiturage/",
         "https://static.data.gouv.fr/resources/base-nationale-des-lieux-de-covoiturage/20260818-211131/bnlc.csv"),
        ("https://static.data.gouv.fr/resources/points-de-recharge-pour-vehicules-electriques-pour-1000-hab/",
         "https://static.data.gouv.fr/resources/points-de-recharge-pour-vehicules-electriques-pour-1000-hab/20260414-110820/irve-coord.geojson"),
        ("https://www.infoclimat.fr/opendata/",
         "https://www.infoclimat.fr/opendata/stations_xhr.php?format=geojson"),
    )

    def __init__(self, cache_dir=None):
        self.cache_dir = cache_dir or self.default_cache_dir()

        os.makedirs(self.cache_dir, exist_ok=True)
        self.ssl_ctx = get_secure_ssl_context()
        self._geom_cache = {}
        self._wms_caps_cache = {}
        self.created_layers = []

    def _is_main_thread(self):
        """Vérifie si le code s'exécute actuellement sur le thread graphique principal de QGIS / Qt."""
        try:
            from qgis.PyQt.QtWidgets import QApplication
            from qgis.PyQt.QtCore import QThread
            app = QApplication.instance()
            if app and QThread.currentThread() == app.thread():
                return True
        except (ImportError, AttributeError):
            return True
        return False

    @staticmethod
    def default_cache_dir():
        """Cache dans le profil QGIS de l'utilisateur (<profil>/opengeodata_fr/cache), sinon dossier temporaire."""
        try:
            from qgis.core import QgsApplication
            profile_dir = QgsApplication.qgisSettingsDirPath()
        except ImportError:
            profile_dir = ""
        if profile_dir:
            return os.path.join(profile_dir, "opengeodata_fr", "cache")
        return os.path.join(tempfile.gettempdir(), "opengeodata_cache")

    def _add_layer_safely(self, layer, add_to_legend=True):
        """
        Enregistre la couche dans created_layers.
        Si l'appel s'exécute sur le thread principal GUI, l'ajoute immédiatement à QgsProject.
        Si l'appel s'exécute dans un QThread de travail, l'ajout à QgsProject est différé
        au thread principal via signal pour éviter tout crash C++ QSortFilterProxyModel.
        """
        if not layer or not layer.isValid():
            return
        if self._is_main_thread():
            try:
                if QgsProject and QgsProject.instance() and layer.id() not in QgsProject.instance().mapLayers():
                    QgsProject.instance().addMapLayer(layer, add_to_legend)
            except Exception as e:
                _log(f"Erreur ajout direct couche QgsProject: {e}", Qgis.MessageLevel.Warning)
        if layer not in self.created_layers:
            self.created_layers.append(layer)

    def _fetch_url(self, req_or_url, timeout=30, max_retries=3):
        """Télécharge avec headers navigateur standards et mécanisme de réessai en cas d'interruption."""
        if isinstance(req_or_url, str):
            req = urllib.request.Request(req_or_url, headers={
                'User-Agent': self.DEFAULT_USER_AGENT,
                'Accept': '*/*',
                'Accept-Language': 'fr-FR,fr;q=0.9,en;q=0.8',
                'Connection': 'keep-alive'
            })
        else:
            req = req_or_url
            if not req.has_header('User-agent'):
                req.add_header('User-Agent', self.DEFAULT_USER_AGENT)
            if not req.has_header('Accept'):
                req.add_header('Accept', '*/*')

        url_str = req.full_url if hasattr(req, 'full_url') else str(req)
        parsed = urllib.parse.urlparse(url_str)
        if parsed.scheme not in ('http', 'https'):
            raise ValueError(f"Protocole d'URL non autorisé : {parsed.scheme}")

        last_err = None
        for attempt in range(max_retries):
            try:
                return urllib.request.urlopen(req, timeout=timeout, context=self.ssl_ctx)  # nosec B310
            except urllib.error.HTTPError as http_err:
                last_err = http_err
                # Erreurs client définitives : inutile de réessayer (sauf 408/429)
                if 400 <= http_err.code < 500 and http_err.code not in (408, 429):
                    break
                time.sleep(0.5 * (attempt + 1))
            except Exception as ex:
                last_err = ex
                time.sleep(0.5 * (attempt + 1))

        raise last_err

    def _get_territory_geometry(self, territory_filter):
        """
        Récupère la géométrie polygonale officielle du territoire (Commune(s) / Département / EPCI / Région)
        avec mise en cache disque persistante et requêtes parallèles haute vitesse.
        Gère les listes de codes multiples (ex: 60010,60012,60054...), les EPCI (epci:200067098),
        les départements (dep:60) et les régions (reg:32).
        """
        if not territory_filter or str(territory_filter).lower() in ("france", "toutes les échelles", "all"):
            return None, None

        tf = str(territory_filter).strip()
        cache_key = f"geom_{tf}"
        if cache_key in self._geom_cache:
            return self._geom_cache[cache_key]

        geom_crs = "EPSG:4326"
        geom_cache_dir = os.path.join(self.cache_dir, "geoms")
        os.makedirs(geom_cache_dir, exist_ok=True)

        def _fetch_or_load_json(url, cache_filename):
            cache_file = os.path.join(geom_cache_dir, cache_filename)
            if os.path.exists(cache_file) and os.path.getsize(cache_file) > 10:
                try:
                    with open(cache_file, 'r', encoding='utf-8') as f:
                        return json.load(f)
                except (OSError, json.JSONDecodeError) as read_err:
                    _log(f"Cache contour non lisible : {read_err}")
            try:
                with self._fetch_url(url, timeout=12) as resp:
                    if resp.status == 200:
                        data = json.loads(resp.read().decode('utf-8'))
                        try:
                            with open(cache_file, 'w', encoding='utf-8') as f:
                                json.dump(data, f)
                        except OSError as write_err:
                            _log(f"Écriture cache contour ignorée : {write_err}")
                        return data
            except Exception as e:
                _log(f"Erreur téléchargement contour ({url}): {e}", Qgis.MessageLevel.Warning)
            return None

        def _geom_from_dict(geom_dict):
            if not geom_dict:
                return None
            if QgsJsonUtils is not None and hasattr(QgsJsonUtils, 'geometryFromGeoJson'):
                try:
                    return QgsJsonUtils.geometryFromGeoJson(json.dumps(geom_dict))
                except Exception:
                    return None
            return geom_dict

        collected_geoms = []

        # Cas 1 : EPCI (ex: epci:200067098 ou 9 chiffres)
        if tf.startswith("epci:") or (tf.isdigit() and len(tf) == 9):
            epci_code = tf.replace("epci:", "").strip()
            url = f"https://geo.api.gouv.fr/communes?codeEpci={epci_code}&geometry=contour&format=geojson"
            data = _fetch_or_load_json(url, f"epci_{epci_code}.geojson")
            if data and isinstance(data, dict) and 'features' in data:
                for feat in data['features']:
                    geom_dict = feat.get('geometry')
                    if geom_dict:
                        g = _geom_from_dict(geom_dict)
                        if g is not None:
                            collected_geoms.append(g)

        # Cas 2 : Département (ex: dep:60 ou 2/3 chiffres)
        elif tf.startswith("dep:") or (len(tf) in (2, 3) and (tf.isdigit() or tf.upper() in ('2A', '2B'))):
            dep_code = tf.replace("dep:", "").strip().upper()
            # geo.api.gouv.fr ne fournit pas le contour des départements : Admin Express (IGN) via WFS
            url = _admin_express_outline_url("departement", dep_code)
            data = _fetch_or_load_json(url, f"dep_ae_{dep_code}.geojson")
            if data:
                geom_dict = data.get('geometry') if isinstance(data, dict) and 'geometry' in data else (data['features'][0].get('geometry') if isinstance(data, dict) and data.get('features') else None)
                if geom_dict:
                    g = _geom_from_dict(geom_dict)
                    if g is not None:
                        collected_geoms.append(g)

        # Cas 3 : Région (ex: reg:32)
        elif tf.startswith("reg:"):
            reg_code = tf.replace("reg:", "").strip()
            url = _admin_express_outline_url("region", reg_code)
            data = _fetch_or_load_json(url, f"reg_ae_{reg_code}.geojson")
            if data:
                geom_dict = data.get('geometry') if isinstance(data, dict) and 'geometry' in data else (data['features'][0].get('geometry') if isinstance(data, dict) and data.get('features') else None)
                if geom_dict:
                    g = _geom_from_dict(geom_dict)
                    if g is not None:
                        collected_geoms.append(g)

        # Cas 4 : Communes uniques ou multiples (ex: 60010,60012,60054...)
        else:
            codes = [c.strip() for c in tf.split(',') if c.strip()]
            
            def _fetch_commune_worker(c):
                c_clean = c.replace("epci:", "").replace("dep:", "").replace("reg:", "").replace("com:", "").strip()
                if c_clean.isdigit() and len(c_clean) == 5:
                    u = f"https://geo.api.gouv.fr/communes/{c_clean}?fields=nom,code&geometry=contour&format=geojson"
                    cf = f"com_{c_clean}.geojson"
                else:
                    u = f"https://geo.api.gouv.fr/communes?nom={urllib.parse.quote(c_clean)}&fields=nom,code&geometry=contour&format=geojson&limit=1"
                    cf = f"com_nom_{urllib.parse.quote(c_clean)}.geojson"
                return _fetch_or_load_json(u, cf)

            # Exécution parallèle multithreadée
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(12, len(codes) or 1)) as executor:
                futures = [executor.submit(_fetch_commune_worker, c) for c in codes]
                for f in concurrent.futures.as_completed(futures):
                    data = f.result()
                    if data:
                        geom_dict = None
                        if isinstance(data, dict):
                            if 'geometry' in data and data['geometry']:
                                geom_dict = data['geometry']
                            elif 'features' in data and data['features']:
                                geom_dict = data['features'][0].get('geometry')
                        elif isinstance(data, list) and data:
                            geom_dict = data[0].get('geometry') if isinstance(data[0], dict) else None

                        if geom_dict:
                            g = _geom_from_dict(geom_dict)
                            if g is not None:
                                collected_geoms.append(g)

        if not collected_geoms:
            # Pas de mise en cache d'un échec : une nouvelle tentative pourra réussir (réseau)
            _log(f"Contour introuvable pour le territoire '{tf}'.", Qgis.MessageLevel.Warning)
            return None, geom_crs

        if QgsGeometry is None:
            self._geom_cache[cache_key] = (collected_geoms[0], geom_crs)
            return collected_geoms[0], geom_crs

        if len(collected_geoms) == 1:
            fused_geom = collected_geoms[0]
        else:
            try:
                fused_geom = QgsGeometry.unaryUnion(collected_geoms)
            except Exception:
                fused_geom = collected_geoms[0]
                for other in collected_geoms[1:]:
                    fused_geom = fused_geom.combine(other)

        # Réparation automatique si la géométrie résultante présente des auto-intersections
        if hasattr(fused_geom, 'makeValid') and not fused_geom.isGeosValid():
            try:
                fused_geom = fused_geom.makeValid()
            except Exception as valid_err:
                _log(f"makeValid non requis : {valid_err}")

        if fused_geom is None or fused_geom.isEmpty():
            _log(f"Contour vide pour le territoire '{tf}' (non mis en cache).", Qgis.MessageLevel.Warning)
            return None, geom_crs

        self._geom_cache[cache_key] = (fused_geom, geom_crs)
        return fused_geom, geom_crs

    @staticmethod
    def _has_territory(territory_filter):
        return bool(territory_filter) and str(territory_filter).strip().lower() not in _NO_TERRITORY

    def import_item(self, item, as_wms=False, target_crs=None, territory_filter=None, progress_callback=None):
        """
        Importe un DataItem ou UrbanDocItem dans le projet QGIS actif avec gestion du CRS, filtre territorial et symbologie.
        Retourne (success, msg, created_layers) ; created_layers contient TOUTES les couches créées
        par cet appel (y compris les sous-couches d'un document d'urbanisme).
        """
        if not item:
            return False, "Élément d'import non valide.", []

        self.created_layers = []
        try:
            success, msg = self._import_item_impl(item, as_wms=as_wms, target_crs=target_crs, territory_filter=territory_filter, progress_callback=progress_callback)
        except Exception as e:
            _log(f"Erreur d'importation: {e}", Qgis.MessageLevel.Critical)
            success, msg = False, f"Erreur lors de l'importation : {str(e)}"
        return success, msg, list(self.created_layers)

    def _import_item_impl(self, item, as_wms=False, target_crs=None, territory_filter=None, progress_callback=None):
        """Implémentation interne : accumule dans self.created_layers sans le réinitialiser. Retourne (success, msg)."""
        if hasattr(item, 'doc_type') and item.data_type == "urban_doc":
            return self._import_urban_doc(item, as_wms=as_wms, target_crs=target_crs, territory_filter=territory_filter, progress_callback=progress_callback)

        if item.data_type == 'wms' or item.service_type == 'WMS' or as_wms:
            return self._import_wms_layer(item, target_crs=target_crs, territory_filter=territory_filter)

        if item.data_type == 'wfs' or item.service_type == 'WFS':
            return self._import_wfs_layer(item, target_crs=target_crs, territory_filter=territory_filter, progress_callback=progress_callback)

        if item.url:
            return self._import_file_resource(item, target_crs=target_crs, territory_filter=territory_filter, progress_callback=progress_callback)

        return False, "Aucune URL ni service valide trouvé pour cet élément."

    def _detect_file_type_from_bytes(self, filepath):
        """
        Détecte le type réel du fichier en inspectant ses premiers octets (Magic Bytes).
        Retourne : 'zip', 'gzip', 'sqlite', 'tiff', 'json', 'xml', 'csv', ou 'unknown'.
        """
        if not os.path.exists(filepath) or os.path.getsize(filepath) == 0:
            return 'unknown'

        try:
            with open(filepath, 'rb') as f:
                header = f.read(512)

            if header.startswith(b'PK\x03\x04') or header.startswith(b'PK\x05\x06'):
                return 'zip'
            if header.startswith(b'\x1f\x8b'):
                return 'gzip'
            if header.startswith(b'SQLite format 3'):
                return 'sqlite'
            if header.startswith(b'II*\x00') or header.startswith(b'MM\x00*'):
                return 'tiff'
            
            clean_head = header.strip()
            if clean_head.startswith(b'{') or clean_head.startswith(b'['):
                return 'json'
            if clean_head.startswith(b'<?xml') or (clean_head.startswith(b'<') and b'>' in clean_head):
                return 'xml'
            
            # Détection texte / CSV
            try:
                text_sample = header.decode('utf-8-sig', errors='ignore')
                if any(delim in text_sample for delim in (',', ';', '\t', '|')) and '\n' in text_sample:
                    return 'csv'
            except UnicodeDecodeError as dec_err:
                _log(f"Fichier non décodable en texte : {dec_err}")

        except Exception as e:
            _log(f"Erreur inspection magic bytes {filepath}: {e}", Qgis.MessageLevel.Warning)

        return 'unknown'

    @staticmethod
    def _safe_rename(src, dst):
        """
        Renomme ou copie de manière sécurisée un fichier sous Windows sans blocage WinError 32.
        """
        if not src or not os.path.exists(src) or src == dst:
            return dst if dst and os.path.exists(dst) else src
        try:
            if os.path.exists(dst):
                try:
                    os.remove(dst)
                except OSError as rem_dst_err:
                    _log(f"Destination occupée : {rem_dst_err}")
            os.replace(src, dst)
            return dst
        except Exception:
            try:
                shutil.copy2(src, dst)
                try:
                    os.remove(src)
                except OSError as rem_src_err:
                    _log(f"Source occupée : {rem_src_err}")
                return dst
            except Exception as copy_err:
                _log(f"Échec copie : {copy_err}")
                return src

    def download_file(self, url, filename_hint="downloaded_file", format_hint=None, progress_callback=None):
        """
        Télécharge une ressource de manière sécurisée et robuste avec streaming, inspection binaire et gestion d'archives.
        """
        try:
            url_clean = url.split('?')[0] if url else "file.dat"
            ext = os.path.splitext(url_clean)[1].lower()
            url_lower = (url or '').lower()
            fmt = (format_hint or '').lower().strip()

            if 'api-adresse.data.gouv.fr' in url_lower or 'ban' in url_lower or 'geocod' in url_lower:
                ext = '.geojson'
            elif 'geo.api.gouv.fr' in url_lower or 'outputformat=json' in url_lower or 'outputformat=application/json' in url_lower or 'format=geojson' in url_lower:
                ext = '.geojson'
            elif 'format=json' in url_lower:
                ext = '.json'
            elif not ext or len(ext) > 6 or ext in ('.php', '.asp', '.aspx', '.jsp', '.cgi', '.dat', '.bin', '.tmp', '.action', '/'):
                if 'geojson' in fmt or 'geojson' in url_lower:
                    ext = '.geojson'
                elif 'json' in fmt or 'json' in url_lower:
                    ext = '.json'
                elif 'csv' in fmt or 'csv' in url_lower:
                    ext = '.csv'
                elif 'xlsx' in fmt or 'excel' in fmt or 'xlsx' in url_lower:
                    ext = '.xlsx'
                elif 'xls' in fmt or 'xls' in url_lower:
                    ext = '.xls'
                elif 'ods' in fmt or 'ods' in url_lower:
                    ext = '.ods'
                elif 'parquet' in fmt:
                    ext = '.parquet'
                elif 'shp' in fmt or 'shape' in fmt or 'zip' in fmt:
                    ext = '.zip'
                elif 'gpkg' in fmt or 'geopackage' in fmt:
                    ext = '.gpkg'
                elif 'kml' in fmt:
                    ext = '.kml'
                elif 'gml' in fmt:
                    ext = '.gml'
                elif 'tif' in fmt or 'tiff' in fmt:
                    ext = '.tif'
                elif 'table' in fmt:
                    ext = '.csv'
                else:
                    ext = '.geojson' if ('search' in url_lower or 'api' in url_lower) else '.dat'

            safe_name = _safe_filename(filename_hint, default=f"data_{int(time.time())}")

            # Répertoire unique par téléchargement : évite WinError 32 lorsqu'une couche
            # d'un import précédent garde encore le fichier ouvert.
            dl_dir = tempfile.mkdtemp(prefix=f"{safe_name[:40]}_", dir=self.cache_dir)
            dest_file = os.path.join(dl_dir, f"{safe_name}{ext}")

            if progress_callback:
                progress_callback("Connexion au serveur distant...")

            try:
                response = self._fetch_url(url, timeout=35)
            except Exception as net_err:
                fallback_url = self._resolve_fallback_url(url, net_err)
                if not fallback_url:
                    raise
                if progress_callback:
                    progress_callback("Lien mis à jour détecté, nouvelle tentative...")
                response = self._fetch_url(fallback_url, timeout=35)
                dest_file = os.path.join(dl_dir, f"{safe_name}_fallback{ext}")

            self._stream_response_to_file(response, dest_file, progress_callback=progress_callback)

            # Vérification de sécurité : si le serveur a renvoyé une page HTML (404/erreur camouflée)
            if dest_file.endswith(('.json', '.geojson', '.csv', '.zip', '.gpkg', '.tif', '.dat', '.xlsx', '.xls', '.ods')):
                try:
                    with open(dest_file, 'rb') as check_f:
                        start_bytes = check_f.read(256).strip()
                    if start_bytes.lower().startswith((b'<!doctype html', b'<html')):
                        os.remove(dest_file)
                        raise RuntimeError(f"Le serveur distant a renvoyé une page HTML au lieu du fichier géographique attendu ({url}).")
                except RuntimeError:
                    raise
                except OSError as html_check_err:
                    _log(f"Vérification HTML ignorée : {html_check_err}")

        except Exception as e:
            _log(f"Erreur téléchargement {url}: {e}", Qgis.MessageLevel.Critical)
            raise

        # Détection automatique du type réel par Magic Bytes
        magic_type = self._detect_file_type_from_bytes(dest_file)

        # 1. Traitement GZIP (.gz ou magic bytes)
        if dest_file.endswith('.gz') or magic_type == 'gzip':
            if progress_callback:
                progress_callback("Décompression du fichier GZ en cours...")
            uncompressed_path = dest_file[:-3] if dest_file.endswith('.gz') else f"{dest_file}.unpacked"
            try:
                written = 0
                with gzip.open(dest_file, 'rb') as f_in, open(uncompressed_path, 'wb') as f_out:
                    while True:
                        chunk = f_in.read(1024 * 1024)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > self.MAX_UNCOMPRESSED_BYTES:
                            raise UnsafeArchiveError("Fichier GZ décompressé trop volumineux (bombe de décompression ?).")
                        f_out.write(chunk)
                return uncompressed_path
            except UnsafeArchiveError:
                raise
            except Exception as gz_err:
                _log(f"Erreur décompression GZ: {gz_err}", Qgis.MessageLevel.Warning)
                return dest_file

        # Traitement spécial Spreadsheets (XLSX, XLS, ODS, Parquet)
        is_spreadsheet = dest_file.lower().endswith(('.xlsx', '.xls', '.ods', '.parquet')) or any(k in fmt for k in ('xlsx', 'xls', 'ods', 'excel', 'spreadsheet', 'parquet'))
        if is_spreadsheet:
            if not dest_file.lower().endswith(('.xlsx', '.xls', '.ods', '.parquet')):
                sheet_ext = '.xlsx' if ('xlsx' in fmt or 'excel' in fmt) else ('.xls' if 'xls' in fmt else ('.parquet' if 'parquet' in fmt else '.ods'))
                return self._safe_rename(dest_file, f"{dest_file}{sheet_ext}")
            return dest_file

        # 2. Traitement ZIP (.zip ou magic bytes)
        is_zip = dest_file.endswith('.zip') or magic_type == 'zip' or zipfile.is_zipfile(dest_file)
        if is_zip:
            if progress_callback:
                progress_callback("Décompression de l'archive ZIP en cours...")
            extract_dir = os.path.join(dl_dir, "extract")
            self._extract_archive_recursively(dest_file, extract_dir, progress_callback=progress_callback)
            return extract_dir

        # 3. Traitement JSON / GeoJSON par magic bytes
        if magic_type == 'json' and not dest_file.endswith(('.json', '.geojson')):
            return self._safe_rename(dest_file, f"{dest_file}.json")

        # 4. Traitement SQLite / GPKG par magic bytes
        if magic_type == 'sqlite' and not dest_file.endswith(('.gpkg', '.sqlite', '.db')):
            return self._safe_rename(dest_file, f"{dest_file}.gpkg")

        # 5. Traitement XML par magic bytes
        if magic_type == 'xml' and not dest_file.endswith(('.xml', '.gml')):
            return self._safe_rename(dest_file, f"{dest_file}.xml")

        return dest_file

    def _stream_response_to_file(self, response, dest_file, progress_callback=None):
        """Écrit une réponse HTTP sur disque par blocs, ferme la réponse et applique MAX_DOWNLOAD_BYTES."""
        max_bytes = self.MAX_DOWNLOAD_BYTES
        with response:
            total_size = response.headers.get('content-length') if getattr(response, 'headers', None) else None
            total_size = int(total_size) if total_size and str(total_size).isdigit() else 0
            if max_bytes and total_size > max_bytes:
                raise RuntimeError(f"Fichier trop volumineux ({total_size // (1024 ** 2)} Mo > {max_bytes // (1024 ** 2)} Mo).")
            downloaded = 0
            last_pct = -1
            try:
                with open(dest_file, 'wb') as f:
                    while True:
                        chunk = response.read(65536)
                        if not chunk:
                            break
                        downloaded += len(chunk)
                        if max_bytes and downloaded > max_bytes:
                            raise RuntimeError(f"Téléchargement interrompu : limite de {max_bytes // (1024 ** 2)} Mo dépassée.")
                        f.write(chunk)
                        if total_size > 0 and progress_callback:
                            pct = int((downloaded / total_size) * 100)
                            if pct != last_pct:
                                last_pct = pct
                                progress_callback(f"Téléchargement en cours : {pct}% ({downloaded // 1024} KB)")
            except Exception:
                try:
                    os.remove(dest_file)
                except OSError:  # nosec B110 - fichier partiel déjà verrouillé ou absent
                    pass
                raise
        return downloaded

    def cleanup_cache(self, max_age_days=7):
        """
        Supprime les répertoires/fichiers de téléchargement plus anciens que max_age_days.
        Les fichiers verrouillés (couches encore ouvertes) sont ignorés silencieusement.
        Le cache des contours territoriaux ('geoms') est conservé. Retourne le nombre d'entrées supprimées.
        """
        removed = 0
        if not self.cache_dir or not os.path.isdir(self.cache_dir):
            return removed
        cutoff = time.time() - max(0, float(max_age_days)) * 86400
        for entry in os.listdir(self.cache_dir):
            if entry == "geoms":
                continue
            path = os.path.join(self.cache_dir, entry)
            try:
                if os.path.getmtime(path) > cutoff:
                    continue
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path, ignore_errors=True)
                    if not os.path.exists(path):
                        removed += 1
                else:
                    os.remove(path)
                    removed += 1
            except OSError:  # nosec B112 - fichier verrouillé par QGIS : on l'ignore
                continue
        if removed:
            _log(f"Nettoyage du cache : {removed} entrée(s) supprimée(s).")
        return removed

    def _safe_extract(self, zip_path, dest, depth=0, budget=None):
        """
        Extrait une archive ZIP en refusant la traversée de répertoire (zip-slip), les bombes ZIP
        (taille décompressée cumulée et nombre de membres plafonnés) et l'imbrication > MAX_ARCHIVE_DEPTH.
        Les ZIP imbriqués sont extraits récursivement dans un dossier portant leur nom.
        Lève UnsafeArchiveError en cas de contenu dangereux.
        """
        if depth > self.MAX_ARCHIVE_DEPTH:
            raise UnsafeArchiveError(f"Imbrication d'archives trop profonde (> {self.MAX_ARCHIVE_DEPTH}) : {os.path.basename(zip_path)}")
        if budget is None:
            budget = {'bytes': 0, 'members': 0}

        os.makedirs(dest, exist_ok=True)
        dest_abs = os.path.normcase(os.path.abspath(dest))
        nested = []

        with zipfile.ZipFile(zip_path, 'r') as zf:
            members = zf.infolist()
            for member in members:
                member_path = os.path.normcase(os.path.abspath(os.path.join(dest, member.filename)))
                if member_path != dest_abs and not member_path.startswith(dest_abs + os.sep):
                    raise UnsafeArchiveError(f"Tentative de traversée de répertoire détectée : {member.filename}")
                budget['members'] += 1
                budget['bytes'] += max(0, int(member.file_size))
                if budget['members'] > self.MAX_ARCHIVE_MEMBERS:
                    raise UnsafeArchiveError("Archive refusée : nombre de fichiers excessif.")
                if budget['bytes'] > self.MAX_UNCOMPRESSED_BYTES:
                    raise UnsafeArchiveError("Archive refusée : taille décompressée excessive (bombe ZIP ?).")
            for member in members:
                extracted = zf.extract(member, dest)
                if not member.is_dir() and member.filename.lower().endswith('.zip') and not os.path.basename(member.filename).startswith('._'):
                    nested.append(extracted)

        for nzip in nested:
            sub_dir = os.path.splitext(nzip)[0]
            try:
                self._safe_extract(nzip, sub_dir, depth=depth + 1, budget=budget)
            except UnsafeArchiveError:
                raise
            except (zipfile.BadZipFile, OSError) as sub_err:
                _log(f"ZIP imbriqué ignoré {os.path.basename(nzip)}: {sub_err}", Qgis.MessageLevel.Warning)

    def _extract_archive_recursively(self, zip_path, extract_root, progress_callback=None):
        """
        Extrait une archive ZIP de manière sécurisée et récursive (gère les ZIPs imbriqués comme *.shp.zip).
        Les erreurs de sécurité (zip-slip, bombe ZIP) sont propagées à l'appelant.
        """
        try:
            self._safe_extract(zip_path, extract_root, depth=0)
        except UnsafeArchiveError as unsafe_err:
            _log(f"Archive refusée {os.path.basename(zip_path)}: {unsafe_err}", Qgis.MessageLevel.Critical)
            raise
        except zipfile.BadZipFile as zip_err:
            _log(f"Archive ZIP corrompue {zip_path}: {zip_err}", Qgis.MessageLevel.Warning)
            raise RuntimeError(f"Archive ZIP illisible ou corrompue : {zip_err}") from zip_err

    def _new_output_dir(self):
        """Dossier de sortie pour les fichiers générés (GTFS/NeTEx convertis) : unique par import."""
        return tempfile.mkdtemp(prefix="gen_", dir=self.cache_dir)

    def _parse_gtfs_to_layers(self, folder_or_zip, title_prefix="GTFS"):
        """
        Parse un dossier ou une archive GTFS (stops.txt, shapes.txt) et génère des GeoJSON d'arrêts et de tracés.
        """
        created_geojson_paths = []
        folder = folder_or_zip
        if not os.path.isdir(folder):
            return created_geojson_paths

        stops_file = None
        shapes_file = None

        for root, _dirs, files in os.walk(folder):
            for f in files:
                f_lower = f.lower()
                if f_lower == 'stops.txt':
                    stops_file = os.path.join(root, f)
                elif f_lower == 'shapes.txt':
                    shapes_file = os.path.join(root, f)

        if not stops_file and not shapes_file:
            return created_geojson_paths

        out_dir = self._new_output_dir()
        file_prefix = _safe_filename(title_prefix, default="gtfs")

        # 1. Parsing stops.txt -> Arrêts (Point)
        if stops_file and os.path.exists(stops_file):
            try:
                features = []
                with open(stops_file, 'r', encoding='utf-8-sig', errors='replace') as sf:
                    reader = csv.DictReader(sf)
                    for row in reader:
                        lat_val = row.get('stop_lat') or row.get('lat') or row.get('latitude')
                        lon_val = row.get('stop_lon') or row.get('lon') or row.get('longitude')
                        if lat_val and lon_val:
                            try:
                                lat = float(lat_val.strip())
                                lon = float(lon_val.strip())
                                props = {k: v for k, v in row.items() if k not in ('stop_lat', 'stop_lon', 'lat', 'lon')}
                                if 'nom' not in props and 'name' not in props:
                                    props['nom'] = row.get('stop_name') or row.get('name') or row.get('stop_id') or 'Arrêt'
                                features.append({
                                    "type": "Feature",
                                    "geometry": {"type": "Point", "coordinates": [lon, lat]},
                                    "properties": props
                                })
                            except ValueError:
                                continue

                if features:
                    out_stops = os.path.join(out_dir, f"{file_prefix}_arrets.geojson")
                    with open(out_stops, 'w', encoding='utf-8') as of:
                        json.dump({"type": "FeatureCollection", "features": features}, of, ensure_ascii=False)
                    created_geojson_paths.append((out_stops, f"{title_prefix} - Arrêts"))
            except Exception as e:
                _log(f"Erreur parsing GTFS stops: {e}", Qgis.MessageLevel.Warning)

        # 2. Parsing shapes.txt -> Tracés de lignes (LineString)
        if shapes_file and os.path.exists(shapes_file):
            try:
                shapes_dict = {}
                with open(shapes_file, 'r', encoding='utf-8-sig', errors='replace') as shf:
                    reader = csv.DictReader(shf)
                    for row in reader:
                        shape_id = row.get('shape_id', 'line')
                        lat_val = row.get('shape_pt_lat') or row.get('lat')
                        lon_val = row.get('shape_pt_lon') or row.get('lon')
                        seq_val = row.get('shape_pt_sequence') or '0'
                        if lat_val and lon_val:
                            try:
                                lat = float(lat_val.strip())
                                lon = float(lon_val.strip())
                                seq = int(seq_val.strip()) if seq_val.strip().isdigit() else 0
                                shapes_dict.setdefault(shape_id, []).append((seq, [lon, lat]))
                            except ValueError:
                                continue

                features = []
                for shape_id, pts in shapes_dict.items():
                    pts.sort(key=lambda x: x[0])
                    coords = [p[1] for p in pts]
                    if len(coords) >= 2:
                        features.append({
                            "type": "Feature",
                            "geometry": {"type": "LineString", "coordinates": coords},
                            "properties": {"shape_id": shape_id}
                        })

                if features:
                    out_shapes = os.path.join(out_dir, f"{file_prefix}_traces.geojson")
                    with open(out_shapes, 'w', encoding='utf-8') as of:
                        json.dump({"type": "FeatureCollection", "features": features}, of, ensure_ascii=False)
                    created_geojson_paths.append((out_shapes, f"{title_prefix} - Tracés"))
            except Exception as e:
                _log(f"Erreur parsing GTFS shapes: {e}", Qgis.MessageLevel.Warning)

        return created_geojson_paths

    @staticmethod
    def _xml_has_dtd(xml_path):
        """Refuse les documents XML déclarant un DOCTYPE / ENTITY (XXE, billion laughs)."""
        with open(xml_path, 'rb') as xf:
            head = xf.read(4096).lower()
        return b'<!doctype' in head or b'<!entity' in head

    @staticmethod
    def _local_tag(tag):
        if not isinstance(tag, str):
            return ''
        return tag.rsplit('}', 1)[-1].rsplit(':', 1)[-1]

    def _netex_child(self, elem, local_name):
        for child in list(elem):
            if self._local_tag(child.tag) == local_name:
                return child
        return None

    def _netex_location_coords(self, location):
        """Lit (lon, lat) dans un élément NeTEx <Location> (Longitude/Latitude ou gml:pos)."""
        if location is None:
            return None
        lon_el = self._netex_child(location, 'Longitude')
        lat_el = self._netex_child(location, 'Latitude')
        if lon_el is not None and lat_el is not None:
            try:
                lon = float((lon_el.text or '').strip())
                lat = float((lat_el.text or '').strip())
                if -180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0:
                    return lon, lat
            except ValueError:
                return None
        pos_el = self._netex_child(location, 'pos')
        if pos_el is not None and pos_el.text:
            parts = pos_el.text.split()
            if len(parts) >= 2:
                try:
                    v1, v2 = float(parts[0]), float(parts[1])
                except ValueError:
                    return None
                if abs(v1) > 180 or abs(v2) > 180:
                    return None  # coordonnées projetées non gérées ici
                if 41.0 <= v1 <= 52.0 and -6.0 <= v2 <= 11.0:
                    return v2, v1  # gml:pos "lat lon" (EPSG:4326)
                return v1, v2
        return None

    def _parse_netex_to_layers(self, folder_or_file, title_prefix="NeTEx"):
        """
        Parse des fichiers NeTEx XML / Transmodel et génère un GeoJSON ponctuel d'arrêts (StopPlace, Quay,
        ScheduledStopPoint). Nom et coordonnées sont lus dans le MÊME élément (iterparse, espaces de noms ignorés).
        """
        xml_files = []
        if os.path.isfile(folder_or_file) and folder_or_file.lower().endswith('.xml'):
            xml_files.append(folder_or_file)
        elif os.path.isdir(folder_or_file):
            for root, _dirs, files in os.walk(folder_or_file):
                for f in files:
                    if f.lower().endswith('.xml') and not f.startswith('._'):
                        xml_files.append(os.path.join(root, f))

        features = []
        seen = set()
        target_tags = ('StopPlace', 'Quay', 'ScheduledStopPoint', 'StopPoint')

        for xml_path in xml_files:
            try:
                if self._xml_has_dtd(xml_path):
                    _log(f"NeTEx ignoré (DOCTYPE/ENTITY interdit) : {os.path.basename(xml_path)}", Qgis.MessageLevel.Warning)
                    continue
                for _event, elem in ET.iterparse(xml_path, events=('end',)):  # nosec B314 - DTD rejetée ci-dessus
                    tag = self._local_tag(elem.tag)
                    if tag not in target_tags:
                        continue
                    centroid = self._netex_child(elem, 'Centroid')
                    location = self._netex_child(centroid, 'Location') if centroid is not None else None
                    if location is None:
                        location = self._netex_child(elem, 'Location')
                    coords = self._netex_location_coords(location)
                    if coords:
                        name_el = self._netex_child(elem, 'Name')
                        if name_el is None:
                            name_el = self._netex_child(elem, 'ShortName')
                        nom = (name_el.text or '').strip() if name_el is not None and name_el.text else "Arrêt NeTEx"
                        lon, lat = coords
                        key = (tag, round(lon, 6), round(lat, 6), nom)
                        if key not in seen:
                            seen.add(key)
                            features.append({
                                "type": "Feature",
                                "geometry": {"type": "Point", "coordinates": [lon, lat]},
                                "properties": {
                                    "id": elem.get('id') or f"netex_{len(features) + 1}",
                                    "nom": nom,
                                    "type": tag
                                }
                            })
                    elem.clear()
            except Exception as e:
                _log(f"Erreur parsing NeTEx XML {xml_path}: {e}", Qgis.MessageLevel.Warning)

        if features:
            out_dir = self._new_output_dir()
            out_geojson = os.path.join(out_dir, f"{_safe_filename(title_prefix, default='netex')}_arrets.geojson")
            with open(out_geojson, 'w', encoding='utf-8') as of:
                json.dump({"type": "FeatureCollection", "features": features}, of, ensure_ascii=False)
            return [(out_geojson, f"{title_prefix} - Arrêts & Pôles")]

        return []

    def _resolve_fallback_url(self, failed_url, error=None):
        """
        Retrouve une URL de remplacement UNIQUEMENT si la ressource a disparu (HTTP 404/410) et que
        l'URL d'origine commence par un préfixe connu (KNOWN_URL_FALLBACKS) ou est une ressource
        statique data.gouv.fr (recherche via l'API du jeu de données). La substitution est journalisée.
        """
        if not failed_url or not isinstance(error, urllib.error.HTTPError) or error.code not in (404, 410):
            return None
        try:
            for prefix, substitute in self.KNOWN_URL_FALLBACKS:
                if failed_url.startswith(prefix) and failed_url != substitute:
                    _log(f"URL introuvable (HTTP {error.code}) : {failed_url} -> substitution connue : {substitute}", Qgis.MessageLevel.Warning)
                    return substitute

            static_prefix = "https://static.data.gouv.fr/resources/"
            if failed_url.startswith(static_prefix):
                slug = failed_url[len(static_prefix):].split('/')[0]
                if slug and re.fullmatch(r'[A-Za-z0-9_.-]+', slug):
                    api_url = f"https://www.data.gouv.fr/api/1/datasets/{urllib.parse.quote(slug, safe='')}/"
                    content = fetch_url_bytes(api_url, timeout_ms=5000)
                    data = json.loads(content.decode('utf-8'))
                    failed_ext = os.path.splitext(failed_url.split('?')[0])[1].lower().lstrip('.')
                    candidates = []
                    for r in data.get('resources', []):
                        u = r.get('url', '') or ''
                        fmt = (r.get('format') or '').lower()
                        if u and u != failed_url and u.startswith('https://') and any(k in fmt for k in ('geojson', 'json', 'shp', 'zip', 'csv', 'gpkg')):
                            candidates.append((0 if failed_ext and failed_ext in fmt else 1, u))
                    if candidates:
                        candidates.sort(key=lambda c: c[0])
                        substitute = candidates[0][1]
                        _log(f"URL introuvable (HTTP {error.code}) : {failed_url} -> ressource active data.gouv.fr : {substitute}", Qgis.MessageLevel.Warning)
                        return substitute
        except Exception as ex:
            _log(f"Échec résolution fallback URL pour {failed_url}: {ex}", Qgis.MessageLevel.Warning)
        return None

    def _apply_automatic_symbology(self, layer, item):
        """
        Applique automatiquement la symbologie et le style cartographique officiel français :
        - Cadastre Parcelles : Contour marron/orange fin (#b45014), fond transparent
        - Cadastre Bâtiments : Remplissage marron/orange (#dca078)
        - Urbanisme GPU (Zonage) : Rendu catégorisé (U: Rouge, AU: Orange, A: Jaune, N: Vert)
        - Adresses BAN / Météo / IRVE : Marqueurs ponctuels circulaires colorés
        - Limites administratives : Contours bleus épurés (#1a73e8)
        - Transports / Pistes cyclables : Lignes vertes (#2e7d32) ou gares/arrêts (#0277bd)
        - Risques / Inondations : Polygones bleus/rouges semi-transparents
        """
        if not layer or not layer.isValid() or not isinstance(layer, QgsVectorLayer):
            return

        try:
            from qgis.PyQt.QtGui import QColor

            layer_type = item.extra.get('layer_type') if hasattr(item, 'extra') and item.extra else ''
            title_lower = (getattr(layer, 'name', lambda: '')() or item.title or '').lower()
            geom_type = layer.geometryType()
            gname = geometry_type_name(layer)

            # 1. Cadastre : Parcelles vs Bâtiments
            if 'parcelle' in title_lower or layer_type == 'parcelle':
                if gname == 'polygon':
                    sym = QgsFillSymbol.createSimple({
                        'color': '0,0,0,0',
                        'outline_color': '180,80,20,255',
                        'outline_width': '0.3',
                        'outline_style': 'solid'
                    })
                    layer.setRenderer(QgsSingleSymbolRenderer(sym))
                    layer.triggerRepaint()
            elif 'batiment' in title_lower or 'bâti' in title_lower or layer_type == 'batiment':
                if gname == 'polygon':
                    sym = QgsFillSymbol.createSimple({
                        'color': '220,160,120,200',
                        'outline_color': '150,60,20,255',
                        'outline_width': '0.3',
                        'outline_style': 'solid'
                    })
                    layer.setRenderer(QgsSingleSymbolRenderer(sym))
                    layer.triggerRepaint()

            # 2. Urbanisme GPU : Zonage (U, AU, A, N)
            elif 'zone_urba' in title_lower or 'zonage' in title_lower or 'plu' in title_lower:
                if gname == 'polygon' and 'typezone' in [f.name().lower() for f in layer.fields()]:
                    field_name = next(f.name() for f in layer.fields() if f.name().lower() == 'typezone')
                    colors = {
                        'U': QColor(227, 26, 28, 120),
                        'AU': QColor(255, 127, 0, 120),
                        'A': QColor(255, 255, 51, 120),
                        'N': QColor(51, 160, 44, 120)
                    }
                    categories = []
                    for val, col in colors.items():
                        s = QgsFillSymbol.createSimple({
                            'color': f"{col.red()},{col.green()},{col.blue()},{col.alpha()}",
                            'outline_color': '80,80,80,255',
                            'outline_width': '0.2'
                        })
                        categories.append(QgsRendererCategory(val, s, f"Zone {val}"))
                    layer.setRenderer(QgsCategorizedSymbolRenderer(field_name, categories))
                    layer.triggerRepaint()

            # 3. Adresses BAN / Stations Météo / IRVE
            elif any(x in title_lower for x in ('adresse', 'ban', 'irve', 'borne', 'station', 'meteo')):
                if gname == 'point':
                    sym = QgsSymbol.defaultSymbol(geom_type)
                    if 'meteo' in title_lower or 'station' in title_lower:
                        sym.setColor(QColor(2, 136, 209))
                    elif 'irve' in title_lower or 'borne' in title_lower:
                        sym.setColor(QColor(0, 150, 136))
                    else:
                        sym.setColor(QColor(26, 115, 232))
                    sym.setSize(2.8)
                    layer.setRenderer(QgsSingleSymbolRenderer(sym))
                    layer.triggerRepaint()

            # 4. Pistes cyclables / Voies vertes
            elif 'cyclable' in title_lower or 'velo' in title_lower:
                if gname == 'line':
                    sym = QgsSymbol.defaultSymbol(geom_type)
                    sym.setColor(QColor(46, 125, 50))
                    sym.setWidth(0.8)
                    layer.setRenderer(QgsSingleSymbolRenderer(sym))
                    layer.triggerRepaint()

            # 5. Limites Administratives
            elif any(x in title_lower for x in ('commune', 'département', 'iris', 'region')):
                if gname == 'polygon':
                    sym = QgsSymbol.defaultSymbol(geom_type)
                    sym.setColor(QColor(26, 115, 232, 20))
                    if sym.symbolLayerCount() > 0:
                        sym.symbolLayer(0).setStrokeColor(QColor(26, 115, 232))
                        sym.symbolLayer(0).setStrokeWidth(0.6)
                    layer.setRenderer(QgsSingleSymbolRenderer(sym))
                    layer.triggerRepaint()
        except Exception as style_err:
            _log(f"Application symbologie automatique ignorée: {style_err}", Qgis.MessageLevel.Warning)

    def _apply_crs_and_filters(self, layer, item, target_crs=None, territory_filter=None):
        if not layer or not layer.isValid():
            return layer

        reprojected_layer = layer

        try:
            if target_crs and target_crs != "Native" and "Variable" not in target_crs:
                target_crs_obj = QgsCoordinateReferenceSystem(target_crs)
                if target_crs_obj.isValid():
                    current_crs = layer.crs()
                    if not current_crs.isValid():
                        layer.setCrs(target_crs_obj)
                    elif current_crs.authid().upper() != target_crs_obj.authid().upper() and isinstance(layer, QgsVectorLayer):
                        try:
                            from qgis import processing
                            res = processing.run("native:reprojectlayer", {
                                'INPUT': layer,
                                'TARGET_CRS': target_crs_obj,
                                'OUTPUT': 'memory:'
                            })
                            if res and 'OUTPUT' in res and res['OUTPUT'].isValid():
                                reprojected_layer = res['OUTPUT']
                                reprojected_layer.setName(layer.name())
                        except Exception as reproj_err:
                            _log(f"Reprojection native non effectuée: {reproj_err}", Qgis.MessageLevel.Warning)
        except Exception as crs_err:
            _log(f"Gestion du CRS ignorée: {crs_err}", Qgis.MessageLevel.Warning)

        if isinstance(reprojected_layer, QgsVectorLayer) and reprojected_layer.isValid():
            target_for_filters = reprojected_layer

            # NIVEAU 1 : FILTRAGE ATTRIBUTAIRE AUTOMATIQUE
            try:
                extra = item.extra if getattr(item, 'extra', None) else {}
                raw_filter = str(territory_filter or extra.get('code_insee') or '').strip()
                if self._has_territory(raw_filter):
                    self._apply_attribute_filter(target_for_filters, raw_filter)
            except Exception as filter_err:
                _log(f"Erreur d'application du filtre par attribut: {filter_err}", Qgis.MessageLevel.Warning)

            # NIVEAU 2 : DÉCOUPAGE GÉOMÉTRIQUE SPATIAL SELON LE TERRITOIRE
            # (lève RuntimeError en cas d'échec : jamais de retour silencieux de la couche France entière)
            if self._has_territory(territory_filter) and geometry_type_name(target_for_filters) != 'none':
                clipped_layer = self._clip_layer_to_territory(target_for_filters, territory_filter)
                if clipped_layer is not None:
                    reprojected_layer = clipped_layer
                    target_for_filters = clipped_layer

            self._apply_automatic_symbology(target_for_filters, item)

        return reprojected_layer

    @staticmethod
    def _quote_ident(name):
        return '"' + str(name).replace('"', '""') + '"'

    @staticmethod
    def _quote_literal(value):
        return "'" + str(value).replace("'", "''") + "'"

    def _apply_attribute_filter(self, layer, raw_filter):
        """
        Applique un filtre attributaire (codes INSEE commune/département/région, noms) via setSubsetString.
        Noms de champs entre guillemets, littéraux échappés, comparaison de noms insensible à la casse.
        Le résultat de setSubsetString est vérifié ; en cas de refus ou de 0 entité le filtre est retiré.
        """
        filter_codes = [c.strip() for c in raw_filter.split(',') if c.strip()]
        fields = [f.name() for f in layer.fields()]
        code_clauses = []
        name_targets = []

        for raw_code in filter_codes:
            clean_filter = raw_code.replace("epci:", "").replace("dep:", "").replace("reg:", "").replace("com:", "").strip()
            dep_code = None
            if clean_filter.isdigit() and len(clean_filter) == 5:
                dep_code = clean_filter[:3] if clean_filter.startswith('97') else clean_filter[:2]

            for fname in fields:
                fname_lower = fname.lower()
                qf = self._quote_ident(fname)
                if fname_lower in ('insee_com', 'code_insee', 'insee', 'code_com', 'insee_commune', 'cd_insee', 'depcom', 'code'):
                    if clean_filter.isdigit() and len(clean_filter) == 5:
                        code_clauses.append(f"{qf} = {self._quote_literal(clean_filter)}")
                elif fname_lower in ('insee_dep', 'code_dep', 'dep', 'departement', 'code_dept', 'dpt', 'cd_dep'):
                    if dep_code:
                        code_clauses.append(f"{qf} = {self._quote_literal(dep_code)}")
                    elif (clean_filter.isdigit() and len(clean_filter) in (2, 3)) or clean_filter.upper() in ('2A', '2B'):
                        code_clauses.append(f"{qf} = {self._quote_literal(clean_filter)}")
                elif fname_lower in ('code_reg', 'reg', 'insee_reg', 'reg_code', 'region', 'cd_reg'):
                    if clean_filter.isdigit() and len(clean_filter) == 2:
                        code_clauses.append(f"{qf} = {self._quote_literal(clean_filter)}")
                elif fname_lower in ('nom_com', 'nom', 'commune', 'nom_commune', 'nom_dept', 'nom_dep', 'nom_reg', 'libelle', 'libgeo'):
                    if clean_filter and not clean_filter.isdigit():
                        name_targets.append((qf, clean_filter))

        if not code_clauses and not name_targets:
            return False

        def _build(case_insensitive):
            clauses = list(code_clauses)
            for qf, val in name_targets:
                lit = self._quote_literal(f"%{val}%")
                if case_insensitive:
                    clauses.append(f"lower({qf}) LIKE lower({lit})")
                else:
                    clauses.append(f"{qf} LIKE {lit}")
            return " OR ".join(clauses)

        variants = [_build(True)]
        if name_targets:
            variants.append(_build(False))  # repli pour les fournisseurs sans fonction lower()

        for clause in variants:
            ok = layer.setSubsetString(clause)
            if ok is False:
                continue
            if layer.featureCount() == 0:
                layer.setSubsetString("")
                _log(f"Filtre attributaire sans résultat sur '{layer.name()}' ({clause}) : retiré, découpage spatial seul.")
                return False
            return True

        layer.setSubsetString("")
        _log(f"Filtre attributaire refusé par le fournisseur '{layer.providerType()}' pour '{layer.name()}'.", Qgis.MessageLevel.Warning)
        return False

    def _coerce_geometry(self, geom, target_wkb, target_gname):
        """
        Adapte un résultat d'intersection au type de la couche cible : supprime les parties vides ou
        d'une autre dimension (ex. points/lignes issus d'un polygone), puis convertit en multi-type.
        Retourne None si rien d'exploitable ne subsiste.
        """
        if geom is None or geom.isEmpty():
            return None

        is_collection = QgsWkbTypes.displayString(QgsWkbTypes.flatType(geom.wkbType())) == 'GeometryCollection'
        if is_collection or geometry_type_name(geom) != target_gname:
            parts = [p for p in geom.asGeometryCollection() if p is not None and not p.isEmpty() and geometry_type_name(p) == target_gname]
            if not parts:
                return None
            geom = QgsGeometry.collectGeometry(parts) if len(parts) > 1 else parts[0]

        if geom.wkbType() != target_wkb and hasattr(geom, 'coerceToType'):
            try:
                coerced = [g for g in geom.coerceToType(target_wkb) if g is not None and not g.isEmpty()]
                if len(coerced) == 1:
                    geom = coerced[0]
                elif len(coerced) > 1:
                    geom = QgsGeometry.collectGeometry(coerced)
            except Exception as coerce_err:
                _log(f"coerceToType ignoré : {coerce_err}")

        if QgsWkbTypes.isMultiType(target_wkb) and not geom.isMultipart():
            geom.convertToMultiType()

        if geom.isEmpty() or geometry_type_name(geom) != target_gname:
            return None
        return geom

    def _clip_layer_to_territory(self, src, territory_filter):
        """
        Découpe une couche vectorielle selon le contour du territoire.
        - contour indisponible : avertissement journalisé, None retourné (couche non découpée) ;
        - aucune entité dans le territoire : couche mémoire vide nommée « (0 entité dans le territoire) » ;
        - erreur pendant le découpage : RuntimeError (jamais de retour silencieux de la couche complète).
        """
        terr_geom, terr_crs_str = self._get_territory_geometry(territory_filter)
        if terr_geom is None or terr_geom.isEmpty():
            _log(f"Contour du territoire '{territory_filter}' indisponible : '{src.name()}' n'a PAS été découpée.", Qgis.MessageLevel.Warning)
            return None

        gname = geometry_type_name(src)
        src_wkb = src.wkbType()
        if 'unknown' in QgsWkbTypes.displayString(src_wkb).lower():
            src_wkb = QgsWkbTypes.parseType({'point': 'MultiPoint', 'line': 'MultiLineString', 'polygon': 'MultiPolygon'}[gname])
        target_wkb = src_wkb if gname == 'point' else QgsWkbTypes.multiType(src_wkb)

        clipped_features = []
        dropped = 0
        try:
            layer_crs = src.crs()
            terr_crs = QgsCoordinateReferenceSystem(terr_crs_str)
            terr_geom_transformed = QgsGeometry(terr_geom)
            if layer_crs.isValid() and terr_crs.isValid() and layer_crs != terr_crs:
                # Contexte autonome : pas d'accès à QgsProject.instance() depuis un thread de travail
                xform = QgsCoordinateTransform(terr_crs, layer_crs, QgsCoordinateTransformContext())
                terr_geom_transformed.transform(xform)

            bbox_request = QgsFeatureRequest().setFilterRect(terr_geom_transformed.boundingBox())
            for feat in src.getFeatures(bbox_request):
                if not feat.hasGeometry():
                    continue
                g = feat.geometry()
                if not g.intersects(terr_geom_transformed):
                    continue
                new_feat = QgsFeature(feat)
                if gname == 'point':
                    clipped_features.append(new_feat)
                    continue
                fixed = self._coerce_geometry(g.intersection(terr_geom_transformed), target_wkb, gname)
                if fixed is None:
                    dropped += 1
                    continue
                new_feat.setGeometry(fixed)
                clipped_features.append(new_feat)
        except Exception as spatial_err:
            _log(f"Erreur découpage spatial '{src.name()}': {spatial_err}", Qgis.MessageLevel.Critical)
            raise RuntimeError(f"Découpage territorial impossible pour « {src.name()} » : {spatial_err}") from spatial_err

        if clipped_features:
            clipped_name = f"{src.name()} (Découpé)"
        else:
            clipped_name = f"{src.name()} (0 entité dans le territoire)"
            _log(f"Aucune entité de '{src.name()}' dans le territoire '{territory_filter}'.", Qgis.MessageLevel.Warning)

        clipped_layer = QgsVectorLayer(QgsWkbTypes.displayString(target_wkb), clipped_name, "memory")
        clipped_layer.setCrs(src.crs())
        dp = clipped_layer.dataProvider()
        dp.addAttributes(src.fields().toList())
        clipped_layer.updateFields()
        if clipped_features:
            res = dp.addFeatures(clipped_features)
            ok = res[0] if isinstance(res, tuple) else bool(res)
            if not ok:
                raise RuntimeError(f"Découpage territorial : écriture des entités impossible pour « {src.name()} ».")
        clipped_layer.updateExtents()
        if dropped:
            _log(f"{dropped} entité(s) de '{src.name()}' ignorée(s) : intersection vide ou de dimension inférieure.")
        return clipped_layer

    def _load_vector_sublayers(self, path, title):
        """
        Charge toutes les sous-couches d'une source OGR multi-couches (GPKG, SQLite, KML, GML, GPX...).
        Format des descriptions subLayers() : 'idx<sep>nom<sep>nb<sep>géométrie<sep>...' (3.22 comme 3.30+),
        séparateur QgsDataProvider.sublayerSeparator(). Les sous-couches sans géométrie ne sont gardées
        que s'il n'existe aucune sous-couche spatiale. Retourne une liste de (couche, titre).
        """
        layer = QgsVectorLayer(path, title, "ogr")
        if not layer.isValid():
            return []
        try:
            sublayers = list(layer.dataProvider().subLayers() or [])
        except Exception:
            sublayers = []
        if len(sublayers) <= 1:
            return [(layer, title)]

        sep = sublayer_separator()
        parsed = []
        for desc in sublayers:
            parts = str(desc).split(sep)
            if len(parts) < 2 or not parts[1]:
                continue
            geom_str = parts[3].strip() if len(parts) > 3 else ''
            geomless = geom_str.lower() in ('none', 'nogeometry', 'no geometry')
            parsed.append((parts[1], geom_str, geomless))
        if not parsed:
            return [(layer, title)]

        has_spatial = any(not g for _, _, g in parsed)
        name_counts = {}
        for name, _, _ in parsed:
            name_counts[name] = name_counts.get(name, 0) + 1

        results = []
        for name, geom_str, geomless in parsed:
            if geomless and has_spatial:
                continue
            uri = f"{path}|layername={name}"
            sub_title = f"{title} ({name})"
            if name_counts[name] > 1 and geom_str and not geomless and geom_str.lower() != 'unknown':
                uri += f"|geometrytype={geom_str}"
                sub_title = f"{title} ({name} - {geom_str})"
            sub = QgsVectorLayer(uri, sub_title, "ogr")
            if sub.isValid():
                results.append((sub, sub_title))
            else:
                _log(f"Sous-couche non chargée : {uri}", Qgis.MessageLevel.Warning)
        return results or [(layer, title)]

    @staticmethod
    def _sniff_delimited_with_coords(path):
        """Vrai si un fichier texte est un tableau délimité dont l'en-tête contient des colonnes lat/lon (ou WKT)."""
        try:
            with open(path, 'r', encoding='utf-8-sig', errors='replace') as f:
                sample = f.read(8192)
        except OSError:
            return False
        if not sample or '\n' not in sample:
            return False
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=',;\t|')
            delim = dialect.delimiter
        except csv.Error:
            return False
        header = [h.strip().strip('"').strip("'").lower() for h in sample.splitlines()[0].split(delim)]
        if len(header) < 2:
            return False
        if any(h in _WKT_NAMES for h in header):
            return True
        return any(h in _LAT_NAMES for h in header) and any(h in _LON_NAMES for h in header)

    def _import_file_resource(self, item, target_crs=None, territory_filter=None, progress_callback=None):
        """
        Importe une ressource fichier avec support universel de tous les formats (archives, GTFS, NeTEx, multi-couches).
        """
        format_hint = item.extra.get('format') or item.data_type
        local_path = self.download_file(item.url, filename_hint=item.id, format_hint=format_hint, progress_callback=progress_callback)

        if not os.path.exists(local_path):
            return False, f"Impossible d'accéder au fichier téléchargé : {local_path}"

        # 1. SI C'EST UN DOSSIER D'EXTRACTION D'ARCHIVE (ZIP / TAR / GTFS / NETEX)
        if os.path.isdir(local_path):
            if progress_callback:
                progress_callback("Analyse du contenu de l'archive...")

            loaded_count = 0

            # A. Recherche de transport GTFS
            gtfs_layers = self._parse_gtfs_to_layers(local_path, title_prefix=item.title)
            for gpath, gtitle in gtfs_layers:
                layer = QgsVectorLayer(gpath, gtitle, "ogr")
                if layer.isValid():
                    final_layer = self._apply_crs_and_filters(layer, item, target_crs=target_crs, territory_filter=territory_filter)
                    self._add_layer_safely(final_layer)
                    loaded_count += 1

            # B. Recherche de transport NeTEx XML
            netex_layers = self._parse_netex_to_layers(local_path, title_prefix=item.title)
            for npath, ntitle in netex_layers:
                layer = QgsVectorLayer(npath, ntitle, "ogr")
                if layer.isValid():
                    final_layer = self._apply_crs_and_filters(layer, item, target_crs=target_crs, territory_filter=territory_filter)
                    self._add_layer_safely(final_layer)
                    loaded_count += 1

            # C. Recherche de fichiers vectoriels et tabulaires standards
            all_files = []
            for root, _dirs, files in os.walk(local_path):
                for f in files:
                    if not f.startswith('._') and '__MACOSX' not in root:
                        all_files.append(os.path.join(root, f))

            lower_names = {os.path.basename(p).lower() for p in all_files}
            is_gtfs = bool(gtfs_layers) or ('stops.txt' in lower_names and bool(lower_names & {'stop_times.txt', 'routes.txt', 'trips.txt'}))
            shp_stems = {os.path.normcase(os.path.splitext(p)[0]) for p in all_files if p.lower().endswith('.shp')}

            vector_files = []
            raster_files = []
            csv_files = []
            sheet_files = []

            for f_path in all_files:
                f_name = os.path.basename(f_path)
                f_lower = f_name.lower()
                stem_lower = os.path.splitext(f_lower)[0]

                # Fichiers de documentation / licence : jamais chargés comme données
                if _DOC_FILE_RE.search(stem_lower) and f_lower.endswith(('.txt', '.csv', '.md', '.pdf', '.html', '.htm', '.xml')):
                    continue

                if f_lower.endswith(('.shp', '.geojson', '.gpkg', '.kml', '.tab', '.gml', '.fgb', '.sqlite', '.db', '.dxf', '.gpx')):
                    vector_files.append(f_path)
                elif f_lower.endswith(('.tif', '.tiff', '.geotiff', '.asc', '.ecw', '.jp2', '.xyz', '.dem', '.img')):
                    raster_files.append(f_path)
                elif f_lower.endswith('.csv'):
                    csv_files.append(f_path)
                elif f_lower.endswith('.txt'):
                    if is_gtfs and f_lower in GTFS_TXT_FILES:
                        continue  # arrêts et tracés GTFS déjà chargés via le parseur dédié
                    if self._sniff_delimited_with_coords(f_path):
                        csv_files.append(f_path)
                elif f_lower.endswith('.dbf'):
                    # Un .dbf accompagnant un .shp fait partie du Shapefile : ne pas le charger seul
                    if os.path.normcase(os.path.splitext(f_path)[0]) not in shp_stems:
                        sheet_files.append(f_path)
                elif f_lower.endswith(('.xlsx', '.xls', '.ods', '.parquet', '.tsv')):
                    sheet_files.append(f_path)

            for vpath in vector_files:
                base_name = os.path.splitext(os.path.basename(vpath))[0]
                layer_title = f"{item.title} ({base_name})" if len(vector_files) > 1 else item.title
                for layer, _sub_title in self._load_vector_sublayers(vpath, layer_title):
                    final_layer = self._apply_crs_and_filters(layer, item, target_crs=target_crs, territory_filter=territory_filter)
                    self._add_layer_safely(final_layer)
                    loaded_count += 1

            for rpath in raster_files:
                base_name = os.path.splitext(os.path.basename(rpath))[0]
                layer_title = f"{item.title} ({base_name})" if len(raster_files) > 1 else item.title
                layer = QgsRasterLayer(rpath, layer_title)
                if layer.isValid():
                    final_layer = self._apply_crs_and_filters(layer, item, target_crs=target_crs, territory_filter=territory_filter)
                    self._add_layer_safely(final_layer)
                    loaded_count += 1

            for cpath in csv_files:
                success, _ = self._import_csv_layer(cpath, item, target_crs=target_crs, territory_filter=territory_filter)
                if success:
                    loaded_count += 1

            for spath in sheet_files:
                base_name = os.path.splitext(os.path.basename(spath))[0]
                layer_title = f"{item.title} ({base_name})" if len(sheet_files) > 1 else item.title
                layer = QgsVectorLayer(spath, layer_title, "ogr")
                if layer.isValid():
                    self._add_layer_safely(layer)
                    loaded_count += 1

            if loaded_count > 0:
                return True, f"{loaded_count} couche(s) extraite(s) et ajoutée(s) avec succès depuis l'archive."
            return False, f"Aucun fichier spatial ou tabulaire directement exploitable trouvé dans l'archive : {local_path}"

        # 2. FICHIER UNIQUE INDIVIDUEL
        ext = os.path.splitext(local_path)[1].lower()

        # A. Raster (GeoTIFF, ECW, etc.)
        if ext in ('.tif', '.tiff', '.geotiff', '.asc', '.ecw', '.jp2', '.xyz', '.dem'):
            layer = QgsRasterLayer(local_path, item.title)
            if layer.isValid():
                final_layer = self._apply_crs_and_filters(layer, item, target_crs=target_crs)
                self._add_layer_safely(final_layer)
                return True, f"Couche raster '{item.title}' ajoutée avec succès."
            return False, "Échec de chargement de la couche raster."

        # B. Tableaux & Tableurs Excel / LibreOffice (XLSX, XLS, ODS, Parquet, DBF, TSV)
        if ext in ('.xlsx', '.xls', '.ods', '.parquet', '.dbf', '.tsv') or any(k in str(format_hint).lower() for k in ('xlsx', 'xls', 'ods', 'excel', 'spreadsheet', 'parquet')):
            layer = QgsVectorLayer(local_path, item.title, "ogr")
            if layer.isValid():
                self._add_layer_safely(layer)
                return True, f"Table de données '{item.title}' (Excel/ODS) ajoutée avec succès dans QGIS."

        # C. Tableaux CSV / Délimités
        if ext == '.csv' or item.data_type == 'table' or (format_hint and 'csv' in format_hint.lower()):
            success, msg = self._import_csv_layer(local_path, item, target_crs=target_crs, territory_filter=territory_filter)
            if success:
                return True, msg

        # D. Vecteur OGR standard (Shapefile, GeoPackage, GeoJSON, KML, GML, TAB, GPX, etc.), multi-couches inclus
        loaded = self._load_vector_sublayers(local_path, item.title)
        if loaded:
            for layer, _sub_title in loaded:
                final_layer = self._apply_crs_and_filters(layer, item, target_crs=target_crs, territory_filter=territory_filter)
                self._add_layer_safely(final_layer)
            if len(loaded) > 1:
                return True, f"{len(loaded)} couches vectorielles de '{item.title}' ajoutées avec succès."
            return True, f"Couche vectorielle '{item.title}' ajoutée avec succès."

        # E. Fichiers XML / NeTEx autonomes
        if ext in ('.xml', '.gml'):
            netex_res = self._parse_netex_to_layers(local_path, title_prefix=item.title)
            if netex_res:
                gpath, gtitle = netex_res[0]
                layer = QgsVectorLayer(gpath, gtitle, "ogr")
                if layer.isValid():
                    final_layer = self._apply_crs_and_filters(layer, item, target_crs=target_crs, territory_filter=territory_filter)
                    self._add_layer_safely(final_layer)
                    return True, f"Couche NeTEx '{item.title}' extraite et ajoutée avec succès."

        # F. JSON / APIs REST à convertir en GeoJSON ou Table CSV
        if ext in ('.json', '.dat') or 'json' in ext:
            converted_path, convert_msg, is_table = self._try_convert_json_to_spatial_or_table(local_path)
            if converted_path and os.path.exists(converted_path):
                if is_table:
                    success, msg = self._import_csv_layer(converted_path, item, target_crs=target_crs, territory_filter=territory_filter)
                    if success:
                        return True, f"Table attributaire '{item.title}' ajoutée avec succès."
                else:
                    layer = QgsVectorLayer(converted_path, item.title, "ogr")
                    if layer.isValid():
                        final_layer = self._apply_crs_and_filters(layer, item, target_crs=target_crs, territory_filter=territory_filter)
                        self._add_layer_safely(final_layer)
                        return True, f"Couche vectorielle '{item.title}' convertie et ajoutée avec succès."

            return False, f"Le fichier ne contient pas de données exploitables.\nDétail: {convert_msg}"

        return False, f"Format non valide pour le fichier : {local_path}"

    def _import_csv_layer(self, local_path, item, target_crs=None, territory_filter=None):
        """
        Importe un fichier CSV avec détection intelligente des coordonnées (Lon/Lat, X/Y Lambert-93, WKT, geo_point_2d).
        """
        try:
            from qgis.PyQt.QtWidgets import QApplication
            from qgis.PyQt.QtCore import QThread
            from ..ui.csv_import_dialog import CSVImportDialog
            from ..ui import qt_compat

            if QApplication.instance() and QThread.currentThread() == QApplication.instance().thread():
                dlg = CSVImportDialog(local_path, layer_title=item.title)
                res = qt_compat.exec_dialog(dlg)
                if res == qt_compat.DialogAccepted:
                    if dlg.selected_uri:
                        layer = QgsVectorLayer(dlg.selected_uri, item.title, "delimitedtext")
                        if layer.isValid():
                            final_layer = self._apply_crs_and_filters(layer, item, target_crs=target_crs, territory_filter=territory_filter)
                            self._add_layer_safely(final_layer)
                            return True, f"Couche CSV '{item.title}' configurée et ajoutée avec succès !"
                        else:
                            return False, "Impossible de charger la couche CSV avec la configuration sélectionnée."
                    return False, "Aucune configuration de géométrie sélectionnée."
                elif res == qt_compat.DialogRejected:
                    return False, "Importation CSV annulée par l'utilisateur."
        except Exception as dialog_err:
            _log(f"CSVImportDialog non exécuté: {dialog_err}", Qgis.MessageLevel.Warning)

        delimiter = ";"
        encoding = self._detect_text_encoding(local_path)
        x_field, y_field, wkt_field = None, None, None
        first_lines = []
        is_lambert93 = False

        try:
            with open(local_path, 'r', encoding='utf-8-sig', errors='replace') as f:
                first_lines = [f.readline() for _ in range(3)]
                sample_text = "".join(first_lines)

                # Comptage robuste des délimiteurs
                counts = {
                    ';': sample_text.count(';'),
                    ',': sample_text.count(','),
                    '\t': sample_text.count('\t'),
                    '|': sample_text.count('|')
                }
                delimiter = max(counts, key=counts.get) if max(counts.values()) > 0 else ","

                first_line = first_lines[0] if first_lines else ""
                raw_headers = [h.strip().strip('"').strip("'") for h in first_line.split(delimiter)]
                headers = [h.lower() for h in raw_headers]

                # Dictionnaire de correspondance exacte pour préserver la casse originale
                header_map = {orig.lower(): orig for orig in raw_headers}

                # Détection WKT
                for h in headers:
                    if h in ('wkt', 'geom', 'geometry', 'the_geom', 'geometrie', 'shape'):
                        wkt_field = header_map[h]
                        break

                # Détection X / Longitude et Y / Latitude
                lon_candidates = ('lon', 'lng', 'longitude', 'x', 'x_coord', 'xlongitude', 'x_longitude', 'xlong', 'x_long', 'long', 'coord_x', 'longitude_wgs84', 'lon_wgs84', 'x_wgs84', 'x_centroid', 'lon_dd', 'lon_pt')
                lat_candidates = ('lat', 'latitude', 'y', 'y_coord', 'ylatitude', 'y_latitude', 'ylat', 'y_lat', 'coord_y', 'latitude_wgs84', 'lat_wgs84', 'y_wgs84', 'y_centroid', 'lat_dd', 'lat_pt')
                l93_x_candidates = ('x_l93', 'x_lambert93', 'x_lambert_93', 'coord_x_l93', 'epsg_2154_x')
                l93_y_candidates = ('y_l93', 'y_lambert93', 'y_lambert_93', 'coord_y_l93', 'epsg_2154_y')

                if not wkt_field:
                    for h in headers:
                        if h in lon_candidates:
                            x_field = header_map[h]
                        elif h in lat_candidates:
                            y_field = header_map[h]
                        elif h in l93_x_candidates:
                            x_field = header_map[h]
                            is_lambert93 = True
                        elif h in l93_y_candidates:
                            y_field = header_map[h]
                            is_lambert93 = True

                # Détection de colonne composite geo_point_2d ou coordonnees
                if not (x_field and y_field) and not wkt_field:
                    for h in headers:
                        if h in ('geo_point_2d', 'coordonnees', 'coordinates', 'position', 'geom_x_y', 'coordonnees_xy', 'lat_lon'):
                            converted_csv = self._expand_composite_coords_csv(local_path, delimiter, header_map[h])
                            if converted_csv:
                                return self._import_csv_layer(converted_csv, item, target_crs=target_crs, territory_filter=territory_filter)

        except Exception as e:
            _log(f"Erreur analyse CSV: {e}", Qgis.MessageLevel.Warning)

        if x_field and y_field and not is_lambert93:
            # Colonnes X/Y génériques : valeurs hors [-180, 180] => Lambert-93 (données françaises)
            try:
                x_idx = [h.strip().strip('"').strip("'") for h in first_lines[0].split(delimiter)].index(x_field)
                sample_x = float(first_lines[1].split(delimiter)[x_idx].strip().strip('"').replace(',', '.'))
                is_lambert93 = abs(sample_x) > 180
            except (ValueError, IndexError):
                pass
        if is_lambert93:
            csv_crs = "EPSG:2154"
        elif x_field and y_field:
            csv_crs = "EPSG:4326"
        else:
            csv_crs = target_crs if (target_crs and "Native" not in target_crs and "Variable" not in target_crs) else "EPSG:4326"

        if x_field and y_field:
            uri = self._delimited_uri(local_path, [("delimiter", delimiter), ("useHeader", "yes"), ("xField", x_field), ("yField", y_field), ("crs", csv_crs), ("encoding", encoding)])
            layer = QgsVectorLayer(uri, item.title, "delimitedtext")
            if layer.isValid() and layer.featureCount() > 0:
                final_layer = self._apply_crs_and_filters(layer, item, target_crs=target_crs, territory_filter=territory_filter)
                self._add_layer_safely(final_layer)
                return True, f"Couche ponctuelle CSV '{item.title}' [{layer.featureCount()} entités] ajoutée avec succès."

        if wkt_field:
            uri = self._delimited_uri(local_path, [("delimiter", delimiter), ("useHeader", "yes"), ("wktField", wkt_field), ("crs", csv_crs), ("encoding", encoding)])
            layer = QgsVectorLayer(uri, item.title, "delimitedtext")
            if layer.isValid() and layer.featureCount() > 0:
                final_layer = self._apply_crs_and_filters(layer, item, target_crs=target_crs, territory_filter=territory_filter)
                self._add_layer_safely(final_layer)
                return True, f"Couche vectorielle WKT CSV '{item.title}' ajoutée avec succès."

        # Import en tant que table attributaire (sans géométrie)
        uri = self._delimited_uri(local_path, [("type", "csv"), ("delimiter", delimiter), ("useHeader", "yes"), ("geometry", "none"), ("encoding", encoding)])
        layer = QgsVectorLayer(uri, item.title, "delimitedtext")
        if not layer.isValid():
            layer = QgsVectorLayer(local_path, item.title, "ogr")

        if layer.isValid():
            final_layer = self._apply_crs_and_filters(layer, item, target_crs=target_crs, territory_filter=territory_filter)
            self._add_layer_safely(final_layer)
            return True, f"Table attributaire CSV '{item.title}' ajoutée avec succès au projet."

        return False, "Échec de lecture du fichier CSV."

    @staticmethod
    def _detect_text_encoding(path):
        """'UTF-8' si les 256 premiers Ko se décodent en UTF-8 (BOM géré par QGIS), sinon 'windows-1252'."""
        try:
            with open(path, 'rb') as f:
                raw = f.read(256 * 1024)
            try:
                raw.decode('utf-8')
            except UnicodeDecodeError as dec_err:
                if dec_err.start < len(raw) - 4:  # pas seulement un caractère tronqué en fin d'échantillon
                    return "windows-1252"
        except OSError:  # nosec B110 - défaut UTF-8
            pass
        return "UTF-8"

    @staticmethod
    def _delimited_uri(path, params):
        """URI du fournisseur delimitedtext : chemin via QUrl.fromLocalFile + paramètres encodés."""
        try:
            from qgis.PyQt.QtCore import QUrl
            base = bytes(QUrl.fromLocalFile(path).toEncoded()).decode('ascii')
        except Exception:
            base = "file:///" + urllib.parse.quote(path.replace(os.sep, '/').lstrip('/'), safe='/:')
        query = "&".join(f"{k}={_quote_all(v)}" for k, v in params)
        return f"{base}?{query}"

    def _expand_composite_coords_csv(self, local_path, delimiter, coord_col_name):
        """
        Extrait les coordonnées d'une colonne composite (ex: '48.8566, 2.3522' ou '[2.3522, 48.8566]')
        et génère un CSV propre avec colonnes latitude et longitude.
        """
        try:
            out_path = local_path + ".split_coords.csv"
            with open(local_path, 'r', encoding='utf-8-sig', errors='replace') as in_f, open(out_path, 'w', encoding='utf-8', newline='') as out_f:
                reader = csv.DictReader(in_f, delimiter=delimiter)
                if not reader.fieldnames:
                    return None
                
                fieldnames = list(reader.fieldnames) + ['calculated_latitude', 'calculated_longitude']
                writer = csv.DictWriter(out_f, fieldnames=fieldnames, delimiter=delimiter)
                writer.writeheader()

                for row in reader:
                    raw_val = row.get(coord_col_name, '') or ''
                    clean_val = raw_val.replace('[', '').replace(']', '').replace('(', '').replace(')', '').strip()
                    parts = re.split(r'[,;\s]+', clean_val)
                    if len(parts) >= 2:
                        try:
                            v1 = float(parts[0])
                            v2 = float(parts[1])
                            if -10 <= v1 <= 15 and 35 <= v2 <= 55:
                                lon, lat = v1, v2
                            else:
                                lat, lon = v1, v2
                            row['calculated_latitude'] = str(lat)
                            row['calculated_longitude'] = str(lon)
                        except ValueError:
                            pass
                    writer.writerow(row)

            return out_path
        except Exception as e:
            _log(f"Erreur expansion composite coords CSV: {e}", Qgis.MessageLevel.Warning)
            return None

    def _try_convert_json_to_spatial_or_table(self, filepath):
        """
        Analyse un JSON pour déterminer s'il s'agit d'un GeoJSON ou d'une table d'attributs (ex: COG Communes INSEE).
        Retourne (out_path, message, is_table).
        """
        content = None
        try:
            with open(filepath, 'r', encoding='utf-8-sig', errors='replace') as f:
                content = json.load(f)
        except Exception as e:
            return None, f"JSON illisible : {e}", False

        if isinstance(content, dict) and content.get('type') in ('FeatureCollection', 'Feature'):
            return filepath, "GeoJSON valide.", False

        # GBFS Feeds (vélos / trottinettes)
        if isinstance(content, dict) and 'data' in content and isinstance(content['data'], dict) and 'feeds' in content['data']:
            feeds = content['data']['feeds']
            target_feed_url = None
            for feed in feeds:
                fname = feed.get('name', '').lower()
                if fname in ('station_information', 'geofencing_zones', 'free_bike_status', 'stations', 'vehicles'):
                    target_feed_url = feed.get('url')
                    break
            
            if not target_feed_url and len(feeds) > 0:
                target_feed_url = feeds[0].get('url')

            if target_feed_url:
                try:
                    with self._fetch_url(target_feed_url, timeout=10) as resp:
                        sub_content = json.loads(resp.read().decode('utf-8-sig'))
                        return self._parse_json_features(sub_content, filepath)
                except Exception as ex:
                    _log(f"Erreur téléchargement sub-feed GBFS: {ex}", Qgis.MessageLevel.Warning)

        return self._parse_json_features(content, filepath)

    def _parse_json_features(self, content, orig_filepath):
        features = []
        items = []

        if isinstance(content, list):
            items = content
        elif isinstance(content, dict):
            if 'features' in content and isinstance(content['features'], list):
                items = content['features']
            elif 'results' in content and isinstance(content['results'], list):
                items = content['results']
            elif 'records' in content and isinstance(content['records'], list):
                items = content['records']
            elif 'data' in content:
                d = content['data']
                if isinstance(d, list):
                    items = d
                elif isinstance(d, dict):
                    for k in ('stations', 'vehicles', 'geofencing_zones', 'items', 'features', 'results'):
                        if k in d and isinstance(d[k], list):
                            items = d[k]
                            break
                    if not items:
                        for v in d.values():
                            if isinstance(v, list):
                                items = v
                                break

        for item in items:
            if not isinstance(item, dict):
                continue

            geom = None
            props = dict(item)

            if 'geometry' in item and isinstance(item['geometry'], dict):
                geom = item['geometry']
                props.pop('geometry', None)

            elif 'geo_point_2d' in item and isinstance(item['geo_point_2d'], dict):
                g2d = item['geo_point_2d']
                if 'lon' in g2d and 'lat' in g2d:
                    try:
                        geom = {"type": "Point", "coordinates": [float(g2d['lon']), float(g2d['lat'])]}
                    except (ValueError, TypeError):
                        geom = None

            elif any(k in item for k in ('lat', 'latitude', 'LAT', 'LATITUDE', 'lat_wgs84')) and any(k in item for k in ('lon', 'lng', 'longitude', 'LON', 'LONGITUDE', 'lon_wgs84')):
                try:
                    lat_k = next(k for k in ('lat', 'latitude', 'LAT', 'LATITUDE', 'lat_wgs84') if k in item)
                    lon_k = next(k for k in ('lon', 'lng', 'longitude', 'LON', 'LONGITUDE', 'lon_wgs84') if k in item)
                    lat = float(item[lat_k])
                    lon = float(item[lon_k])
                    geom = {
                        "type": "Point",
                        "coordinates": [lon, lat]
                    }
                except (ValueError, TypeError):
                    geom = None

            if geom:
                features.append({
                    "type": "Feature",
                    "geometry": geom,
                    "properties": props
                })

        if features:
            geojson_data = {
                "type": "FeatureCollection",
                "features": features
            }
            out_path = orig_filepath + ".converted.geojson"
            with open(out_path, 'w', encoding='utf-8') as f:
                json.dump(geojson_data, f, ensure_ascii=False)
            return out_path, f"{len(features)} entités spatiales extraites avec succès.", False

        # Si aucune géométrie n'est présente, conversion en table CSV propre
        if items and isinstance(items[0], dict):
            try:
                csv_path = orig_filepath + ".converted_table.csv"
                fieldnames = list(items[0].keys())
                with open(csv_path, 'w', encoding='utf-8-sig', newline='') as f_out:
                    writer = csv.DictWriter(f_out, fieldnames=fieldnames, delimiter=';')
                    writer.writeheader()
                    for row in items:
                        clean_row = {}
                        for k in fieldnames:
                            v = row.get(k, '')
                            if isinstance(v, (list, dict)):
                                clean_row[k] = json.dumps(v, ensure_ascii=False)
                            else:
                                clean_row[k] = str(v) if v is not None else ''
                        writer.writerow(clean_row)
                return csv_path, f"{len(items)} enregistrements tabulaires extraits.", True
            except Exception as tab_err:
                _log(f"Erreur conversion JSON en table CSV: {tab_err}", Qgis.MessageLevel.Warning)

        return None, "Aucune donnée géographique ni tabulaire exploitable trouvée.", False

    def _clean_ogc_url(self, raw_url):
        if not raw_url:
            return "", None

        try:
            parsed = urllib.parse.urlparse(raw_url)
            qs = urllib.parse.parse_qs(parsed.query)

            extracted_layers = (
                qs.get('LAYERS') or qs.get('layers') or qs.get('layer') or
                qs.get('TYPENAME') or qs.get('typename') or qs.get('typeName') or qs.get('typenames')
            )
            layer_name = extracted_layers[0] if extracted_layers else None

            reserved_keys = {'SERVICE', 'REQUEST', 'VERSION', 'FORMAT', 'LAYERS', 'LAYER', 'TYPENAME', 'TYPENAMES', 'STYLES', 'STYLE', 'SRS', 'CRS', 'BBOX', 'MAXFEATURES', 'SRSNAME'}
            for k in list(qs.keys()):
                if k.upper() in reserved_keys:
                    del qs[k]

            new_query = urllib.parse.urlencode(qs, doseq=True)
            clean_url = urllib.parse.urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_query, parsed.fragment))
            return clean_url, layer_name
        except Exception:
            return raw_url, None

    def _get_wms_capabilities(self, endpoint_url):
        """
        GetCapabilities WMS mis en cache par point d'accès : {'layers': set, 'layer_list': list, 'crs': set}.
        Un échec est mémorisé 60 s pour éviter des requêtes bloquantes répétées. Retourne None si indisponible.
        """
        key = (endpoint_url or '').strip()
        cached = self._wms_caps_cache.get(key)
        if cached is not None:
            caps, stamp = cached
            if caps is not None or (time.time() - stamp) < 60:
                return caps
        caps = None
        try:
            sep = "&" if "?" in key else "?"
            capabilities_url = key if "getcapabilities" in key.lower() else f"{key}{sep}SERVICE=WMS&REQUEST=GetCapabilities"
            chunks = []
            size = 0
            with self._fetch_url(capabilities_url, timeout=15, max_retries=2) as response:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > self.MAX_CAPABILITIES_BYTES:
                        raise RuntimeError("GetCapabilities trop volumineux")
                    chunks.append(chunk)
            xml_text = b"".join(chunks).decode('utf-8', errors='ignore')
            excluded = ('WMS', 'WFS', 'GETCAPABILITIES', 'WMS_CAPABILITIES', 'DEFAULT', 'GEORISQUES_SERVICES')
            layer_list = []
            for name in re.findall(r'<(?:\w+:)?Name(?:\s+[^>]*)?>\s*([^<]+?)\s*</(?:\w+:)?Name>', xml_text, re.IGNORECASE):
                n = name.strip()
                if n and n.upper() not in excluded and not n.startswith('http') and n not in layer_list:
                    layer_list.append(n)
            crs_set = {c.strip().upper() for c in re.findall(r'<(?:\w+:)?(?:CRS|SRS)>\s*([^<]+?)\s*</', xml_text, re.IGNORECASE)}
            caps = {'layers': set(layer_list), 'layer_list': layer_list, 'crs': crs_set}
        except Exception as e:
            _log(f"GetCapabilities WMS indisponible ({key}): {e}", Qgis.MessageLevel.Warning)
        self._wms_caps_cache[key] = (caps, time.time())
        return caps

    @staticmethod
    def _wms_uri(endpoint_url, layer_name, crs_code, fmt="image/png"):
        """URI du fournisseur WMS construite par QgsDataSourceUri (encodage attendu par QGIS, testé 3.40/4.x)."""
        params = [
            ("contextualWMSLegend", "0"),
            ("crs", crs_code),
            ("dpiMode", "7"),
            ("featureCount", "10"),
            ("format", fmt),
            ("layers", layer_name),
            ("styles", ""),
            ("url", endpoint_url),
        ]
        return _provider_uri(params)

    def _discover_wms_layer_name(self, raw_url):
        clean_url, _ = self._clean_ogc_url(raw_url)
        caps = self._get_wms_capabilities(clean_url or raw_url)
        if caps and caps['layer_list']:
            return caps['layer_list'][0]
        return None

    def _discover_wfs_layer_name(self, raw_url, search_title=None):
        try:
            sep = "&" if "?" in raw_url else "?"
            capabilities_url = f"{raw_url}{sep}SERVICE=WFS&REQUEST=GetCapabilities" if "GetCapabilities" not in raw_url else raw_url
            with self._fetch_url(capabilities_url, timeout=10) as response:
                xml_text = response.read().decode('utf-8', errors='ignore')
                ft_blocks = re.findall(r'<FeatureType(?:\s+[^>]*)?>([\s\S]*?)</FeatureType>', xml_text, re.IGNORECASE)
                best_name = None
                for block in ft_blocks:
                    name_match = re.search(r'<Name(?:\s+[^>]*)?>\s*([^<]+?)\s*</Name>', block, re.IGNORECASE)
                    title_match = re.search(r'<Title(?:\s+[^>]*)?>\s*([^<]+?)\s*</Title>', block, re.IGNORECASE)
                    n = name_match.group(1).strip() if name_match else None
                    t = title_match.group(1).strip() if title_match else None
                    if n and n.upper() not in ('WFS', 'WMS', 'DEFAULT'):
                        if not best_name:
                            best_name = n
                        if search_title and t and (search_title.lower() in t.lower() or t.lower() in search_title.lower()):
                            return n
                if best_name:
                    return best_name

                all_names = re.findall(r'<Name(?:\s+[^>]*)?>\s*([^<]+?)\s*</Name>', xml_text, re.IGNORECASE)
                for name in all_names:
                    n_clean = name.strip()
                    if n_clean.upper() not in ('WFS', 'WMS', 'GETCAPABILITIES', 'WFS_CAPABILITIES', 'DEFAULT') and not n_clean.startswith('http'):
                        return n_clean
        except Exception as e:
            _log(f"Impossible d'extraire le FeatureType WFS: {e}", Qgis.MessageLevel.Warning)
        return None

    def _import_wms_layer(self, item, target_crs=None, territory_filter=None):
        raw_url = item.extra.get('wms_url') or item.url or "https://data.geopf.fr/wms-r/ows"

        # 1. Gestion des couches XYZ (OpenStreetMap, RainViewer Radar Météo Temps Réel, etc.)
        if '{z}' in raw_url or 'tile.openstreetmap' in raw_url.lower() or 'rainviewer' in raw_url.lower() or 'xyz' in str(item.extra.get('format', '')).lower():
            xyz_url = raw_url
            if 'rainviewer' in raw_url.lower() or 'radar' in item.id.lower() or 'satellite' in item.id.lower():
                try:
                    with self._fetch_url("https://api.rainviewer.com/public/weather-maps.json", timeout=2, max_retries=1) as rv_resp:
                        if rv_resp.status == 200:
                            rv_data = json.loads(rv_resp.read().decode('utf-8'))
                            host = rv_data.get('host', 'https://tilecache.rainviewer.com')
                            if 'satellite' in item.id.lower() or 'satellite' in item.title.lower():
                                sat_past = rv_data.get('satellite', {}).get('infrared', [])
                                if sat_past:
                                    latest_path = sat_past[-1].get('path')
                                    xyz_url = f"{host}{latest_path}/256/{{z}}/{{x}}/{{y}}/0/1_1.png"
                            else:
                                radar_past = rv_data.get('radar', {}).get('past', [])
                                if radar_past:
                                    latest_path = radar_past[-1].get('path')
                                    xyz_url = f"{host}{latest_path}/256/{{z}}/{{x}}/{{y}}/2/1_1.png"
                except Exception as rv_err:
                    _log(f"RainViewer dynamic radar fetch: {rv_err}", Qgis.MessageLevel.Warning)

            if '{z}' not in xyz_url:
                xyz_url = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
            
            is_rainviewer = 'rainviewer' in xyz_url.lower() or 'radar' in item.id.lower() or 'satellite' in item.id.lower()
            # RainViewer limite ses tuiles au zoom 6 (les zooms >= 8 renvoient une image d'erreur 'Zoom Level Not Supported')
            zmax_val = 6 if is_rainviewer else 19
            uri = _provider_uri([("type", "xyz"), ("url", xyz_url), ("zmax", zmax_val), ("zmin", 0)])
            layer = QgsRasterLayer(uri, item.title, "wms")
            if layer.isValid():
                if is_rainviewer:
                    # Protection automatique : masquer les tuiles météo au niveau parcelle/bâtiment (< 1:50 000)
                    try:
                        layer.setScaleBasedVisibility(True)
                        layer.setMaximumScale(50000)
                        layer.setMinimumScale(0)
                    except Exception as scale_err:
                        _log(f"Seuil échelle non appliqué : {scale_err}")

                final_layer = self._apply_crs_and_filters(layer, item, target_crs=target_crs, territory_filter=territory_filter)
                self._add_layer_safely(final_layer)
                if self._has_territory(territory_filter):
                    self._create_and_add_wms_mask(item, territory_filter)
                return True, f"Couche dynamique XYZ '{item.title}' ajoutée avec succès."

        clean_url, url_layer_name = self._clean_ogc_url(raw_url)

        layer_name = item.extra.get('layer_name')
        if not layer_name and item.extra.get('wms_layers'):
            layer_name = item.extra.get('wms_layers')[0]
        if not layer_name:
            layer_name = url_layer_name
        if not layer_name:
            layer_name = self._discover_wms_layer_name(raw_url)

        candidate_layer_names = [layer_name] if layer_name else []
        title_lower = (item.title or "").lower()

        # Fallbacks et résolution automatique pour Géorisques
        if 'georisques' in clean_url.lower() or 'georisques' in raw_url.lower():
            if any(k in title_lower or k in str(layer_name).lower() for k in ('pprn', 'inond', 'eaip', 'prevention')):
                for cand in ('PPRN_ZONE_INOND', 'PPRN_PERIMETRE_INOND', 'PPRN_INOND', 'MASQ_EAIP'):
                    if cand not in candidate_layer_names:
                        candidate_layer_names.append(cand)
            elif any(k in title_lower or k in str(layer_name).lower() for k in ('argile', 'alearg', 'rga')):
                for cand in ('ALEARG_REALISE', 'ALEARG', 'ALEARG_REALISE_PE'):
                    if cand not in candidate_layer_names:
                        candidate_layer_names.append(cand)
            elif 'mvt' in title_lower or 'mouvement' in title_lower:
                if 'MVT_LOCALISE' not in candidate_layer_names:
                    candidate_layer_names.append('MVT_LOCALISE')
            elif 'cavite' in title_lower:
                if 'CAVITE_LOCALISEE' not in candidate_layer_names:
                    candidate_layer_names.append('CAVITE_LOCALISEE')
            else:
                for cand in ('MASQ_EAIP', 'PPRN_ZONE_INOND', 'ALEARG_REALISE'):
                    if cand not in candidate_layer_names:
                        candidate_layer_names.append(cand)

        if not candidate_layer_names:
            if 'geopf' in raw_url or 'geoportail' in raw_url:
                candidate_layer_names = ["CADASTRALPARCELS.PARCELLAIRE_EXPRESS" if "cadastre" in title_lower else "document"]
            elif 'brgm' in raw_url:
                candidate_layer_names = ["SCAN_D_GEOL50" if "geol" in title_lower else "GEOLOGIE"]
            else:
                return False, f"Impossible de déterminer le nom de la couche WMS pour : {raw_url}"

        candidate_urls = [clean_url]

        if 'data.geopf.fr' in clean_url:
            raster_indicators = ('PARCELLAIRE_EXPRESS', 'CADASTRALPARCELS', 'ORTHOIMAGERY', 'ORTHOPHOTOS', 'PLANIGN', 'MAPS', 'ELEVATION', 'SHADOW', 'CONTOUR')
            if any(ind in candidate_layer_names[0].upper() for ind in raster_indicators):
                if "https://data.geopf.fr/wms-r/ows" not in candidate_urls:
                    candidate_urls.insert(0, "https://data.geopf.fr/wms-r/ows")
            elif any(ind in candidate_layer_names[0].lower() for ind in ('document', 'zone_secteur', 'prescription')):
                if "https://data.geopf.fr/wms-v/ows" not in candidate_urls:
                    candidate_urls.insert(0, "https://data.geopf.fr/wms-v/ows")

        # Ordre des CRS : CRS cible de l'utilisateur, puis CRS de l'item (s'il est valide), puis défauts
        candidate_crs = []
        for cand_crs in (target_crs, item.crs, "EPSG:3857", "EPSG:4326", "EPSG:2154"):
            if not cand_crs or "Native" in cand_crs or "Variable" in cand_crs or cand_crs in candidate_crs:
                continue
            if QgsCoordinateReferenceSystem is not None and not QgsCoordinateReferenceSystem(cand_crs).isValid():
                continue
            candidate_crs.append(cand_crs)

        for endpoint_url in candidate_urls:
            # GetCapabilities récupéré une seule fois par point d'accès (cache) pour restreindre les essais
            caps = self._get_wms_capabilities(endpoint_url)
            layer_names = candidate_layer_names
            crs_list = candidate_crs
            if caps:
                known_layers = [n for n in candidate_layer_names if n in caps['layers']]
                if known_layers:
                    layer_names = known_layers
                if caps['crs']:
                    known_crs = [c for c in candidate_crs if c.upper() in caps['crs']]
                    if known_crs:
                        crs_list = known_crs

            for lyr_name in layer_names:
                for crs_code in crs_list:
                    uri = self._wms_uri(endpoint_url, lyr_name, crs_code)
                    layer = QgsRasterLayer(uri, item.title, "wms")

                    if layer.isValid():
                        final_layer = self._apply_crs_and_filters(layer, item, target_crs=target_crs, territory_filter=territory_filter)
                        self._add_layer_safely(final_layer)

                        if self._has_territory(territory_filter):
                            self._create_and_add_wms_mask(item, territory_filter, raster_layer=final_layer)

                        return True, f"Flux WMS '{item.title}' [{lyr_name}, {crs_code}] ajouté avec succès."

        return False, f"Impossible de se connecter au flux WMS : {clean_url}"

    def _create_and_add_wms_mask(self, item, territory_filter, raster_layer=None):
        try:
            terr_geom, terr_crs_str = self._get_territory_geometry(territory_filter)
            if not terr_geom or terr_geom.isEmpty():
                return

            dest_crs_str = "EPSG:3857"
            if raster_layer and raster_layer.crs().isValid():
                dest_crs_str = raster_layer.crs().authid()

            dest_crs = QgsCoordinateReferenceSystem(dest_crs_str)
            terr_crs = QgsCoordinateReferenceSystem(terr_crs_str)

            geom_trans = QgsGeometry(terr_geom)
            if dest_crs.isValid() and terr_crs.isValid() and dest_crs != terr_crs:
                xform = QgsCoordinateTransform(terr_crs, dest_crs, QgsCoordinateTransformContext())
                geom_trans.transform(xform)

            mask_layer = QgsVectorLayer("MultiPolygon", f"Emprise - {territory_filter}", "memory")
            mask_layer.setCrs(dest_crs)
            if not geom_trans.isMultipart():
                geom_trans.convertToMultiType()
            dp = mask_layer.dataProvider()
            feat = QgsFeature()
            feat.setGeometry(geom_trans)
            dp.addFeatures([feat])
            mask_layer.updateExtents()

            fill_sym = QgsFillSymbol.createSimple({
                'color': '255,255,255,255',
                'outline_color': '217,4,41,255',
                'outline_width': '0.8',
                'outline_style': 'solid'
            })
            inv_renderer = QgsInvertedPolygonRenderer()
            inv_renderer.setEmbeddedRenderer(QgsSingleSymbolRenderer(fill_sym))
            mask_layer.setRenderer(inv_renderer)

            self._add_layer_safely(mask_layer)
        except Exception as mask_err:
            _log(f"Erreur création masque WMS: {mask_err}", Qgis.MessageLevel.Warning)

    def _import_wfs_layer(self, item, target_crs=None, territory_filter=None, progress_callback=None):
        try:
            raw_url = item.extra.get('wfs_url') or item.url or "https://data.geopf.fr/wfs/ows"
            clean_url, url_layer_name = self._clean_ogc_url(raw_url)

            typename = item.extra.get('layer_name')
            if not typename and item.extra.get('wfs_layers'):
                typename = item.extra.get('wfs_layers')[0]
            if not typename:
                typename = url_layer_name

            if typename and (any(c in typename for c in (' ', '’', '\'', 'à', 'é', 'è', 'ê', 'ô')) or not any(c.isalnum() for c in typename)):
                discovered = self._discover_wfs_layer_name(raw_url, search_title=typename) or self._discover_wfs_layer_name(raw_url, search_title=item.title)
                if discovered:
                    typename = discovered

            if not typename or any(c in typename for c in (' ', '’', '\'')):
                typename = self._discover_wfs_layer_name(raw_url, search_title=item.title)

            if not typename:
                if 'geopf.fr' in raw_url or 'geoportail-urbanisme' in raw_url:
                    typename = "wfs_du:zone_urba"
                else:
                    typename = self._discover_wfs_layer_name(raw_url)

            if not typename:
                return False, f"Impossible de déterminer le nom technique WFS pour : {raw_url}"

            srs_code = target_crs if (target_crs and "Native" not in target_crs and "Variable" not in target_crs) else "EPSG:4326"
            code_insee = item.extra.get('code_insee')
            tf = (territory_filter or code_insee or '').strip()

            # 1. TENTATIVE D'IMPORT DIRECT GEOJSON WFS AVEC BBOX SPATIAL TERRITORIAL (paginé)
            if self._has_territory(tf):
                try:
                    terr_geom, terr_crs_str = self._get_territory_geometry(tf)
                    if terr_geom and not terr_geom.isEmpty():
                        if progress_callback:
                            progress_callback(f"Téléchargement WFS optimisé ({item.title})...")
                        cache_file = self._download_wfs_geojson_paged(clean_url, typename, terr_geom.boundingBox(), progress_callback=progress_callback)
                        if cache_file:
                            layer_direct = QgsVectorLayer(cache_file, item.title, "ogr")
                            if layer_direct.isValid() and layer_direct.featureCount() > 0:
                                final_layer = self._apply_crs_and_filters(layer_direct, item, target_crs=target_crs, territory_filter=territory_filter)
                                self._add_layer_safely(final_layer)
                                return True, f"Couche WFS '{item.title}' [{final_layer.featureCount()} entité(s)] découpée et ajoutée avec succès !"
                except Exception as direct_err:
                    _log(f"Import direct GeoJSON WFS ignoré: {direct_err}", Qgis.MessageLevel.Warning)

            # 2. CHARGEMENT WFS NATIVE VIA QGIS
            # pagingEnabled='true' : compris par 3.22 (booléen) comme par 3.36+ (alias de 'enabled').
            if QgsDataSourceUri is not None:
                ds_uri = QgsDataSourceUri()
                ds_uri.setParam("url", clean_url)
                ds_uri.setParam("typename", typename)
                ds_uri.setParam("srsname", srs_code)
                ds_uri.setParam("version", "auto")
                ds_uri.setParam("pagingEnabled", "true")
                ds_uri.setParam("preferCoordinatesForWfsT11", "false")
                uri_clean_wfs = ds_uri.uri(False)
            else:
                uri_clean_wfs = f"pagingEnabled='true' preferCoordinatesForWfsT11='false' srsname='{srs_code}' typename='{typename}' url='{clean_url}' version='auto'"
            layer_wfs = QgsVectorLayer(uri_clean_wfs, item.title, "WFS")
            if layer_wfs.isValid():
                final_layer = self._apply_crs_and_filters(layer_wfs, item, target_crs=target_crs, territory_filter=territory_filter)
                self._add_layer_safely(final_layer)
                return True, f"Flux WFS '{item.title}' [{typename}, {srs_code}] ajouté avec succès au projet."

            return False, f"Impossible de se connecter au flux WFS '{typename}' sur {clean_url}"
        except Exception as err:
            return False, f"Erreur lors de l'import WFS: {err}"

    def _download_wfs_geojson_paged(self, clean_url, typename, bbox, progress_callback=None):
        """
        GetFeature WFS 2.0 GeoJSON sur l'emprise (EPSG:4326) avec pagination COUNT/STARTINDEX,
        plafonnée à MAX_WFS_FEATURES (plafond journalisé). Retourne le chemin du GeoJSON fusionné ou None.
        """
        bbox_param = f"{bbox.yMinimum()},{bbox.xMinimum()},{bbox.yMaximum()},{bbox.xMaximum()},urn:ogc:def:crs:EPSG::4326"
        parsed = urllib.parse.urlparse(clean_url)
        base_query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        wfs_base = urllib.parse.urlunparse((parsed.scheme, parsed.netloc, parsed.path, '', '', ''))
        page_size = max(1, int(self.WFS_PAGE_SIZE))
        max_features = max(page_size, int(self.MAX_WFS_FEATURES))

        all_features = []
        start_index = 0
        first_ids = set()
        capped = False
        while True:
            params = list(base_query) + [
                ("SERVICE", "WFS"),
                ("REQUEST", "GetFeature"),
                ("VERSION", "2.0.0"),
                ("TYPENAMES", typename),
                ("OUTPUTFORMAT", "application/json"),
                ("SRSNAME", "EPSG:4326"),
                ("BBOX", bbox_param),
                ("COUNT", str(min(page_size, max_features - len(all_features)))),
                ("STARTINDEX", str(start_index)),
            ]
            direct_url = f"{wfs_base}?{urllib.parse.urlencode(params)}"
            with self._fetch_url(direct_url, timeout=30) as resp:
                if getattr(resp, 'status', 200) != 200:
                    break
                payload = resp.read(self.MAX_DOWNLOAD_BYTES + 1)
            if len(payload) > self.MAX_DOWNLOAD_BYTES:
                raise RuntimeError("Réponse WFS trop volumineuse.")
            head = payload.lstrip()[:200]
            if not head or head.startswith(b'<'):
                if start_index == 0:
                    return None
                break  # exception OGC sur une page suivante : on garde ce qui a été reçu
            data = json.loads(payload.decode('utf-8-sig'))
            feats = (data.get('features') or []) if isinstance(data, dict) else []
            if not feats:
                break
            # Serveur ignorant STARTINDEX : même première entité => arrêt pour éviter les doublons infinis
            marker = json.dumps(feats[0].get('id') or feats[0].get('properties'), sort_keys=True, default=str)
            if marker in first_ids:
                break
            first_ids.add(marker)
            all_features.extend(feats)
            if progress_callback:
                progress_callback(f"WFS : {len(all_features)} entité(s) reçue(s)...")
            if len(all_features) >= max_features:
                capped = True
                break
            if len(feats) < page_size:
                break
            start_index += len(feats)

        if not all_features:
            return None
        if capped:
            _log(f"WFS '{typename}' : import plafonné à {max_features} entités (MAX_WFS_FEATURES) ; données potentiellement incomplètes.", Qgis.MessageLevel.Warning)

        out_dir = tempfile.mkdtemp(prefix="wfs_", dir=self.cache_dir)
        cache_file = os.path.join(out_dir, f"wfs_{_safe_filename(typename, default='layer', max_len=40)}_{_short_hash(clean_url + '|' + typename + '|' + bbox_param)}.geojson")
        with open(cache_file, 'w', encoding='utf-8') as f_out:
            json.dump({"type": "FeatureCollection", "features": all_features}, f_out, ensure_ascii=False)
        return cache_file

    def _import_urban_doc(self, item, as_wms=False, target_crs=None, territory_filter=None, progress_callback=None):
        wms_url = item.extra.get('wms_url', 'https://data.geopf.fr/wms-v/ows')
        wfs_url = item.extra.get('wfs_url', 'https://data.geopf.fr/wfs/ows')

        clean_wms_url, _ = self._clean_ogc_url(wms_url)
        clean_wfs_url, _ = self._clean_ogc_url(wfs_url)

        added_count = 0
        srs_code = target_crs if (target_crs and "Native" not in target_crs and "Variable" not in target_crs) else "EPSG:3857"

        if as_wms or not item.wfs_layers:
            wms_layers_to_load = item.wms_layers or ["document", "zone_secteur", "prescription"]
            for lyr_name in wms_layers_to_load:
                uri = self._wms_uri(clean_wms_url, lyr_name, srs_code)
                layer = QgsRasterLayer(uri, f"{item.title} - {lyr_name}", "wms")
                if layer.isValid():
                    final_layer = self._apply_crs_and_filters(layer, item, target_crs=target_crs, territory_filter=territory_filter)
                    self._add_layer_safely(final_layer)
                    added_count += 1

            if added_count > 0:
                if self._has_territory(territory_filter):
                    self._create_and_add_wms_mask(item, territory_filter)
                return True, f"{added_count} couche(s) WMS GPU ajoutée(s) avec succès."
            return False, "Impossible de charger les couches WMS GPU."

        for lyr_name in item.wfs_layers:
            sub_item = DataItem(
                item_id=f"{item.id}_{lyr_name}",
                title=f"{item.title} - {lyr_name}",
                source=item.source,
                data_type="wfs",
                territory=item.territory,
                scale=item.scale,
                crs=item.crs,
                date=item.date,
                url=clean_wfs_url,
                service_type="WFS",
                extra={
                    'layer_name': lyr_name,
                    'wfs_url': clean_wfs_url,
                    'code_insee': item.extra.get('code_insee')
                }
            )
            # Implémentation interne : ne réinitialise pas created_layers (toutes les sous-couches sont retournées)
            try:
                success, _ = self._import_item_impl(sub_item, target_crs=target_crs, territory_filter=territory_filter, progress_callback=progress_callback)
            except Exception as sub_err:
                _log(f"Sous-couche GPU '{lyr_name}' non importée : {sub_err}", Qgis.MessageLevel.Warning)
                success = False
            if success:
                added_count += 1

        if added_count > 0:
            return True, f"{added_count} couche(s) vectorielle(s) WFS GPU ajoutée(s) avec succès."
        return False, "Échec de chargement des couches vectorielles GPU."
