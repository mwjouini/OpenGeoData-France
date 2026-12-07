# -*- coding: utf-8 -*-
"""
Résolution partagée des territoires (communes, EPCI, départements) via geo.api.gouv.fr.

Remplace les trois copies divergentes de ``_search_communes`` des clients BAN, Cadastre et GPU.
Ne fabrique jamais de commune fictive : en cas d'échec, la liste retournée est vide.
"""

import json
import re
import urllib.parse

from ..utils.ssl_helper import fetch_url_bytes

try:
    from qgis.core import QgsMessageLog, Qgis
    _HAS_QGIS = True
except ImportError:  # exécution hors QGIS (tests unitaires)
    _HAS_QGIS = False

GEO_API = "https://geo.api.gouv.fr"
FIELDS = "nom,code,codeDepartement,codeEpci,codesPostaux,population"

# Code INSEE commune : 5 caractères, Corse incluse (2A/2B)
INSEE_RE = re.compile(r"^(?:\d{5}|2[AB]\d{3})$", re.IGNORECASE)
POSTAL_RE = re.compile(r"^\d{5}$")
SIREN_RE = re.compile(r"^\d{9}$")
DEP_RE = re.compile(r"^(?:\d{2}|2[AB]|97\d)$", re.IGNORECASE)


def log_warning(message):
    if _HAS_QGIS:
        QgsMessageLog.logMessage(message, "OpenGeoData France", Qgis.Warning)


def _get_json(path, params=None, timeout_ms=4000):
    url = f"{GEO_API}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        payload = fetch_url_bytes(url, timeout_ms=timeout_ms)
    except Exception as err:  # noqa: BLE001
        # Une seule nouvelle tentative sur erreur transitoire (délai, réseau) ; pas sur 404
        if "404" in str(err) or "not found" in str(err).lower():
            raise
        payload = fetch_url_bytes(url, timeout_ms=timeout_ms * 2)
    return json.loads(payload.decode("utf-8"))


def _as_list(data):
    if isinstance(data, dict):
        return [data]
    return data if isinstance(data, list) else []


def is_insee(code):
    return bool(code) and bool(INSEE_RE.match(code.strip()))


def commune_by_code(code, timeout_ms=4000):
    """Commune par code INSEE, avec repli sur le code postal (un CP peut couvrir plusieurs communes)."""
    code = code.strip().upper()
    if is_insee(code):
        try:
            return _as_list(_get_json(f"/communes/{code}", {"fields": FIELDS}, timeout_ms))
        except Exception:  # noqa: BLE001 - 404 attendu si c'est un code postal
            pass
    if POSTAL_RE.match(code):
        try:
            return _as_list(_get_json("/communes", {"codePostal": code, "fields": FIELDS}, timeout_ms))
        except Exception as err:  # noqa: BLE001
            log_warning(f"geo.api : code {code} introuvable ({err})")
    return []


def resolve_communes(query, timeout_ms=4000, max_communes=20, name_limit=4):
    """
    Interprète une requête territoriale et retourne une liste de communes (dicts geo.api).

    Formats acceptés : ``com:38185``, ``38185`` (INSEE ou CP), ``epci:200040715``,
    ``dep:38``, ``38``, ``2A``, listes séparées par des virgules, ou un nom de commune.
    """
    if not query or not query.strip():
        return []
    q = query.strip()

    if "," in q:
        results, seen = [], set()
        for part in [p.strip() for p in q.split(",") if p.strip()][:25]:
            for com in resolve_communes(part, timeout_ms, max_communes, 1):
                if com.get("code") not in seen:
                    seen.add(com.get("code"))
                    results.append(com)
        return results[:max_communes * 2]

    low = q.lower()
    if low.startswith("reg:"):
        return []  # trop large pour une énumération de communes

    if low.startswith("epci:") or SIREN_RE.match(q):
        epci = q.split(":", 1)[-1].strip()
        if not SIREN_RE.match(epci):
            return []
        try:
            return _as_list(_get_json("/communes", {"codeEpci": epci, "fields": FIELDS}, timeout_ms))[:max_communes]
        except Exception as err:  # noqa: BLE001
            log_warning(f"geo.api : EPCI {epci} introuvable ({err})")
            return []

    if low.startswith("dep:") or DEP_RE.match(q):
        dep = q.split(":", 1)[-1].strip().upper()
        if not DEP_RE.match(dep):
            return []
        try:
            communes = _as_list(_get_json(f"/departements/{dep}/communes", {"fields": FIELDS}, timeout_ms))
            communes.sort(key=lambda c: c.get("population") or 0, reverse=True)
            return communes[:max_communes]
        except Exception as err:  # noqa: BLE001
            log_warning(f"geo.api : département {dep} introuvable ({err})")
            return []

    clean = q[4:].strip() if low.startswith("com:") else q
    if is_insee(clean) or POSTAL_RE.match(clean):
        return commune_by_code(clean, timeout_ms)

    if len(clean) < 2:
        return []
    try:
        return _as_list(_get_json(
            "/communes",
            {"nom": clean, "fields": FIELDS, "boost": "population", "limit": name_limit},
            timeout_ms,
        ))
    except Exception as err:  # noqa: BLE001
        log_warning(f"geo.api : recherche de commune « {clean} » impossible ({err})")
        return []
