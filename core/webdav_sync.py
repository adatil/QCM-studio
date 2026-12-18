# SPDX-License-Identifier: AGPL-3.0-or-later
"""Synchronisation WebDAV incrémentale de la banque de questions (Nuage / Nextcloud).

Principes :
- Seuls les fichiers de ``banque/`` (``.tex``, extraits, images) sont synchronisés.
  ``studio.db``, ``data/``, ``scans/`` et ``evaluations/`` restent strictement locaux.
- Détection incrémentale par ``ETag`` distant + empreinte ``SHA-256`` locale mémorisés dans
  un manifeste JSON (``<cache_dir>/webdav_sync.json``).
- En cas de modification simultanée locale et distante, aucun écrasement silencieux :
  la copie locale est préservée sous ``<nom>.conflit.<horodatage><ext>``.
- Aucune suppression automatique côté distant ou local (sécurité pédagogique).
"""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, unquote, urlparse

import httpx

from core.bank_levels import KNOWN_SUBJECTS, canon_subject

__all__ = [
    "ALLOWED_EXTENSIONS",
    "WebDAVError",
    "parse_filter_csv",
    "sync_bank",
    "test_connection",
    "validate_webdav_url",
]

ALLOWED_EXTENSIONS = frozenset({".tex", ".py", ".png", ".jpg", ".jpeg", ".pdf", ".svg", ".csv", ".txt", ".md"})
_DAV_NS = "DAV:"
_MAX_FILE_BYTES = 20 * 1024 * 1024  # 20 Mo max par fichier
_PROPFIND_BODY = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:"><d:prop>'
    "<d:getetag/><d:getlastmodified/><d:resourcetype/>"
    "</d:prop></d:propfind>"
)


class WebDAVError(RuntimeError):
    """Erreur de configuration ou de communication WebDAV (sans secret dans le message)."""


@dataclass(frozen=True)
class RemoteEntry:
    relpath: str
    etag: str
    is_dir: bool


def validate_webdav_url(raw: str) -> str:
    """Valide et normalise l'URL WebDAV (HTTPS obligatoire hors localhost)."""
    url = (raw or "").strip()
    if not url:
        return ""
    if len(url) > 2000 or any(ord(c) < 32 or ord(c) == 127 for c in url):
        raise WebDAVError("URL WebDAV invalide.")
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme == "http" and host in ("127.0.0.1", "localhost"):
        pass
    elif scheme != "https" or not host:
        raise WebDAVError("L'URL WebDAV doit commencer par https://.")
    return url.rstrip("/")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_filter_csv(raw: str | Sequence[str] | None, *, kind: str = "level") -> tuple[str, ...]:
    """Normalise une liste (chaîne séparée par des virgules ou séquence) de niveaux ou matières."""
    if raw is None:
        return ()
    items = raw.split(",") if isinstance(raw, str) else list(raw)
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        clean = str(item or "").strip()
        if not clean:
            continue
        norm = canon_subject(clean) if kind == "subject" else clean.lower()
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return tuple(out)


def _matches_filters(relpath: str, allowed_levels: set[str], allowed_subjects: set[str]) -> bool:
    if not allowed_levels and not allowed_subjects:
        return True
    parts = PurePosixPath(relpath).parts
    if not parts:
        return False
    first_subj = canon_subject(parts[0])
    if first_subj in KNOWN_SUBJECTS:
        level, subject = "", first_subj
    else:
        level = parts[0].strip().lower()
        subject = canon_subject(parts[1]) if len(parts) >= 2 else ""
    if allowed_levels and level not in allowed_levels:
        return False
    if allowed_subjects and subject not in allowed_subjects:
        return False
    return True


def _is_safe_relpath(relpath: str) -> bool:
    if not relpath or "\\" in relpath or any(ord(c) < 32 for c in relpath):
        return False
    parts = PurePosixPath(relpath).parts
    if not parts or parts[0] in ("/", ""):
        return False
    for part in parts:
        if part in (".", "..") or part.startswith("."):
            return False
    if ".conflit." in PurePosixPath(relpath).name:
        return False
    return PurePosixPath(relpath).suffix.lower() in ALLOWED_EXTENSIONS


def _safe_local_path(bank_root: Path, relpath: str) -> Path:
    if not _is_safe_relpath(relpath):
        raise WebDAVError(f"Chemin relatif refusé : {relpath!r}")
    root_resolved = bank_root.resolve()
    target = (root_resolved / relpath).resolve()
    if not target.is_relative_to(root_resolved):
        raise WebDAVError(f"Chemin hors banque refusé : {relpath!r}")
    return target


