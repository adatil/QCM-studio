# SPDX-License-Identifier: AGPL-3.0-or-later
"""Service Web pour le navigateur et l'importateur MathALÉA (CoopMaths) dans ``/banque``."""

from __future__ import annotations

import re
import secrets
from pathlib import Path
from typing import Any

import httpx

from core import ai_service, bank_levels, mathalea_classifier, mathalea_client, mathalea_import
from core.paths import bank_root
from web.routers.privacy import RemoteCallBlockedError
from web.services import bank_service, conception_service, question_ai_service
from web.services.conception_service import AIRemoteBlockedError, ConceptionError

__all__ = [
    "MATHALEA_MAX_COUNT",
    "MATHALEA_RAW_MAX",
    "browse_catalog",
    "catalog_status",
    "check_mathalea_request",
    "generate_mathalea_job",
    "refresh_catalog",
    "save_mathalea_card",
    "suggest_classification",
]

MATHALEA_MAX_COUNT = 20
MATHALEA_RAW_MAX = 100_000
_UUID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_SEED_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def catalog_status(cache_path: Path | None = None) -> dict[str, Any]:
    """Retourne l'état du cache local du catalogue MathALÉA."""
    cat = mathalea_client.load_catalog(cache_path)
    if not cat:
        return {"loaded": False, "count": 0, "amc_supported_count": 0, "updated_at": ""}
    return {
        "loaded": True,
        "count": int(cat.get("count") or len(cat.get("exercises") or [])),
        "amc_supported_count": int(cat.get("amc_supported_count") or 0),
        "updated_at": str(cat.get("updated_at") or ""),
    }


