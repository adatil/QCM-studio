# SPDX-License-Identifier: AGPL-3.0-or-later
"""Génération de questions par IA pour l'écran Banque (``/banque``).

Rôle unique : produire des cartes ``\\element{…}`` **à relire** (rien n'est écrit pendant la
génération), puis les enregistrer dans la banque active via ``bank_service.save_question``
(validation ``utils/linter.py`` sur copie temporaire, écriture atomique, rafraîchissement de
``studio.db``). La garde RGPD (verrou « local uniquement », profil actif) est partagée avec le
corrigé détaillé de ``/conception`` via ``conception_service.check_ai_engine``.
"""

from __future__ import annotations

import re
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any

from core import bank_levels
from core import llm_openai_compat as llm
from core.latex_engine import latex_to_plain_display, resolve_qcmoucourt
from core.paths import app_file
from web.services import bank_service
from web.services.conception_service import (
    AI_REMOTE_ENGINES,
    AIRemoteBlockedError,
    ConceptionError,
    _normalize_format,
    _questions_root,
    _subject_dir,
    _tail,
    _truncate,
    _validate_name,
    check_ai_engine,
)

__all__ = [
    "AI_MAX_COUNT",
    "AI_TOPIC_MAX",
    "check_ai_request",
    "generate_ai_questions_job",
    "save_ai_question",
]

AI_MAX_COUNT = 50
AI_BATCH_SIZE = 10
AI_TOPIC_MAX = 300
AI_TIMEOUT_S = 180
OLLAMA_DEFAULT_MODEL = "qwen2.5:7b"
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})




def _normalize_ai_theme(value: Any) -> str:
    """Convertit un libellé de thème saisi à la main (« calcul littéral ») en nom de fichier sûr."""
    if not isinstance(value, str):
        raise ConceptionError("Thème invalide.")
    raw = value.strip()
    if ".." in raw or "/" in raw or "\\" in raw:
        raise ConceptionError("Thème invalide.")
    if raw.lower().endswith(".tex"):
        raw = raw[:-4]
    ascii_text = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^A-Za-z0-9-]+", "-", ascii_text.lower()).strip("-")
    return _validate_name(slug, "Thème")


def check_ai_request(
    base_dir: Path,
    privacy_state: Any,
    *,
    topic: str,
    level: str,
    subject: str,
    theme: str,
    count: int = 3,
    answer_format: str = "qcm",
    engine: str = "auto",
) -> dict[str, Any]:
    """Valide une demande de génération IA (sans appel réseau) ; lève ``AIRemoteBlockedError`` si
    un moteur distant est demandé alors que le verrou « local uniquement » est actif."""
    fmt = _normalize_format(answer_format)
    _subject_dir(base_dir, level, subject)
    clean_theme = _normalize_ai_theme(theme)
    clean_topic = " ".join(str(topic or "").split())
    if not clean_topic or len(clean_topic) > AI_TOPIC_MAX:
        raise ConceptionError(f"Sujet / notion requis ({AI_TOPIC_MAX} caractères maximum).")
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= AI_MAX_COUNT:
        raise ConceptionError(f"Nombre de questions invalide (1 à {AI_MAX_COUNT}).")
    eng = check_ai_engine(privacy_state, engine, "la génération")
    return {"topic": clean_topic, "theme": clean_theme, "format": fmt, "engine": eng, "count": count}


def _ollama_base_url() -> str:
    from urllib.parse import urlsplit

    from core import config

    raw = str(config.ollama_host() or "http://localhost:11434").strip().rstrip("/")
    if "://" not in raw:
        raw = f"http://{raw}"
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or (parts.hostname or "") not in _LOCAL_HOSTS:
        raise AIRemoteBlockedError("Ollama doit tourner en local (localhost) pour rester 100 % local.")
    return raw


def _run_ollama_generation(prompt: str, timeout: int = AI_TIMEOUT_S) -> str:
    """Génération via Ollama local, par le connecteur unifié OpenAI-compatible (``/v1``).

    Profil Ollama actif dans Paramètres : son modèle est utilisé ; sinon ``ai.ollama_generation_model``.
    Hôte vérifié par ``_ollama_base_url`` : uniquement localhost / 127.0.0.1 / ::1.
    """
    from core import ai_service, config

    base_url = _ollama_base_url()
    try:
        client = llm.engine_client("ollama", timeout=timeout) if llm.active_profile_id() == "ollama" else None
        if client is None:
            model = str(config.get("ai", "ollama_generation_model", "") or OLLAMA_DEFAULT_MODEL)
            client = llm.OpenAICompatClient(f"{base_url}/v1", model=model, timeout=timeout, profile="ollama")
        text, _label = ai_service.run_compat_generation(client, prompt)
    except llm.LLMError as exc:
        raise ConceptionError(f"Ollama indisponible : {exc}") from exc
    return text


