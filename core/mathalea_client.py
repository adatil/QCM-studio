# SPDX-License-Identifier: AGPL-3.0-or-later
"""Client local pour le référentiel et l'export AMC de MathALÉA (CoopMaths).

- Catalogue indexé localement dans ``<cache>/mathalea_catalog.json`` (téléchargé à la demande
  depuis le référentiel live ``coopmaths.fr/alea/`` ``referentiel2022FR``, avec repli sur
  ``allExercice.json`` de la forge).
- Recherche et filtrage 100 % locaux, sans requête réseau.
- Génération à la demande du LaTeX AMC via Playwright (``coopmaths.fr/alea/?...&v=amc``).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from core.paths import user_cache_dir

__all__ = [
    "ALEA_BASE_URL",
    "ALL_EXERCICES_URL",
    "LEVELS_THEMES_URL",
    "LEVEL_ORDER",
    "MATHALEA_LEVEL_LABELS",
    "MATHALEA_TO_BANK_LEVEL",
    "SUPPORTED_AMC_TYPES",
    "fetch_amc_latex",
    "is_allowed_request_url",
    "load_catalog",
    "mathalea_catalog_path",
    "parse_referentiel",
    "refresh_catalog",
    "search_catalog",
]

ALL_EXERCICES_URL = (
    "https://forge.apps.education.fr/coopmaths/mathalea/-/raw/main/src/json/allExercice.json"
)
LEVELS_THEMES_URL = (
    "https://forge.apps.education.fr/coopmaths/mathalea/-/raw/main/src/json/levelsThemesList.json"
)
ALEA_BASE_URL = "https://coopmaths.fr/alea/"
SUPPORTED_AMC_TYPES = frozenset({"qcmMono", "qcmMult", "AMCNum", "AMCOpen"})

MATHALEA_LEVEL_LABELS: dict[str, str] = {
    "2e": "Seconde",
    "1e": "Première",
    "Terminale": "Terminale",
    "3e": "Troisième",
    "4e": "Quatrième",
    "5e": "Cinquième",
    "6e": "Sixième",
    "CAN": "Course aux nombres",
    "BP2": "Bac Pro 2nde",
    "BP1": "Bac Pro 1ère",
    "techno1": "1ère Techno",
    "cm2": "CM2",
    "cm1": "CM1",
    "c3": "Cycle 3 (CM1-CM2-6e)",
    "TeSciA": "TeSciA",
    "Égalité filles-garçons": "Égalité filles-garçons",
    "Ex": "Examens / Annales",
    "HP": "Hors programme",
    "PE": "CRPE / Prof. des écoles",
    "EN": "Enigmes",
}

LEVEL_ORDER: tuple[str, ...] = (
    "2e",
    "1e",
    "Terminale",
    "3e",
    "4e",
    "5e",
    "6e",
    "CAN",
    "BP2",
    "BP1",
    "techno1",
    "cm2",
    "cm1",
    "c3",
)

MATHALEA_TO_BANK_LEVEL: dict[str, str] = {
    "cm1": "6eme",
    "cm2": "6eme",
    "c3": "6eme",
    "6e": "6eme",
    "5e": "5eme",
    "4e": "4eme",
    "3e": "3eme",
    "2e": "2nde",
    "BP2": "2nde",
    "CAN": "2nde",
    "1e": "1ere",
    "BP1": "1ere",
    "techno1": "1ere",
    "Terminale": "Terminale",
}

_UUID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_REF_RE = re.compile(r"^[A-Za-z0-9_.-]{1,60}$")
_SEED_RE = re.compile(r"^[A-Za-z0-9_-]{0,32}$")
_MAIN_JS_RE = re.compile(r"assets/main-[A-Za-z0-9_-]+\.js")
_REF_JS_RE = re.compile(r"assets/(?:json/)?referentiel2022FR-[A-Za-z0-9_-]+\.js")
_JS_ESCAPE_RE = re.compile(r"\\x[0-9a-fA-F]{2}|\\[\\`$]")
_CATALOG_FILENAME = "mathalea_catalog.json"
_ALLOWED_HOST = "coopmaths.fr"
_LOCAL_SCHEMES = frozenset({"data", "blob", "about"})
_POLL_MS = 250


def mathalea_catalog_path() -> Path:
    """Emplacement du cache local du catalogue MathALÉA."""
    return user_cache_dir() / _CATALOG_FILENAME


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    fd, tmp_name = tempfile.mkstemp(prefix=".mathalea.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(raw)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _decode_referentiel_js(js_text: str) -> dict[str, Any]:
    """Extrait et décode le JSON embarqué dans ``referentiel2022FR-*.js``."""
    marker = "JSON.parse(`"
    start = js_text.find(marker)
    if start < 0:
        raise ValueError("Format referentiel2022FR inattendu (JSON.parse(` absent).")
    start += len(marker)
    end = js_text.rfind("`);")
    if end <= start:
        raise ValueError("Format referentiel2022FR inattendu (fin `); absente).")
    body = js_text[start:end]

    def _unescape(m: re.Match[str]) -> str:
        s = m.group(0)
        if s.startswith(r"\x"):
            return chr(int(s[2:], 16))
        return s[1]

    raw_json = _JS_ESCAPE_RE.sub(_unescape, body)
    data = json.loads(raw_json)
    if not isinstance(data, dict):
        raise ValueError("Le référentiel MathALÉA n'est pas un objet JSON.")
    return data


def _discover_referentiel_url(client: httpx.Client) -> str | None:
    """Découvre l'URL du chunk ``referentiel2022FR-*.js`` depuis ``coopmaths.fr/alea/``."""
    r_html = client.get(ALEA_BASE_URL)
    if r_html.status_code != 200:
        return None
    m_main = _MAIN_JS_RE.search(r_html.text)
    if not m_main:
        return None
    r_main = client.get(ALEA_BASE_URL + m_main.group(0))
    if r_main.status_code != 200:
        return None
    m_ref = _REF_JS_RE.search(r_main.text)
    if not m_ref:
        return None
    return ALEA_BASE_URL + m_ref.group(0)


