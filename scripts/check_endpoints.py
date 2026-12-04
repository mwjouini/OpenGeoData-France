"""
Vérifie que chaque préréglage du plugin pointe vers un service vivant.

- WMS / WFS : GetCapabilities, puis présence du nom de couche attendu.
- HTTP : la ressource répond avec un statut < 400 (lecture du premier kilo-octet seulement).

Sortie : tableau Markdown (ajouté au résumé GitHub Actions si disponible), code 1 si un service est en panne.
Usage : python scripts/check_endpoints.py [--timeout 30]
"""
import argparse
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from OpenGeoDataFR.services.preset_library import PresetLibrary  # noqa: E402

USER_AGENT = "OpenGeoDataFR-endpoint-check (+https://github.com/mwjouini/OpenGeoData-France)"
# Pages renvoyées par un pare-feu applicatif qui refuse l'IP du runner (le service reste joignable depuis la France)
WAF_MARKERS = (b"Request Rejected", b"The requested URL was rejected")
WARN = "warn"


def fetch(url, timeout, max_bytes=None):
    if urllib.parse.urlparse(url).scheme != "https":
        raise ValueError(f"URL non HTTPS refusée : {url}")
    headers = {"User-Agent": USER_AGENT}
    if max_bytes:
        headers["Range"] = f"bytes=0-{max_bytes - 1}"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:  # nosec B310 - schéma HTTPS vérifié
        return response.status, response.read(max_bytes or -1)


def capabilities_url(endpoint, service):
    sep = "&" if "?" in endpoint else "?"
    return f"{endpoint}{sep}SERVICE={service}&REQUEST=GetCapabilities"


def fetch_capabilities(endpoint, ogc, timeout, attempts=2):
    """GetCapabilities avec une nouvelle tentative : certains serveurs renvoient parfois une réponse incomplète."""
    last = None
    for _ in range(attempts):
        try:
            body = fetch(capabilities_url(endpoint, ogc), timeout)[1]
        except Exception as err:  # noqa: BLE001
            last = err
            continue
        if b"Capabilities" in body[:2000]:
            return body
        last = body
    return last


def layer_in_capabilities(body, layer):
    text = body.decode("utf-8", errors="replace")
    pattern = r"<(?:\w+:)?Name>\s*" + re.escape(layer) + r"\s*</(?:\w+:)?Name>"
    return re.search(pattern, text, re.IGNORECASE) is not None


def check_preset(preset, caps_cache, timeout):
    extra = preset.extra or {}
    service = (preset.service_type or "").upper()
    if service in ("WMS", "WFS", "GPU") and "{z}" not in preset.url:
        ogc = "WFS" if service == "WFS" else "WMS"
        endpoint = extra.get("wfs_url") or extra.get("wms_url") or preset.url
        layer = extra.get("layer_name")
        key = (endpoint, ogc)
        if key not in caps_cache:
            caps_cache[key] = fetch_capabilities(endpoint, ogc, timeout)
        caps = caps_cache[key]
        if isinstance(caps, Exception):
            return False, f"GetCapabilities {ogc} en échec : {caps}"
        if any(marker in caps[:1000] for marker in WAF_MARKERS):
            return WARN, "réponse bloquée par le pare-feu du serveur (IP du runner refusée), non comptée comme panne"
        if layer and not layer_in_capabilities(caps, layer):
            excerpt = re.sub(r"\s+", " ", caps[:160].decode("utf-8", errors="replace"))
            return False, f"couche `{layer}` absente des capacités {ogc} ({len(caps)} octets : {excerpt})"
        return True, f"{ogc} `{layer or 'service'}`"

    url = preset.url.replace("{z}", "0").replace("{x}", "0").replace("{y}", "0")
    try:
        status, _ = fetch(url, timeout, max_bytes=1024)
    except urllib.error.HTTPError as err:
        return False, f"HTTP {err.code}"
    except Exception as err:  # noqa: BLE001
        return False, str(err)
    return status < 400, f"HTTP {status}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=int, default=30)
    args = parser.parse_args()

    caps_cache = {}
    rows, failures, warnings = [], 0, 0
    for preset in PresetLibrary.get_presets():
        ok, detail = check_preset(preset, caps_cache, args.timeout)
        if ok == WARN:
            warnings += 1
            icon, label = "⚠️", "WARN"
        elif ok:
            icon, label = "✅", "OK  "
        else:
            failures += 1
            icon, label = "❌", "FAIL"
        rows.append(f"| {icon} | `{preset.id}` | {detail} |")
        print(label, preset.id, detail, flush=True)

    report = "\n".join([
        "## Contrôle des services distants",
        "",
        f"{len(rows) - failures - warnings} préréglages joignables, {failures} en échec, "
        f"{warnings} non vérifiables depuis le runner.",
        "",
        "| | Préréglage | Détail |",
        "|---|---|---|",
        *rows,
    ])
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(report + "\n")
    with open(os.path.join(ROOT, "endpoint-report.md"), "w", encoding="utf-8") as handle:
        handle.write(report + "\n")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
