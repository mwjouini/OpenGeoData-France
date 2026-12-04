# -*- coding: utf-8 -*-
"""
Client API pour le Géoportail de l'urbanisme (GPU).
Gère la recherche de documents d'urbanisme (PLU, PLUi, SCOT, CC, SUP) et l'accès aux flux WMS/WFS de la GéoPlateforme.
"""

import json
import urllib.parse
import re
from ..models import UrbanDocItem
from ..utils.ssl_helper import fetch_url_bytes
from .geo_resolver import resolve_communes, log_warning


class GPUClient:
    """Client API et services WMS/WFS du Géoportail de l'urbanisme (GPU)."""

    GPU_API_BASE = "https://www.geoportail-urbanisme.gouv.fr/api"
    GEO_API_URL = "https://geo.api.gouv.fr/communes"
    
    WMS_URL = "https://data.geopf.fr/wms-v/ows"
    WFS_URL = "https://data.geopf.fr/wfs/ows"

    def __init__(self, timeout=4):
        self.timeout = timeout

    def search(self, query):
        if not query or not query.strip():
            return []

        results = []
        clean_query = self._clean_query(query)
        q_lower = query.lower()

        # Cas 1: Couche globale "document" GPU
        if 'document' in q_lower or 'carte' in q_lower or 'emprise' in q_lower:
            results.append(UrbanDocItem(
                item_id="gpu_document_layer",
                title="Carte nationale des documents d'urbanisme (GPU)",
                doc_type="Document",
                territory="France",
                scale="france",
                crs="EPSG:3857",
                date="2025",
                url=self.WMS_URL,
                service_type="WMS",
                wms_layers=["document"],
                wfs_layers=["wfs_du:document"],
                extra={'date': '2025'}
            ))

        # Cas 2: Recherche par commune / CP / INSEE
        communes = self._search_communes(clean_query)

        partitions = self._get_partitions([c.get('code') for c in communes if c.get('code')])

        for commune in communes:
            code_insee = commune.get('code')
            nom_commune = commune.get('nom')

            if not code_insee:
                continue

            doc_info = partitions.get(code_insee)

            if doc_info:
                partition = doc_info['partition']
                idurba = doc_info.get('idurba') or ''
                # idurba ex. "200040715_PLUI_20260915" -> type PLUI, date d'approbation
                parts = idurba.split('_')
                du_type = parts[1] if len(parts) >= 3 else ('PLUi' if len(partition) > 8 else 'PLU')
                doc_date = parts[2] if len(parts) >= 3 else ''
                results.append(UrbanDocItem(
                    item_id=f"gpu_doc_{code_insee}",
                    title=f"Document d'urbanisme {du_type} - {nom_commune} ({code_insee})",
                    doc_type=du_type,
                    territory=f"{nom_commune} ({code_insee})",
                    scale="commune",
                    crs="EPSG:3857",
                    date=doc_date,
                    url=self.WMS_URL,
                    service_type="WMS",
                    wms_layers=["document", "zone_secteur", "prescription"],
                    wfs_layers=["wfs_du:zone_urba", "wfs_du:prescription_surf", "wfs_du:prescription_lin", "wfs_du:prescription_pct"],
                    cql_filter=f"partition='{partition}'",
                    extra={
                        'code_insee': code_insee,
                        'du_type': du_type,
                        'partition': partition,
                        'idurba': idurba,
                        'date': doc_date,
                        'wms_url': self.WMS_URL,
                        'wfs_url': self.WFS_URL
                    }
                ))
            else:
                # Pas de document publié sur le GPU (RNU ou document non versé) : flux WMS seul
                results.append(UrbanDocItem(
                    item_id=f"gpu_doc_def_{code_insee}",
                    title=f"Urbanisme (aucun document publié sur le GPU) - {nom_commune} ({code_insee})",
                    doc_type="RNU/inconnu",
                    territory=f"{nom_commune} ({code_insee})",
                    scale="commune",
                    crs="EPSG:3857",
                    date="",
                    url=self.WMS_URL,
                    service_type="WMS",
                    wms_layers=["document", "zone_secteur", "prescription"],
                    wfs_layers=[],
                    cql_filter="",
                    extra={
                        'code_insee': code_insee,
                        'wms_url': self.WMS_URL,
                        'wfs_url': self.WFS_URL
                    }
                ))

        return results

    def _clean_query(self, query):
        q = query.lower()
        if ',' in q or 'epci:' in q or 'dep:' in q or 'reg:' in q:
            return query.strip()
        q = re.sub(r'\b(gpu|plu|plui|scot|urbanisme|pos|cc|sup|zonage|zone)\b', '', q, flags=re.IGNORECASE)
        return q.strip() or query.strip()

    def _search_communes(self, query_text):
        return resolve_communes(query_text, timeout_ms=self.timeout * 1000)

    def _get_partitions(self, codes_insee):
        """Partition GPU (DU_<insee> ou DU_<siren EPCI> pour un PLUi) de chaque commune, en une requête WFS."""
        codes = [c for c in codes_insee if c and re.fullmatch(r'(?:\d{5}|2[AB]\d{3})', c)]
        if not codes:
            return {}
        params = {
            'SERVICE': 'WFS', 'VERSION': '2.0.0', 'REQUEST': 'GetFeature',
            'TYPENAMES': 'wfs_du:doc_urba_com', 'outputFormat': 'application/json',
            'propertyName': 'partition,insee,idurba', 'COUNT': '500',
            'CQL_FILTER': "insee IN (" + ",".join(f"'{c}'" for c in codes) + ")",
        }
        url = f"{self.WFS_URL}?{urllib.parse.urlencode(params)}"
        try:
            data = json.loads(fetch_url_bytes(url, timeout_ms=self.timeout * 1000).decode('utf-8'))
        except Exception as e:  # noqa: BLE001
            log_warning(f"GPU : recherche des documents d'urbanisme impossible ({e})")
            return {}
        out = {}
        for feat in data.get('features', []):
            props = feat.get('properties') or {}
            if props.get('insee') and props.get('partition'):
                out[props['insee']] = props
        return out