def _scan_local_files(bank_root: Path) -> dict[str, Path]:
    files: dict[str, Path] = {}
    if not bank_root.is_dir():
        return files
    for p in sorted(bank_root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(bank_root).as_posix()
        if _is_safe_relpath(rel):
            files[rel] = p
    return files


def _parse_propfind(xml_text: str, base_url: str) -> list[RemoteEntry]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise WebDAVError(f"Réponse XML WebDAV invalide : {exc}") from exc

    base_path = unquote(urlparse(base_url).path).rstrip("/") + "/"
    entries: list[RemoteEntry] = []

    for resp in root.findall(f"{{{_DAV_NS}}}response"):
        href_el = resp.find(f"{{{_DAV_NS}}}href")
        if href_el is None or not href_el.text:
            continue
        href_path = unquote(urlparse(href_el.text.strip()).path)
        if not href_path.startswith(base_path):
            # Certains serveurs omettent le slash final sur la racine elle-même
            if href_path.rstrip("/") == base_path.rstrip("/"):
                continue
            continue
        rel = href_path[len(base_path) :].strip("/")
        if not rel:
            continue

        is_dir = False
        etag = ""
        for propstat in resp.findall(f"{{{_DAV_NS}}}propstat"):
            status_el = propstat.find(f"{{{_DAV_NS}}}status")
            if status_el is not None and status_el.text and " 200 " not in status_el.text:
                continue
            prop = propstat.find(f"{{{_DAV_NS}}}prop")
            if prop is None:
                continue
            rt = prop.find(f"{{{_DAV_NS}}}resourcetype")
            if rt is not None and rt.find(f"{{{_DAV_NS}}}collection") is not None:
                is_dir = True
            etag_el = prop.find(f"{{{_DAV_NS}}}getetag")
            if etag_el is not None and etag_el.text:
                etag = etag_el.text.strip().strip('"')

        if is_dir:
            entries.append(RemoteEntry(relpath=rel, etag=etag, is_dir=True))
        elif _is_safe_relpath(rel):
            entries.append(RemoteEntry(relpath=rel, etag=etag, is_dir=False))
    return entries


def _remote_url(base_url: str, relpath: str) -> str:
    quoted = "/".join(quote(part, safe="") for part in PurePosixPath(relpath).parts)
    return f"{base_url.rstrip('/')}/{quoted}"


def _load_manifest(path: Path) -> dict[str, dict[str, str]]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("files"), dict):
            return {
                str(k): {"etag": str(v.get("etag", "")), "sha256": str(v.get("sha256", ""))}
                for k, v in data["files"].items()
                if isinstance(v, dict)
            }
    except (OSError, ValueError):
        pass
    return {}