def _resolve_theme(path_parts: tuple[str, ...], level_code: str, themes_meta: dict[str, Any]) -> tuple[str, str]:
    candidates = list(reversed(path_parts[:-1])) if len(path_parts) >= 2 else [level_code]
    for code in candidates:
        info = themes_meta.get(code)
        if isinstance(info, dict) and info.get("titre"):
            return code, str(info["titre"]).strip()
    fallback = path_parts[-2] if len(path_parts) >= 2 else (path_parts[0] if path_parts else level_code)
    return fallback, fallback


def parse_referentiel(
    data: dict[str, Any],
    themes_meta: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Transforme ``referentiel2022FR`` ou ``allExercice.json`` en liste plate normalisée."""
    themes_meta = themes_meta or {}
    exercises: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    def _walk(node: Any, level_code: str, path_parts: tuple[str, ...]) -> None:
        if not isinstance(node, dict):
            return
        if "uuid" in node and "titre" in node:
            uuid_val = str(node.get("uuid") or "").strip()
            ref_val = str(
                node.get("id") or node.get("ref") or (path_parts[-1] if path_parts else "")
            ).strip()
            titre_val = str(node.get("titre") or ref_val).strip()
            if not uuid_val or not ref_val:
                return
            key = (level_code, uuid_val, ref_val)
            if key in seen:
                return
            seen.add(key)

            theme_code, theme_label = _resolve_theme(path_parts, level_code, themes_meta)

            features = node.get("features")
            if isinstance(features, dict):
                amc_feat = features.get("amc") if isinstance(features.get("amc"), dict) else {}
                qcm_feat = features.get("qcm") if isinstance(features.get("qcm"), dict) else {}
                pas_uniq = features.get("pasUniquementQcm") if isinstance(features.get("pasUniquementQcm"), dict) else {}
                alea_feat = features.get("aleatoire") if isinstance(features.get("aleatoire"), dict) else {}
                amc_active = bool(amc_feat.get("isActive"))
                qcm_active = bool(qcm_feat.get("isActive"))
                qcm_mode_s3 = bool(qcm_active and pas_uniq.get("isActive"))
                aleatoire = bool(alea_feat.get("isActive", True))
                amc_type = str(amc_feat.get("type") or ("qcmMono" if qcm_active else "")).strip()
                amc = amc_active or qcm_active
                supported = bool((amc_active and amc_type in SUPPORTED_AMC_TYPES) or qcm_active)
            else:
                tags = node.get("tags") if isinstance(node.get("tags"), dict) else {}
                amc = bool(tags.get("amc"))
                qcm_mode_s3 = False
                aleatoire = True
                amc_type = str(tags.get("amcType") or "").strip()
                supported = bool(amc and amc_type in SUPPORTED_AMC_TYPES)

            exercises.append(
                {
                    "uuid": uuid_val,
                    "ref": ref_val,
                    "titre": titre_val,
                    "url": str(node.get("url") or "").strip(),
                    "level_code": level_code,
                    "level_label": MATHALEA_LEVEL_LABELS.get(level_code, level_code),
                    "bank_level": MATHALEA_TO_BANK_LEVEL.get(level_code, "2nde"),
                    "theme_code": theme_code,
                    "theme_label": theme_label,
                    "amc": amc,
                    "amc_type": amc_type,
                    "qcm_mode_s3": qcm_mode_s3,
                    "aleatoire": aleatoire,
                    "supported": supported,
                }
            )
            return

        for k, v in node.items():
            if isinstance(v, dict):
                _walk(v, level_code, path_parts + (str(k),))

    for top_key, subtree in (data or {}).items():
        if isinstance(subtree, dict):
            _walk(subtree, str(top_key), ())

    exercises.sort(key=lambda e: (e["level_code"], e["ref"]))
    return exercises


def refresh_catalog(
    cache_path: Path | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Télécharge le référentiel CoopMaths (live 2026 ou repli forge) et l'enregistre en cache."""
    target = Path(cache_path) if cache_path is not None else mathalea_catalog_path()
    with httpx.Client(timeout=20.0, follow_redirects=True, transport=transport) as client:
        all_ex: dict[str, Any] | None = None
        try:
            ref_url = _discover_referentiel_url(client)
            if ref_url:
                r_ref = client.get(ref_url)
                if r_ref.status_code == 200:
                    all_ex = _decode_referentiel_js(r_ref.text)
        except (httpx.HTTPError, ValueError):
            all_ex = None

        if all_ex is None:
            r_ex = client.get(ALL_EXERCICES_URL)
            r_ex.raise_for_status()
            all_ex = r_ex.json()

        themes_meta: dict[str, Any] = {}
        try:
            r_th = client.get(LEVELS_THEMES_URL)
            if r_th.status_code == 200:
                loaded = r_th.json()
                themes_meta = loaded if isinstance(loaded, dict) else {}
        except (httpx.HTTPError, ValueError):
            themes_meta = {}

    exercises = parse_referentiel(all_ex, themes_meta)
    payload: dict[str, Any] = {
        "updated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "count": len(exercises),
        "amc_supported_count": sum(1 for e in exercises if e["supported"]),
        "exercises": exercises,
    }
    _atomic_write_json(target, payload)
    return payload


def load_catalog(cache_path: Path | None = None) -> dict[str, Any] | None:
    """Charge le catalogue local MathALÉA s'il existe et est valide."""
    target = Path(cache_path) if cache_path is not None else mathalea_catalog_path()
    if not target.is_file():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("exercises"), list):
        return None
    return data


