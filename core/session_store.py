#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Stockage des sessions de correction (remplace correction_session.pkl).

Disposition dans un dossier d'évaluation :

    <eval_dir>/session.json   état complet, schéma versionné, SANS gros binaires
    <eval_dir>/pages/         images encodées (pages scannées JPEG, extraits de noms
                              et de réponses courtes PNG…), nommées par empreinte du
                              contenu : un fichier existant n'est jamais réécrit
    <eval_dir>/scores.json    résultats légers pour le suivi (all_scores, stats…)

Toutes les écritures JSON sont atomiques (fichier temporaire + os.replace) et les
images sont écrites AVANT session.json : le JSON ne référence jamais une image absente.

Les chemins situés dans le dossier d'évaluation (scan PDF, chemins actifs…) sont
enregistrés RELATIVEMENT à ce dossier puis résolus au chargement : renommer ou
déplacer l'évaluation ne casse plus la session.

Rétrocompatibilité : si session.json est absent mais qu'un ancien
correction_session.pkl existe, il est lu (lecture seule, jamais modifié ni supprimé).
"""

import hashlib
import json
import logging
import os
import pickle
import tempfile
from datetime import datetime

logger = logging.getLogger(__name__)

import numpy as np

SCHEMA_VERSION = 1
SESSION_JSON = "session.json"
SCORES_JSON = "scores.json"
PAGES_DIR = "pages"
LEGACY_PICKLE = "correction_session.pkl"

# Champs de la session contenant des chemins de fichiers
_PATH_FIELDS = ("scan_pdf",)
_PATH_DICT_FIELDS = ("active_correction_paths",)

_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class SessionStoreError(Exception):
    """Session illisible, corrompue ou d'un schéma non pris en charge."""


# ---------------------------------------------------------------------------
# Chemins
# ---------------------------------------------------------------------------
def session_json_path(eval_dir):
    return os.path.join(eval_dir, SESSION_JSON)


def scores_json_path(eval_dir):
    return os.path.join(eval_dir, SCORES_JSON)


def pages_dir_path(eval_dir):
    return os.path.join(eval_dir, PAGES_DIR)


def legacy_pickle_path(eval_dir):
    return os.path.join(eval_dir, LEGACY_PICKLE)


def has_session(eval_dir):
    """True si une session (nouveau format ou ancien pickle) existe."""
    if not eval_dir:
        return False
    return os.path.exists(session_json_path(eval_dir)) or os.path.exists(legacy_pickle_path(eval_dir))


def session_source(eval_dir):
    """'json', 'legacy_pickle' ou None."""
    if eval_dir and os.path.exists(session_json_path(eval_dir)):
        return "json"
    if eval_dir and os.path.exists(legacy_pickle_path(eval_dir)):
        return "legacy_pickle"
    return None


# ---------------------------------------------------------------------------
# Écritures atomiques
# ---------------------------------------------------------------------------
def _atomic_write_bytes(path, data):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", dir=directory)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError as exc:
            logger.debug("Suppression fichier temporaire %s impossible : %s", tmp, exc)
        raise


def _atomic_write_json(path, obj):
    data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    _atomic_write_bytes(path, data)


# ---------------------------------------------------------------------------
# Chemins relatifs (B12)
# ---------------------------------------------------------------------------
def _is_inside(path, base):
    try:
        path_abs = os.path.abspath(path)
        base_abs = os.path.abspath(base)
        return os.path.commonpath([path_abs, base_abs]) == base_abs
    except ValueError:
        return False


def encode_path(path, eval_dir):
    """Chemin → marqueur JSON (relatif au dossier d'évaluation s'il s'y trouve)."""
    if not path or not isinstance(path, str):
        return path
    if eval_dir and _is_inside(path, eval_dir):
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(eval_dir))
        return {"__path__": rel.replace(os.sep, "/"), "base": "eval"}
    return {"__path__": path, "base": "abs"}


def decode_path(value, eval_dir):
    """Marqueur JSON → chemin absolu résolu dans le dossier d'évaluation courant."""
    if isinstance(value, dict) and "__path__" in value:
        if value.get("base") == "eval":
            return os.path.normpath(os.path.join(eval_dir, *value["__path__"].split("/")))
        return value["__path__"]
    return value


