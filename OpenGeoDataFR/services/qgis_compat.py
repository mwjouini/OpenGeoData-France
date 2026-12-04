# -*- coding: utf-8 -*-
"""
Helpers de compatibilité QGIS 3.22+ (PyQt5) / QGIS 4.x (PyQt6).

- Qgis.GeometryType (QGIS >= 3.30) remplace QgsWkbTypes.GeometryType (supprimé en QGIS 4).
- Sous PyQt6 les enums ne sont plus comparables à des entiers : on passe par le nom
  de l'enum ou par une comparaison explicite avec les membres connus.
"""

try:
    from qgis.core import Qgis, QgsWkbTypes
except ImportError:  # exécution hors QGIS (tests, lint)
    Qgis = None
    QgsWkbTypes = None


_NAME_MAP = {
    'point': 'point',
    'pointgeometry': 'point',
    'line': 'line',
    'linegeometry': 'line',
    'polygon': 'polygon',
    'polygongeometry': 'polygon',
    'unknown': 'none',
    'unknowngeometry': 'none',
    'null': 'none',
    'nullgeometry': 'none',
}

_INT_MAP = {0: 'point', 1: 'line', 2: 'polygon'}


def _enum_members():
    """Retourne [(membre_enum, nom_normalisé)] pour la version de QGIS courante."""
    members = []
    if Qgis is not None and hasattr(Qgis, 'GeometryType'):
        gt = Qgis.GeometryType
        for attr, norm in (('Point', 'point'), ('Line', 'line'), ('Polygon', 'polygon'),
                           ('Unknown', 'none'), ('Null', 'none')):
            if hasattr(gt, attr):
                members.append((getattr(gt, attr), norm))
    if QgsWkbTypes is not None:
        holder = getattr(QgsWkbTypes, 'GeometryType', QgsWkbTypes)
        for attr, norm in (('PointGeometry', 'point'), ('LineGeometry', 'line'),
                           ('PolygonGeometry', 'polygon'), ('UnknownGeometry', 'none'),
                           ('NullGeometry', 'none')):
            val = getattr(holder, attr, None)
            if val is None:
                val = getattr(QgsWkbTypes, attr, None)
            if val is not None:
                members.append((val, norm))
    return members


def geometry_type_value_name(value):
    """Convertit une valeur d'enum de type de géométrie en 'point' | 'line' | 'polygon' | 'none'."""
    if value is None:
        return 'none'
    name = getattr(value, 'name', None)
    if isinstance(name, str):
        return _NAME_MAP.get(name.lower(), 'none')
    for member, norm in _enum_members():
        try:
            if value == member:
                return norm
        except Exception:  # nosec B112 - comparaison d'enums hétérogènes
            continue
    try:
        return _INT_MAP.get(int(value), 'none')
    except (TypeError, ValueError):
        return 'none'


def geometry_type_name(layer_or_geometry):
    """
    Type de géométrie d'une couche vectorielle (geometryType()) ou d'une QgsGeometry (type()) :
    'point' | 'line' | 'polygon' | 'none'.
    """
    if layer_or_geometry is None:
        return 'none'
    getter = getattr(layer_or_geometry, 'geometryType', None)
    if getter is None:
        getter = getattr(layer_or_geometry, 'type', None)
    if getter is None:
        return 'none'
    try:
        return geometry_type_value_name(getter())
    except Exception:
        return 'none'


def sublayer_separator():
    """Séparateur des descriptions de sous-couches renvoyées par QgsDataProvider.subLayers()."""
    try:
        from qgis.core import QgsDataProvider
        sep = QgsDataProvider.sublayerSeparator()
        if sep:
            return sep
    except Exception:  # nosec B110 - repli sur la valeur historique
        pass
    return '!!::!!'