def _level_sort_key(item: tuple[str, str]) -> tuple[int, str]:
    code = item[0]
    try:
        return (LEVEL_ORDER.index(code), code)
    except ValueError:
        return (len(LEVEL_ORDER), code)


def search_catalog(
    catalog: dict[str, Any],
    *,
    level: str = "",
    theme: str = "",
    text: str = "",
    amc_only: bool = True,
    amc_type: str = "",
    limit: int = 100,
) -> dict[str, Any]:
    """Filtre localement les exercices du catalogue MathALÉA."""
    all_items: list[dict[str, Any]] = list(catalog.get("exercises") or [])
    base_pool = [e for e in all_items if e.get("supported")] if amc_only else all_items

    levels_seen: dict[str, str] = {}
    types_seen: set[str] = set()
    for e in base_pool:
        lc = str(e.get("level_code") or "")
        if lc and lc not in levels_seen:
            levels_seen[lc] = str(e.get("level_label") or lc)
        at = str(e.get("amc_type") or "")
        if at:
            types_seen.add(at)

    lvl_pool = [e for e in base_pool if not level or e.get("level_code") == level]
    themes_seen: dict[str, str] = {}
    for e in lvl_pool:
        tc = str(e.get("theme_code") or "")
        if tc and tc not in themes_seen:
            themes_seen[tc] = str(e.get("theme_label") or tc)

    needle = text.strip().casefold()
    filtered: list[dict[str, Any]] = []
    for e in lvl_pool:
        if theme and e.get("theme_code") != theme:
            continue
        if amc_type and e.get("amc_type") != amc_type:
            continue
        if needle:
            hay = f"{e.get('ref', '')} {e.get('titre', '')} {e.get('theme_label', '')}".casefold()
            if needle not in hay:
                continue
        filtered.append(e)

    safe_limit = max(1, min(int(limit or 100), 500))
    return {
        "loaded": True,
        "updated_at": catalog.get("updated_at", ""),
        "total": len(filtered),
        "exercises": filtered[:safe_limit],
        "levels": [
            {"code": k, "label": v}
            for k, v in sorted(levels_seen.items(), key=_level_sort_key)
        ],
        "themes": [
            {"code": k, "label": v}
            for k, v in sorted(themes_seen.items(), key=lambda kv: (kv[1].casefold(), kv[0]))
        ],
        "amc_types": sorted(types_seen),
    }