def remap_legacy_path(path, eval_dir):
    """Ancien chemin absolu (pickle) → chemin valide après renommage/déplacement.

    Si le chemin n'existe plus, on cherche le plus long suffixe qui existe sous
    eval_dir (ex. .../ancien_nom/scans/x.pdf → <eval_dir>/scans/x.pdf).
    """
    if not path or not isinstance(path, str) or os.path.exists(path) or not eval_dir:
        return path
    parts = os.path.normpath(path).split(os.sep)
    for i in range(1, len(parts)):
        candidate = os.path.join(eval_dir, *parts[i:])
        if os.path.exists(candidate):
            return candidate
    return path


# ---------------------------------------------------------------------------
# Codec JSON (types Python/NumPy → JSON + fichiers pages/)
# ---------------------------------------------------------------------------
def _blob_extension(data):
    if data.startswith(_JPEG_MAGIC):
        return ".jpg"
    if data.startswith(_PNG_MAGIC):
        return ".png"
    return ".bin"


class _BlobWriter:
    """Écrit les images dans pages/ (nom = empreinte SHA-1 du contenu)."""

    def __init__(self, eval_dir):
        self.pages_dir = pages_dir_path(eval_dir)
        self.referenced = set()
        self.written = 0
        self.reused = 0
        self._existing = None

    def _exists(self, name):
        if self._existing is None:
            try:
                self._existing = set(os.listdir(self.pages_dir))
            except FileNotFoundError:
                self._existing = set()
        return name in self._existing

    def store(self, data):
        digest = hashlib.sha1(data).hexdigest()[:32]
        name = digest + _blob_extension(data)
        self.referenced.add(name)
        if self._exists(name):
            self.reused += 1
        else:
            _atomic_write_bytes(os.path.join(self.pages_dir, name), data)
            self._existing.add(name)
            self.written += 1
        return f"{PAGES_DIR}/{name}"


def _encode(obj, blobs):
    if obj is None or isinstance(obj, (bool, str)):
        return obj
    if isinstance(obj, (int, float)):
        return obj
    if isinstance(obj, np.generic):
        return obj.item()
    if isinstance(obj, np.ndarray):
        if obj.dtype == np.uint8 and obj.ndim == 1:
            # Image déjà encodée (JPEG/PNG) : stockée telle quelle, sans perte
            return {"__blob__": blobs.store(obj.tobytes()), "kind": "ndarray_u8"}
        if obj.dtype == np.uint8 and obj.ndim in (2, 3):
            # Image brute (repli rare) : PNG sans perte
            import cv2

            ok, enc = cv2.imencode(".png", obj)
            if not ok:
                raise TypeError("Impossible d'encoder une image brute en PNG")
            return {"__blob__": blobs.store(enc.tobytes()), "kind": "image_png"}
        return {"__ndarray__": obj.tolist(), "dtype": str(obj.dtype), "shape": list(obj.shape)}
    if isinstance(obj, (bytes, bytearray)):
        return {"__blob__": blobs.store(bytes(obj)), "kind": "bytes"}
    if isinstance(obj, tuple):
        return {"__tuple__": [_encode(v, blobs) for v in obj]}
    if isinstance(obj, (set, frozenset)):
        return {"__set__": [_encode(v, blobs) for v in obj]}
    if isinstance(obj, list):
        return [_encode(v, blobs) for v in obj]
    if isinstance(obj, dict) and set(obj) == {"__path__", "base"}:
        return dict(obj)  # marqueur de chemin déjà encodé (encode_path)
    if isinstance(obj, dict):
        plain = all(isinstance(k, str) and not (k.startswith("__") and k.endswith("__")) for k in obj)
        if plain:
            return {k: _encode(v, blobs) for k, v in obj.items()}
        return {"__dict__": [[_encode(k, blobs), _encode(v, blobs)] for k, v in obj.items()]}
    raise TypeError(f"Type non sérialisable dans la session : {type(obj).__name__}")


def _hashable(v):
    if isinstance(v, list):
        return tuple(_hashable(x) for x in v)
    return v