def _structural_check(card: dict[str, Any], fmt: str) -> tuple[bool, str | None]:
    if fmt == "short":
        if not card.get("is_short"):
            return False, "Aucune réponse courte (\\reponsecourte) détectée."
        return True, None
    if not card.get("correct_choices"):
        return False, "Aucune bonne réponse (\\correctchoice) détectée."
    if not card.get("wrong_choices"):
        return False, "Aucun distracteur (\\wrongchoice) détecté."
    return True, None


def generate_ai_questions_job(
    reporter: Any,
    base_dir: Path,
    privacy_state: Any,
    *,
    topic: str,
    level: str,
    subject: str,
    theme: str,
    count: int = 3,
    answer_format: str = "qcm",
    engine: str = "auto",
    validate: bool = True,
) -> dict[str, Any]:
    """Génère des questions par IA et renvoie des cartes à relire (rien n'est écrit dans la banque).

    Retourne ``{ok, cards: [{id, theme, latex, preview, valid, error}], engine, errors}``.
    """
    from core import ai_service

    base = Path(base_dir).resolve()
    req = check_ai_request(
        base,
        privacy_state,
        topic=topic,
        level=level,
        subject=subject,
        theme=theme,
        count=count,
        answer_format=answer_format,
        engine=engine,
    )
    fmt, eng, theme = req["format"], req["engine"], req["theme"]
    bank = _questions_root(base)
    # Fichier du thème (racine de la matière ou domaine, ex. maths/automatismes/<thème>.tex)
    native = bank_levels.native_theme_files(bank, level, subject, theme)
    target = str(native[0]) if native else ""
    domain = bank_levels.theme_domain(bank, level, subject, theme) if native else ""

    reporter.update(5, "Préparation du prompt…")
    if eng in AI_REMOTE_ENGINES and privacy_state is not None:
        try:
            privacy_state.record_call(eng, "Banque · génération de questions")
        except RuntimeError as exc:
            raise AIRemoteBlockedError(str(exc)) from exc

    existing = ai_service.get_all_existing_ids(str(base))
    base_start_num = ai_service.get_next_available_id_number(target, theme) if target else 1
    parsed: list[dict[str, Any]] = []
    generated_summaries: list[str] = []
    seen_statements: set[str] = set()
    engine_info = eng
    target_count = req["count"]
    max_batches = max(1, (target_count + AI_BATCH_SIZE - 1) // AI_BATCH_SIZE + 1)

    for batch_idx in range(max_batches):
        remaining = target_count - len(parsed)
        if remaining <= 0 or reporter.cancelled():
            break
        batch_count = min(AI_BATCH_SIZE, remaining)
        batch_label = (
            f"lot {batch_idx + 1} ({len(parsed)}/{target_count})"
            if target_count > AI_BATCH_SIZE
            else eng
        )
        prompt_fn = (
            ai_service.build_structured_json_prompt
            if ai_service.should_use_structured_json(req["topic"])
            else ai_service.build_generation_prompt
        )
        prompt = prompt_fn(
            req["topic"],
            level,
            subject,
            theme,
            batch_count,
            target_path=target,
            question_format=fmt,
            start_num_override=base_start_num + len(parsed),
            already_generated=generated_summaries,
            domain=domain,
        )

        reporter.update(
            min(55, 15 + int(40 * len(parsed) / max(target_count, 1))),
            f"Génération IA en cours ({batch_label})…",
        )
        stop_hb = threading.Event()
        started_at = time.monotonic()

        def _heartbeat(
            lbl: str = batch_label,
            base_pct: int = min(50, 15 + int(35 * len(parsed) / max(target_count, 1))),
            ev: threading.Event = stop_hb,
            t0: float = started_at,
        ) -> None:
            while not ev.wait(2.0):
                if reporter.cancelled():
                    break
                elapsed = int(time.monotonic() - t0)
                pct = min(58, base_pct + elapsed // 3)
                reporter.update(pct, f"Génération IA en cours ({lbl})… {elapsed}s")

        hb_thread = threading.Thread(target=_heartbeat, daemon=True)
        hb_thread.start()
        try:
            if eng == "ollama":
                raw, engine_info = _run_ollama_generation(prompt), "Ollama (local)"
            else:
                # Albert historique (hors profil actif) : modèle rapide imposé ; profil actif → son modèle
                legacy_albert = eng == "albert" and llm.active_profile_id() != "albert"
                result = ai_service.run_unified_ai_generation(
                    prompt,
                    engine=eng,
                    agy_model="openweight-medium" if legacy_albert else None,
                    timeout_seconds=AI_TIMEOUT_S,
                    on_status_callback=lambda message: reporter.log(str(message)),
                )
                raw, engine_info = (result[0], str(result[1])) if isinstance(result, tuple) else (result, eng)
        finally:
            stop_hb.set()
            hb_thread.join(timeout=1.0)
        if reporter.cancelled():
            return {"ok": False, "cards": [], "engine": engine_info, "errors": ["Annulé"]}

        batch_cards = ai_service.parse_ai_response_into_cards(
            str(raw or ""),
            theme,
            existing,
            default_format=fmt,
            level=level,
        )[:remaining]
        if not batch_cards:
            break
        added_in_batch = 0
        for card in batch_cards:
            stmt_plain = re.sub(r"\s+", " ", latex_to_plain_display(card.get("statement", ""))).strip()
            stmt_key = stmt_plain.lower()
            if stmt_key and stmt_key in seen_statements:
                continue
            if stmt_key:
                seen_statements.add(stmt_key)
            existing.add(card["qid"])
            parsed.append(card)
            added_in_batch += 1
            snippet = stmt_plain[:87] + "…" if len(stmt_plain) > 90 else stmt_plain
            generated_summaries.append(f"{card['qid']}: {snippet}")
            if len(parsed) >= target_count:
                break
        if added_in_batch == 0:
            break

    if reporter.cancelled():
        return {"ok": False, "cards": [], "engine": engine_info, "errors": ["Annulé"]}

    reporter.update(60, "Analyse des questions générées…")
    parsed = parsed[:target_count]
    from core.compiler import find_pdflatex

    can_sandbox = (
        validate
        and find_pdflatex() is not None
        and app_file(base, "src", "preamble.tex").is_file()
        and app_file(base, "core").is_dir()
    )
    cards = []
    for index, card in enumerate(parsed):
        valid, error = _structural_check(card, fmt)
        if valid and can_sandbox:
            pct = 60 + 35 * index / max(len(parsed), 1)
            reporter.update(pct, f"Validation LaTeX {index + 1}/{len(parsed)}…")
            ok, err = ai_service.validate_questions_sandbox(
                str(base), card["raw_latex"], theme, short_answer_mode=fmt == "short"
            )
            valid, error = bool(ok), (None if ok else _tail(str(err or "Erreur LaTeX.")))
        statement = latex_to_plain_display(resolve_qcmoucourt(card.get("statement", ""), answer_format=fmt))
        cards.append(
            {
                "id": card["qid"],
                "theme": theme,
                "latex": card["raw_latex"],
                "preview": _truncate(statement),
                "valid": valid,
                "error": error,
            }
        )
    if not cards:
        reporter.update(100, "Aucune question exploitable.")
        return {
            "ok": False,
            "cards": [],
            "engine": engine_info,
            "errors": ["L'IA n'a renvoyé aucune question exploitable."],
        }
    reporter.update(100, f"{len(cards)} question(s) générée(s) — à relire avant ajout.")
    return {"ok": True, "cards": cards, "engine": engine_info, "errors": []}


def save_ai_question(base_dir: Path, level: str, subject: str, theme: str, latex_block: str) -> dict[str, Any]:
    """Enregistre une carte générée (relue) dans ``<banque>/<niveau>/<matière>/<thème>.tex``.

    Délègue à ``bank_service.save_question`` (mode LaTeX brut) : mêmes garde-fous que l'éditeur
    (commandes interdites, identifiant unique, linter, écriture atomique, ``studio.db``).
    Retourne le résultat de l'éditeur (``relpath``, ``qid``, ``preview``…) pour ouvrir la question.
    """
    base = Path(base_dir).resolve()
    try:
        subject_dir = _subject_dir(base, level, subject)
        clean_theme = _validate_name(theme, "Thème")
    except ConceptionError as exc:
        raise bank_service.BankError(str(exc)) from exc
    if (subject_dir / f"{clean_theme}.tex").is_file():
        return bank_service.save_question(
            base, mode="raw", relpath=f"{level}/{subject}/{clean_theme}.tex", latex=latex_block
        )
    return bank_service.save_question(
        base,
        mode="raw",
        new_file={"level": level, "subject": subject, "theme": clean_theme},
        latex=latex_block,
    )