def refresh_catalog(
    privacy_state: Any,
    *,
    cache_path: Path | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Télécharge le référentiel CoopMaths (bloqué si verrou « local uniquement » actif)."""
    if privacy_state is not None:
        try:
            privacy_state.record_call("mathalea", "Banque · actualisation du catalogue MathALÉA")
        except RemoteCallBlockedError as exc:
            raise AIRemoteBlockedError(str(exc)) from exc
    cat = mathalea_client.refresh_catalog(cache_path=cache_path, transport=transport)
    return {
        "loaded": True,
        "count": cat["count"],
        "amc_supported_count": cat["amc_supported_count"],
        "updated_at": cat["updated_at"],
    }


def browse_catalog(
    *,
    level: str = "",
    theme: str = "",
    text: str = "",
    amc_only: bool = True,
    amc_type: str = "",
    limit: int = 100,
    cache_path: Path | None = None,
) -> dict[str, Any]:
    """Recherche et filtre le catalogue local MathALÉA sans appel réseau."""
    cat = mathalea_client.load_catalog(cache_path)
    if not cat:
        return {
            "loaded": False,
            "updated_at": "",
            "total": 0,
            "exercises": [],
            "levels": [],
            "themes": [],
            "amc_types": [],
        }
    return mathalea_client.search_catalog(
        cat,
        level=level,
        theme=theme,
        text=text,
        amc_only=amc_only,
        amc_type=amc_type,
        limit=limit,
    )


def suggest_classification(
    base_dir: Path,
    *,
    ref: str = "",
    titre: str = "",
    theme_code: str = "",
    theme_label: str = "",
    bank_level: str = "2nde",
) -> dict[str, Any]:
    """Propose le fichier cible et la compétence d'après les fichiers existants de la banque."""
    try:
        fac = bank_service.facets(base_dir)
    except Exception:
        fac = {}
    bank_files = list(fac.get("files") or [])
    existing_skills = [str(s.get("label") or "") for s in (fac.get("skills") or []) if isinstance(s, dict)]
    return mathalea_classifier.suggest_target(
        {
            "ref": ref,
            "titre": titre,
            "theme_code": theme_code,
            "theme_label": theme_label,
            "bank_level": bank_level,
        },
        bank_files,
        existing_skills,
    )


def check_mathalea_request(
    base_dir: Path,
    privacy_state: Any,
    *,
    uuid: str = "",
    ref: str = "",
    level: str,
    subject: str,
    theme: str,
    count: int = 3,
    raw_tex: str | None = None,
    seed: str = "",
) -> dict[str, Any]:
    """Valide une demande d'import MathALÉA et vérifie le verrou RGPD si appel distant.

    ``ref``, ``uuid`` et ``seed`` sont validés dans tous les modes (y compris hors-ligne) :
    la référence est recopiée en commentaire ``% mathalea-ref:`` dans la banque.
    """
    clean_level = conception_service._validate_name(level, "Niveau")
    clean_subject = conception_service._validate_name(subject, "Matière")
    if clean_subject == conception_service.SNIPPETS_DIRNAME:
        raise ConceptionError("Matière invalide.")
    clean_theme = question_ai_service._normalize_ai_theme(theme)
    if clean_theme and clean_theme[-1].isdigit():
        clean_theme = f"{clean_theme}-ma"
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= MATHALEA_MAX_COUNT:
        raise ConceptionError(f"Nombre de variantes invalide (1 à {MATHALEA_MAX_COUNT}).")

    clean_uuid = str(uuid or "").strip()
    clean_ref = str(ref or "").strip()
    clean_seed = str(seed or "").strip()
    if clean_ref and not mathalea_import.REF_RE.fullmatch(clean_ref):
        raise ConceptionError("Référence d'exercice MathALÉA invalide.")
    if clean_uuid and not _UUID_RE.fullmatch(clean_uuid):
        raise ConceptionError("UUID MathALÉA invalide.")
    if clean_seed and not _SEED_RE.fullmatch(clean_seed):
        raise ConceptionError("Graine aléatoire invalide (lettres, chiffres, « - », « _ », 32 max).")

    clean_raw = str(raw_tex or "").strip()
    if clean_raw:
        if len(clean_raw) > MATHALEA_RAW_MAX:
            raise ConceptionError("Export .tex trop volumineux.")
        return {
            "level": clean_level,
            "subject": clean_subject,
            "theme": clean_theme,
            "offline": True,
            "uuid": clean_uuid,
            "ref": clean_ref,
            "count": count,
            "seed": clean_seed,
        }

    if not clean_uuid or not clean_ref:
        raise ConceptionError("Sélectionnez un exercice MathALÉA ou collez un export .tex.")
    if privacy_state is not None and privacy_state.local_only:
        raise AIRemoteBlockedError(
            "Récupération distante sur coopmaths.fr bloquée (mode local verrouillé). "
            "Collez un fichier .tex exporté pour travailler hors-ligne."
        )
    return {
        "level": clean_level,
        "subject": clean_subject,
        "theme": clean_theme,
        "offline": False,
        "uuid": clean_uuid,
        "ref": clean_ref,
        "count": count,
        "seed": clean_seed,
    }


def generate_mathalea_job(
    reporter: Any,
    base_dir: Path,
    privacy_state: Any,
    *,
    uuid: str = "",
    ref: str = "",
    titre: str = "",
    level: str,
    subject: str,
    theme: str,
    count: int = 3,
    seed: str = "",
    qcm_mode_s3: bool = False,
    validate_latex: bool = True,
    raw_tex: str | None = None,
    relpath: str | None = None,
    skill: str = "",
) -> dict[str, Any]:
    """Tâche de fond : récupère (ou lit), convertit et valide les questions MathALÉA."""
    base = Path(base_dir).resolve()
    effective_theme = Path(relpath).stem if relpath else theme
    req = check_mathalea_request(
        base,
        privacy_state,
        uuid=uuid,
        ref=ref,
        level=level,
        subject=subject,
        theme=effective_theme,
        count=count,
        raw_tex=raw_tex,
        seed=seed,
    )
    clean_theme = req["theme"]
    clean_ref = req["ref"]

    if req["offline"]:
        source_tex = str(raw_tex or "")
        reporter.update(35, "Lecture de l'export .tex MathALÉA…")
    else:
        if privacy_state is not None:
            try:
                privacy_state.record_call("mathalea", f"Banque · récupération MathALÉA ({clean_ref})")
            except RemoteCallBlockedError as exc:
                raise AIRemoteBlockedError(str(exc)) from exc
        reporter.update(15, f"Récupération de {clean_ref} sur coopmaths.fr…")
        use_s3 = bool(qcm_mode_s3)
        if not use_s3:
            cat = mathalea_client.load_catalog()
            if cat:
                use_s3 = any(
                    e.get("uuid") == req["uuid"] and e.get("ref") == clean_ref and e.get("qcm_mode_s3")
                    for e in (cat.get("exercises") or [])
                )
        effective_seed = req["seed"] or secrets.token_hex(2)
        if reporter.cancelled():
            return {"ok": False, "cards": [], "errors": ["Import annulé."]}
        try:
            source_tex = mathalea_client.fetch_amc_latex(
                req["uuid"],
                clean_ref,
                count=req["count"],
                seed=effective_seed,
                qcm_mode_s3=use_s3,
                is_cancelled=reporter.cancelled,
            )
        except RuntimeError:
            if reporter.cancelled():
                return {"ok": False, "cards": [], "errors": ["Import annulé."]}
            raise

    if reporter.cancelled():
        return {"ok": False, "cards": [], "errors": ["Import annulé."]}

    reporter.update(45, "Conversion au format QCM Studio…")
    existing = ai_service.get_all_existing_ids(str(base))
    cards = mathalea_import.convert_amc_tex(
        source_tex,
        theme=clean_theme,
        ref=clean_ref,
        levels=[level] if level else None,
        skill=skill,
        existing_ids=existing,
    )
    if not cards:
        reporter.update(100, "Aucun bloc \\element{...} trouvé.")
        return {
            "ok": False,
            "cards": [],
            "ref": clean_ref,
            "titre": titre,
            "errors": ["Aucun bloc \\element{...} valide n'a été trouvé dans l'export MathALÉA."],
        }

    total = len(cards)
    for idx, card in enumerate(cards, start=1):
        if reporter.cancelled():
            break
        if validate_latex and card.get("valid"):
            pct = min(95, 50 + int(45 * idx / max(total, 1)))
            reporter.update(pct, f"Validation LaTeX ({idx}/{total})…")
            ok, err = ai_service.validate_questions_sandbox(
                str(base),
                card["latex"],
                clean_theme,
                short_answer_mode=(card.get("format") == "short"),
            )
            if not ok:
                card["valid"] = False
                card["error"] = conception_service._tail(str(err or "Erreur de compilation LaTeX."))

    valid_count = sum(1 for c in cards if c.get("valid"))
    reporter.update(100, f"{valid_count}/{total} question(s) compatible(s) prête(s) à importer.")
    return {
        "ok": True,
        "cards": cards,
        "ref": clean_ref,
        "titre": titre,
        "target": {"level": level, "subject": subject, "theme": clean_theme},
        "errors": [],
    }


def _inject_skill_tag(latex: str, skill: str) -> str:
    clean_skill = " ".join(str(skill or "").split())[:120]
    if not clean_skill:
        return latex
    if re.search(r"^[ \t]*%[ \t]*(?:skill|comp[eé]tence|tag)[ \t]*:", latex, re.IGNORECASE | re.MULTILINE):
        return re.sub(
            r"^([ \t]*%[ \t]*(?:skill|comp[eé]tence|tag)[ \t]*:)[^\n]*",
            rf"\g<1> {clean_skill}",
            latex,
            count=1,
            flags=re.IGNORECASE | re.MULTILINE,
        )
    return re.sub(
        r"(\\begin\{question(?:mult)?\}\{[^{}]*\}\s*\n)",
        rf"\g<1>    % skill: {clean_skill}\n",
        latex,
        count=1,
    )


def save_mathalea_card(
    base_dir: Path,
    *,
    level: str,
    subject: str,
    theme: str,
    latex: str,
    relpath: str | None = None,
    skill: str = "",
) -> dict[str, Any]:
    """Enregistre une carte MathALÉA validée dans la banque active (fichier existant ou nouveau)."""
    base = Path(base_dir).resolve()
    bank = bank_root(base).resolve()
    latex_with_skill = _inject_skill_tag(str(latex or ""), skill)

    if relpath:
        path, _cls = bank_service._resolve_relpath(bank, relpath, must_exist=True)
        clean_theme = path.stem
        rewritten = re.sub(
            r"^(\s*\\element\s*\{)[^{}]*(\}\s*\{)",
            rf"\g<1>{clean_theme}\g<2>",
            latex_with_skill,
            count=1,
        )
        return bank_service.save_question(base, mode="raw", relpath=relpath, latex=rewritten)

    try:
        clean_level = conception_service._validate_name(level, "Niveau")
        clean_subject = conception_service._validate_name(subject, "Matière")
        if clean_subject == conception_service.SNIPPETS_DIRNAME:
            raise ConceptionError("Matière invalide.")
        clean_theme = question_ai_service._normalize_ai_theme(theme)
    except ConceptionError as exc:
        raise bank_service.BankError(str(exc)) from exc
    if clean_theme and clean_theme[-1].isdigit():
        clean_theme = f"{clean_theme}-ma"

    rewritten = re.sub(
        r"^(\s*\\element\s*\{)[^{}]*(\}\s*\{)",
        rf"\g<1>{clean_theme}\g<2>",
        latex_with_skill,
        count=1,
    )
    native = bank_levels.native_theme_files(bank, clean_level, clean_subject, clean_theme)
    if native:
        found_rel = native[0].resolve().relative_to(bank).as_posix()
        return bank_service.save_question(base, mode="raw", relpath=found_rel, latex=rewritten)
    direct = bank / clean_level / clean_subject / f"{clean_theme}.tex"
    if direct.is_file():
        return bank_service.save_question(
            base,
            mode="raw",
            relpath=f"{clean_level}/{clean_subject}/{clean_theme}.tex",
            latex=rewritten,
        )
    return bank_service.save_question(
        base,
        mode="raw",
        new_file={"level": clean_level, "subject": clean_subject, "theme": clean_theme},
        latex=rewritten,
    )