def _decode(obj, eval_dir, with_blobs=True):
    if isinstance(obj, list):
        return [_decode(v, eval_dir, with_blobs) for v in obj]
    if not isinstance(obj, dict):
        return obj
    if "__blob__" in obj:
        if not with_blobs:
            return None
        path = os.path.join(eval_dir, *obj["__blob__"].split("/"))
        if not os.path.exists(path):
            raise SessionStoreError(f"Image manquante dans la session : {obj['__blob__']}")
        kind = obj.get("kind", "ndarray_u8")
        if kind == "bytes":
            with open(path, "rb") as f:
                return f.read()
        arr = np.fromfile(path, dtype=np.uint8)
        if kind == "image_png":
            import cv2

            return cv2.imdecode(arr, cv2.IMREAD_UNCHANGED)
        return arr
    if "__tuple__" in obj:
        return tuple(_decode(v, eval_dir, with_blobs) for v in obj["__tuple__"])
    if "__set__" in obj:
        return {_hashable(_decode(v, eval_dir, with_blobs)) for v in obj["__set__"]}
    if "__dict__" in obj:
        return {
            _hashable(_decode(k, eval_dir, with_blobs)): _decode(v, eval_dir, with_blobs)
            for k, v in obj["__dict__"]
        }
    if "__ndarray__" in obj:
        return np.array(obj["__ndarray__"], dtype=obj.get("dtype")).reshape(obj.get("shape"))
    if "__path__" in obj:
        return decode_path(obj, eval_dir)
    return {k: _decode(v, eval_dir, with_blobs) for k, v in obj.items()}


# ---------------------------------------------------------------------------
# API publique
# ---------------------------------------------------------------------------
def _encode_paths_in_payload(payload, eval_dir):
    out = dict(payload)
    for key in _PATH_FIELDS:
        if isinstance(out.get(key), str):
            out[key] = encode_path(out[key], eval_dir)
    for key in _PATH_DICT_FIELDS:
        val = out.get(key)
        if isinstance(val, dict):
            out[key] = {k: encode_path(v, eval_dir) if isinstance(v, str) else v for k, v in val.items()}
    return out


def build_scores_payload(payload):
    """Extrait léger pour le suivi (aucune image)."""
    all_scores = payload.get("all_scores") or {}
    return {
        "schema_version": SCHEMA_VERSION,
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "scoring_mode": payload.get("scoring_mode"),
        "grade_scale": payload.get("grade_scale"),
        "n_copies": len(all_scores),
        "all_scores": all_scores,
        "stats": payload.get("stats") or {},
    }


def save_session(eval_dir, payload, prune=True):
    """Enregistre la session (images, puis session.json, puis scores.json).

    payload : dict au format historique (scan_pdf, scoring_mode, grade_scale,
    scan_results, orphan_pages, all_scores, stats, answer_key, active_correction_paths).
    prune : supprime de pages/ les images qui ne sont plus référencées.
    Retourne un dict de statistiques {"written", "reused", "pruned"}.
    """
    if not eval_dir:
        raise ValueError("Dossier d'évaluation manquant")
    os.makedirs(eval_dir, exist_ok=True)
    blobs = _BlobWriter(eval_dir)

    prepared = _encode_paths_in_payload(payload, eval_dir)
    prepared.pop("version", None)
    body = {k: _encode(v, blobs) for k, v in prepared.items()}
    doc = {
        "schema_version": SCHEMA_VERSION,
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "session": body,
    }
    _atomic_write_json(session_json_path(eval_dir), doc)

    scores_blobs = _BlobWriter(eval_dir)  # aucune image attendue dans les scores
    scores_doc = _encode(build_scores_payload(payload), scores_blobs)
    _atomic_write_json(scores_json_path(eval_dir), scores_doc)

    pruned = prune_unreferenced_pages(eval_dir, blobs.referenced | scores_blobs.referenced) if prune else 0
    return {"written": blobs.written, "reused": blobs.reused, "pruned": pruned}


def prune_unreferenced_pages(eval_dir, referenced):
    """Supprime de pages/ les images non référencées par la dernière sauvegarde."""
    pdir = pages_dir_path(eval_dir)
    removed = 0
    try:
        names = os.listdir(pdir)
    except FileNotFoundError:
        return 0
    for name in names:
        if name.startswith(".tmp_") or name in referenced:
            continue
        try:
            os.remove(os.path.join(pdir, name))
            removed += 1
        except OSError as exc:
            logger.warning("Suppression image non référencée %s impossible : %s", os.path.join(pdir, name), exc)
    return removed


def _load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as exc:
        raise SessionStoreError(f"{os.path.basename(path)} illisible : {exc}") from exc


# Seuls les objets réellement présents dans les anciennes sessions (types natifs + tableaux
# numpy) sont reconstruits : tout autre global est refusé, ce qui empêche l'exécution de code
# arbitraire via un .pkl piégé.
_PICKLE_ALLOWED_GLOBALS = frozenset(
    {
        ("numpy", "dtype"),
        ("numpy", "ndarray"),
        ("numpy._core.numeric", "_frombuffer"),
        ("numpy.core.numeric", "_frombuffer"),
        ("numpy._core.multiarray", "_reconstruct"),
        ("numpy.core.multiarray", "_reconstruct"),
        ("numpy._core.multiarray", "scalar"),
        ("numpy.core.multiarray", "scalar"),
        ("builtins", "set"),
        ("builtins", "frozenset"),
        ("collections", "OrderedDict"),
    }
)