def _find_browser_executable() -> str | None:
    for name in ("google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    for path in ("/usr/bin/google-chrome", "/usr/bin/chromium", "/snap/bin/chromium"):
        if os.path.isfile(path):
            return path
    return None


def is_allowed_request_url(url: str) -> bool:
    """Vrai si le navigateur headless peut charger ``url`` (``coopmaths.fr`` et ressources locales)."""
    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return False
    if parts.scheme in _LOCAL_SCHEMES:
        return True
    if parts.scheme != "https":
        return False
    host = (parts.hostname or "").lower().rstrip(".")
    return host == _ALLOWED_HOST or host.endswith("." + _ALLOWED_HOST)


def _launch_browser(playwright: Any) -> Any:
    """Lance Chromium (binaire système si présent, sinon repli sur le Chromium de Playwright)."""
    exe = _find_browser_executable()
    if exe:
        try:
            return playwright.chromium.launch(headless=True, executable_path=exe)
        except Exception:  # noqa: BLE001 - binaire système incompatible : repli Playwright
            pass
    return playwright.chromium.launch(headless=True)


class _Cancelled(Exception):
    """Interruption demandée par l'appelant (tâche annulée)."""


def fetch_amc_latex(
    uuid: str,
    ref: str,
    *,
    count: int = 3,
    seed: str = "",
    qcm_mode_s3: bool = False,
    timeout_ms: int = 30000,
    is_cancelled: Callable[[], bool] | None = None,
) -> str:
    """Récupère le code LaTeX AMC généré par MathALÉA pour un exercice donné (Playwright).

    Seules les requêtes vers ``coopmaths.fr`` sont autorisées (analytics et domaines tiers bloqués).
    ``is_cancelled`` est interrogé périodiquement : s'il renvoie vrai, le navigateur est fermé et
    ``RuntimeError("Import annulé.")`` est levée.
    """
    clean_uuid = str(uuid or "").strip()
    clean_ref = str(ref or "").strip()
    if not _UUID_RE.fullmatch(clean_uuid):
        raise ValueError("UUID MathALÉA invalide.")
    if not _REF_RE.fullmatch(clean_ref):
        raise ValueError("Référence d'exercice MathALÉA invalide.")
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 20:
        raise ValueError("Le nombre de variantes doit être compris entre 1 et 20.")
    clean_seed = str(seed or "").strip()
    if clean_seed and not _SEED_RE.fullmatch(clean_seed):
        raise ValueError("Graine aléatoire invalide.")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(
            "Playwright n'est pas installé dans l'environnement Python. "
            "Utilisez le collage de fichier .tex hors-ligne."
        ) from exc

    url = f"{ALEA_BASE_URL}?uuid={clean_uuid}&id={clean_ref}&n={count}&v=amc"
    if qcm_mode_s3:
        url += "&s3=true"
    if clean_seed:
        url += f"&alea={clean_seed}"

    def _check_cancel() -> None:
        if is_cancelled is not None and is_cancelled():
            raise _Cancelled()

    def _route(route: Any) -> None:
        if is_allowed_request_url(route.request.url):
            route.continue_()
        else:
            route.abort()

    ready_js = """() => Array.from(document.querySelectorAll('pre, code, textarea'))
        .some(e => (e.value || e.textContent || '').includes('\\\\element{'))"""

    try:
        _check_cancel()
        with sync_playwright() as p:
            browser = _launch_browser(p)
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                page.route("**/*", _route)
                _check_cancel()
                page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                # Attente par tranches courtes pour réagir vite à une annulation.
                deadline = time.monotonic() + timeout_ms / 1000
                while True:
                    _check_cancel()
                    if page.evaluate(ready_js):
                        break
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"délai de {timeout_ms} ms dépassé")
                    page.wait_for_timeout(_POLL_MS)
                tex = page.evaluate(
                    """() => {
                        const els = Array.from(document.querySelectorAll('pre, code, textarea'));
                        const matches = els
                            .map(e => (e.value || e.textContent || ''))
                            .filter(s => s.includes('\\\\element{'))
                            .sort((a, b) => b.length - a.length);
                        return matches[0] || '';
                    }"""
                )
            finally:
                browser.close()
    except _Cancelled as exc:
        raise RuntimeError("Import annulé.") from exc
    except Exception as exc:
        raise RuntimeError(
            f"Impossible de récupérer l'exercice {clean_ref} sur MathALÉA : {exc}"
        ) from exc

    if not tex or r"\element{" not in tex:
        raise RuntimeError(
            f"Aucun bloc \\element{{...}} généré par MathALÉA pour {clean_ref}."
        )
    return str(tex)