def _save_manifest(path: Path, files: dict[str, dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"version": 1, "files": files}, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=".webdav_", suffix=".tmp", dir=os.fspath(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _write_bytes_atomic(target: Path, content: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".sync_", suffix=".tmp", dir=os.fspath(target.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content)
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _ensure_remote_dirs(
    client: httpx.Client,
    base_url: str,
    relpath: str,
    known_dirs: set[str],
) -> bool:
    """Crée les dossiers parents distants. Retourne ``False`` si le partage est en lecture seule (403)."""
    parent = posixpath.dirname(relpath)
    if not parent:
        return True
    acc = ""
    for part in parent.split("/"):
        acc = f"{acc}/{part}" if acc else part
        if acc in known_dirs:
            continue
        resp = client.request("MKCOL", _remote_url(base_url, acc))
        if resp.status_code == 403:
            return False
        if resp.status_code not in (200, 201, 204, 405, 301):
            raise WebDAVError(f"Impossible de créer le dossier distant {acc} (HTTP {resp.status_code}).")
        known_dirs.add(acc)
    return True


def _client_kwargs(username: str, password: str, transport: httpx.BaseTransport | None) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "timeout": 20.0,
        "follow_redirects": False,
        "headers": {"User-Agent": "QCM-Studio-WebDAV/1.0"},
    }
    if username or password:
        kwargs["auth"] = (username, password)
    if transport is not None:
        kwargs["transport"] = transport
    return kwargs


def test_connection(
    url: str,
    username: str,
    password: str,
    *,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Vérifie l'accès WebDAV (``PROPFIND Depth: 0``) sans modifier aucun fichier."""
    try:
        clean_url = validate_webdav_url(url)
    except WebDAVError as exc:
        return {"ok": False, "error": str(exc)}
    if not clean_url:
        return {"ok": False, "error": "URL WebDAV manquante."}

    try:
        with httpx.Client(**_client_kwargs(username, password, transport)) as client:
            resp = client.request(
                "PROPFIND",
                clean_url,
                headers={"Depth": "0", "Content-Type": "application/xml; charset=utf-8"},
                content=_PROPFIND_BODY,
            )
    except httpx.HTTPError as exc:
        return {"ok": False, "error": f"Connexion WebDAV impossible : {exc.__class__.__name__}."}

    if resp.status_code in (200, 207):
        return {"ok": True, "status": resp.status_code, "message": "Connexion WebDAV réussie."}
    if resp.status_code in (401, 403):
        return {"ok": False, "status": resp.status_code, "error": "Identifiant ou mot de passe d'application refusé."}
    if resp.status_code == 404:
        return {"ok": False, "status": 404, "error": "Dossier WebDAV introuvable (404) : vérifiez l'URL."}
    return {"ok": False, "status": resp.status_code, "error": f"Réponse WebDAV inattendue (HTTP {resp.status_code})."}


def sync_bank(
    bank_dir: Path,
    url: str,
    username: str,
    password: str,
    *,
    manifest_path: Path,
    include_levels: Sequence[str] | str | None = None,
    include_subjects: Sequence[str] | str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Synchronisation bidirectionnelle incrémentale de ``bank_dir`` avec le dossier WebDAV."""
    clean_url = validate_webdav_url(url)
    if not clean_url:
        raise WebDAVError("URL WebDAV manquante.")

    bank_root = Path(bank_dir).resolve()
    bank_root.mkdir(parents=True, exist_ok=True)
    manifest = _load_manifest(manifest_path)

    pulled: list[str] = []
    pushed: list[str] = []
    skipped_push: list[str] = []
    conflicts: list[dict[str, str]] = []
    unchanged = 0
    filtered_out = 0
    read_only = False

    allowed_levels = set(parse_filter_csv(include_levels, kind="level"))
    allowed_subjects = set(parse_filter_csv(include_subjects, kind="subject"))

    with httpx.Client(**_client_kwargs(username, password, transport)) as client:
        prop_resp = client.request(
            "PROPFIND",
            clean_url,
            headers={"Depth": "infinity", "Content-Type": "application/xml; charset=utf-8"},
            content=_PROPFIND_BODY,
        )
        if prop_resp.status_code in (401, 403):
            raise WebDAVError("Authentification WebDAV refusée (vérifiez identifiant / mot de passe d'application).")
        if prop_resp.status_code not in (200, 207):
            raise WebDAVError(f"Échec du listing WebDAV (HTTP {prop_resp.status_code}).")

        remote_entries = _parse_propfind(prop_resp.text, clean_url)
        known_dirs = {e.relpath for e in remote_entries if e.is_dir}
        remote_files = {e.relpath: e for e in remote_entries if not e.is_dir}
        local_files = _scan_local_files(bank_root)

        all_rels = sorted(set(remote_files) | set(local_files))
        next_manifest: dict[str, dict[str, str]] = {}

        for rel in all_rels:
            if not _matches_filters(rel, allowed_levels, allowed_subjects):
                if rel in manifest:
                    next_manifest[rel] = manifest[rel]
                filtered_out += 1
                continue
            rem = remote_files.get(rel)
            loc = local_files.get(rel)
            prev = manifest.get(rel, {})
            prev_etag = prev.get("etag", "")
            prev_sha = prev.get("sha256", "")

            if rem is not None and loc is None:
                # Nouveau fichier distant → pull
                target = _safe_local_path(bank_root, rel)
                get_r = client.get(_remote_url(clean_url, rel))
                if get_r.status_code != 200:
                    raise WebDAVError(f"Téléchargement impossible pour {rel} (HTTP {get_r.status_code}).")
                if len(get_r.content) > _MAX_FILE_BYTES:
                    raise WebDAVError(f"Fichier distant trop volumineux : {rel}")
                _write_bytes_atomic(target, get_r.content)
                sha = _sha256_file(target)
                etag = (get_r.headers.get("ETag") or rem.etag).strip().strip('"')
                next_manifest[rel] = {"etag": etag, "sha256": sha}
                pulled.append(rel)
                continue

            if loc is not None and rem is None:
                # Nouveau fichier local → push (ignoré proprement si partage en lecture seule)
                if read_only:
                    skipped_push.append(rel)
                    continue
                data = loc.read_bytes()
                if len(data) > _MAX_FILE_BYTES:
                    raise WebDAVError(f"Fichier local trop volumineux : {rel}")
                if not _ensure_remote_dirs(client, clean_url, rel, known_dirs):
                    read_only = True
                    skipped_push.append(rel)
                    continue
                put_r = client.put(_remote_url(clean_url, rel), content=data)
                if put_r.status_code == 403:
                    read_only = True
                    skipped_push.append(rel)
                    continue
                if put_r.status_code not in (200, 201, 204):
                    raise WebDAVError(f"Envoi impossible pour {rel} (HTTP {put_r.status_code}).")
                sha = _sha256_file(loc)
                etag = (put_r.headers.get("ETag") or "").strip().strip('"')
                next_manifest[rel] = {"etag": etag, "sha256": sha}
                pushed.append(rel)
                continue

            assert rem is not None and loc is not None
            loc_sha = _sha256_file(loc)
            rem_changed = rem.etag != prev_etag
            loc_changed = loc_sha != prev_sha

            if not rem_changed and not loc_changed:
                next_manifest[rel] = {"etag": rem.etag, "sha256": loc_sha}
                unchanged += 1
            elif rem_changed and not loc_changed:
                get_r = client.get(_remote_url(clean_url, rel))
                if get_r.status_code != 200:
                    raise WebDAVError(f"Téléchargement impossible pour {rel} (HTTP {get_r.status_code}).")
                _write_bytes_atomic(loc, get_r.content)
                sha = _sha256_file(loc)
                etag = (get_r.headers.get("ETag") or rem.etag).strip().strip('"')
                next_manifest[rel] = {"etag": etag, "sha256": sha}
                pulled.append(rel)
            elif loc_changed and not rem_changed:
                if read_only:
                    if prev:
                        next_manifest[rel] = prev
                    skipped_push.append(rel)
                    continue
                data = loc.read_bytes()
                headers: dict[str, str] = {}
                if prev_etag:
                    headers["If-Match"] = f'"{prev_etag}"'
                put_r = client.put(_remote_url(clean_url, rel), content=data, headers=headers)
                if put_r.status_code == 403:
                    read_only = True
                    if prev:
                        next_manifest[rel] = prev
                    skipped_push.append(rel)
                elif put_r.status_code == 412:
                    # Conflit détecté côté serveur : conserver la copie locale et tirer la distante
                    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                    conflict_path = loc.with_name(f"{loc.stem}.conflit.{stamp}{loc.suffix}")
                    _write_bytes_atomic(conflict_path, data)
                    get_r = client.get(_remote_url(clean_url, rel))
                    if get_r.status_code != 200:
                        raise WebDAVError(f"Conflit sur {rel} et téléchargement impossible (HTTP {get_r.status_code}).")
                    _write_bytes_atomic(loc, get_r.content)
                    etag = (get_r.headers.get("ETag") or "").strip().strip('"')
                    next_manifest[rel] = {"etag": etag, "sha256": _sha256_file(loc)}
                    conflicts.append({"file": rel, "backup": conflict_path.relative_to(bank_root).as_posix()})
                elif put_r.status_code not in (200, 201, 204):
                    raise WebDAVError(f"Envoi impossible pour {rel} (HTTP {put_r.status_code}).")
                else:
                    etag = (put_r.headers.get("ETag") or rem.etag).strip().strip('"')
                    next_manifest[rel] = {"etag": etag, "sha256": loc_sha}
                    pushed.append(rel)
            else:
                # Les deux ont changé depuis la dernière synchro
                if not prev_etag and not prev_sha:
                    # 1re synchro avec fichier déjà présent des deux côtés : si contenu différent, garder backup local
                    get_r = client.get(_remote_url(clean_url, rel))
                    if get_r.status_code != 200:
                        raise WebDAVError(f"Téléchargement impossible pour {rel} (HTTP {get_r.status_code}).")
                    rem_sha = hashlib.sha256(get_r.content).hexdigest()
                    etag = (get_r.headers.get("ETag") or rem.etag).strip().strip('"')
                    if rem_sha == loc_sha:
                        next_manifest[rel] = {"etag": etag, "sha256": loc_sha}
                        unchanged += 1
                    else:
                        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                        conflict_path = loc.with_name(f"{loc.stem}.conflit.{stamp}{loc.suffix}")
                        _write_bytes_atomic(conflict_path, loc.read_bytes())
                        _write_bytes_atomic(loc, get_r.content)
                        next_manifest[rel] = {"etag": etag, "sha256": rem_sha}
                        conflicts.append({"file": rel, "backup": conflict_path.relative_to(bank_root).as_posix()})
                else:
                    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                    conflict_path = loc.with_name(f"{loc.stem}.conflit.{stamp}{loc.suffix}")
                    _write_bytes_atomic(conflict_path, loc.read_bytes())
                    get_r = client.get(_remote_url(clean_url, rel))
                    if get_r.status_code != 200:
                        raise WebDAVError(f"Conflit sur {rel} et téléchargement impossible (HTTP {get_r.status_code}).")
                    _write_bytes_atomic(loc, get_r.content)
                    etag = (get_r.headers.get("ETag") or rem.etag).strip().strip('"')
                    next_manifest[rel] = {"etag": etag, "sha256": _sha256_file(loc)}
                    conflicts.append({"file": rel, "backup": conflict_path.relative_to(bank_root).as_posix()})

    _save_manifest(manifest_path, next_manifest)
    return {
        "ok": True,
        "pulled": pulled,
        "pushed": pushed,
        "skipped_push": skipped_push,
        "read_only": read_only,
        "conflicts": conflicts,
        "unchanged": unchanged,
        "filtered_out": filtered_out,
    }