class _SafeUnpickler(pickle.Unpickler):
    """Désérialiseur restreint pour ``correction_session.pkl`` (format hérité)."""

    def find_class(self, module, name):
        if (module, name) in _PICKLE_ALLOWED_GLOBALS:
            return super().find_class(module, name)
        raise pickle.UnpicklingError(f"objet non autorisé dans la session héritée : {module}.{name}")


def _load_legacy_pickle(eval_dir):
    """Lecture seule de l'ancien correction_session.pkl (jamais modifié), via un désérialiseur restreint."""
    path = legacy_pickle_path(eval_dir)
    try:
        with open(path, "rb") as f:
            payload = _SafeUnpickler(f).load()
    except Exception as exc:
        raise SessionStoreError(f"{LEGACY_PICKLE} illisible : {exc}") from exc
    if not isinstance(payload, dict):
        raise SessionStoreError(f"{LEGACY_PICKLE} : contenu inattendu")
    payload = dict(payload)
    # B12 : les anciens chemins absolus peuvent pointer vers l'ancien nom du dossier
    for key in _PATH_FIELDS:
        if isinstance(payload.get(key), str):
            payload[key] = remap_legacy_path(payload[key], eval_dir)
    for key in _PATH_DICT_FIELDS:
        val = payload.get(key)
        if isinstance(val, dict):
            payload[key] = {k: remap_legacy_path(v, eval_dir) if isinstance(v, str) else v for k, v in val.items()}
    return payload


def load_session(eval_dir, with_blobs=True):
    """Charge la session d'une évaluation.

    Retourne (payload, source) avec source ∈ {"json", "legacy_pickle"}, ou (None, None)
    si aucune session. with_blobs=False : lecture rapide, les images valent None.
    Lève SessionStoreError si la session est corrompue.
    """
    source = session_source(eval_dir)
    if source is None:
        return None, None
    if source == "legacy_pickle":
        payload = _load_legacy_pickle(eval_dir)
        if not with_blobs:
            payload = _strip_blobs(payload)
        return payload, source

    doc = _load_json(session_json_path(eval_dir))
    version = doc.get("schema_version") if isinstance(doc, dict) else None
    if version != SCHEMA_VERSION:
        raise SessionStoreError(f"Schéma de session non pris en charge : {version!r}")
    body = doc.get("session")
    if not isinstance(body, dict):
        raise SessionStoreError("session.json : section 'session' absente")
    payload = {k: _decode(v, eval_dir, with_blobs=with_blobs) for k, v in body.items()}
    payload["version"] = SCHEMA_VERSION
    return payload, source


def _strip_blobs(obj):
    if isinstance(obj, np.ndarray) or isinstance(obj, (bytes, bytearray)):
        return None
    if isinstance(obj, dict):
        return {k: _strip_blobs(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_strip_blobs(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(_strip_blobs(v) for v in obj)
    return obj


def load_scores(eval_dir):
    """Résultats légers pour le suivi.

    Ordre : scores.json → session.json (sans images) → ancien .pkl (lecture seule).
    Retourne un dict {"all_scores", "stats", "scoring_mode", "grade_scale", "source"}
    ou None si aucune donnée. Ne lève pas d'exception (renvoie None et journalise).
    """
    if not eval_dir:
        return None
    sp = scores_json_path(eval_dir)
    if os.path.exists(sp):
        try:
            doc = _decode(_load_json(sp), eval_dir, with_blobs=False)
            if isinstance(doc, dict) and doc.get("schema_version") == SCHEMA_VERSION:
                doc["source"] = "scores_json"
                return doc
            logger.warning("[Session] %s : schéma non pris en charge, repli.", sp)
        except SessionStoreError as exc:
            logger.warning("[Session] %s — repli sur la session complète.", exc)
    try:
        payload, source = load_session(eval_dir, with_blobs=False)
    except SessionStoreError as exc:
        logger.warning("[Session] %s", exc)
        return None
    if payload is None:
        return None
    return {
        "all_scores": payload.get("all_scores") or {},
        "stats": payload.get("stats") or {},
        "scoring_mode": payload.get("scoring_mode"),
        "grade_scale": payload.get("grade_scale"),
        "source": source,
    }
