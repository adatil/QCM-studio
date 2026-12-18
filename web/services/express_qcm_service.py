# SPDX-License-Identifier: AGPL-3.0-or-later
"""Parcours express « QCM depuis un cours » avec enrichissement automatique de la banque."""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from typing import Any

from core import bank_levels
from core import llm_openai_compat as llm
from core.course_extractor import suggest_theme_slug
from core.latex_engine import latex_to_plain_display, resolve_qcmoucourt
from core.paths import app_file
from core.question_model import QuestionModelError, validate_theme
from core.roster import find_class_csv
from web.services import bank_service, conception_service, question_ai_service
from web.services.conception_service import (
    AI_REMOTE_ENGINES,
    SNIPPETS_DIRNAME,
    AIRemoteBlockedError,
    ConceptionError,
    _normalize_format,
    _questions_root,
    _tail,
    _truncate,
    _validate_name,
    check_ai_engine,
)

__all__ = [
    "EXPRESS_BATCH_SIZE",
    "EXPRESS_CUSTOM_MAX",
    "EXPRESS_MAX_COUNT",
    "EXPRESS_TOPIC_MAX",
    "check_express_request",
    "finalize_express_qcm_job",
    "list_local_courses",
    "run_express_qcm_job",
]

EXPRESS_MAX_COUNT = 30
EXPRESS_BATCH_SIZE = 10
EXPRESS_TOPIC_MAX = 300
EXPRESS_CUSTOM_MAX = 500
EXPRESS_TIMEOUT_S = 180


def list_local_courses(
    level: str = "",
    subject: str = "",
    query: str = "",
    domain: str = "",
    limit: int = 25,
) -> dict[str, Any]:
    """Liste les supports de cours locaux (chemins relatifs uniquement, sans chemin hôte absolu)."""
    from core import ai_service

    courses_dir = Path(ai_service.get_courses_dir())
    if not courses_dir.is_dir():
        return {"configured": False, "courses": []}
    root_resolved = courses_dir.resolve()
    raw = ai_service.find_twake_courses(
        level=level,
        subject=subject,
        topic=query,
        max_results=max(1, min(int(limit), 50)),
        domain=domain,
    )
    items: list[dict[str, Any]] = []
    for label, full_p, _score in raw:
        try:
            rel = Path(full_p).resolve().relative_to(root_resolved)
        except ValueError:
            continue
        items.append(
            {
                "label": str(label),
                "relpath": rel.as_posix(),
                "suggested_theme": suggest_theme_slug(Path(full_p).name),
            }
        )
    return {"configured": True, "courses": items}


def check_express_request(
    base_dir: Path,
    privacy_state: Any,
    *,
    level: str,
    subject: str,
    theme: str,
    topic: str = "",
    count: int = 6,
    answer_format: str = "qcm",
    diff: str = "",
    engine: str = "auto",
    domain: str = "",
    custom_instructions: str = "",
    classe: str = "",
    eval_name: str = "",
    paper_format: str = "A4",
    columns: int = 2,
    two_versions: bool = False,
    anonymous_mode: bool = False,
    shuffle: bool = False,
    show_themes: bool = True,
    build_pdf: bool = True,
) -> dict[str, Any]:
    """Valide les paramètres d'un QCM express (sans appel réseau ni écriture)."""
    base = Path(base_dir).resolve()
    clean_level = _validate_name(level, "Niveau")
    clean_subject = _validate_name(subject, "Matière")
    if clean_subject == SNIPPETS_DIRNAME:
        raise ConceptionError("Matière invalide.")
    bank = _questions_root(base)
    if (bank / clean_level).is_dir() and bank_levels.is_subject_root(bank / clean_level):
        raise ConceptionError("Ce dossier de niveau est rangé par matière : sélectionnez un niveau standard.")

    clean_domain = _validate_name(domain, "Domaine") if str(domain or "").strip() else ""
    clean_theme = suggest_theme_slug(theme)
    try:
        clean_theme = validate_theme(clean_theme)
    except QuestionModelError as exc:
        raise ConceptionError(str(exc)) from exc

    clean_topic = " ".join(str(topic or "").split())
    if not clean_topic:
        clean_topic = clean_theme.replace("-", " ")
    if len(clean_topic) > EXPRESS_TOPIC_MAX:
        raise ConceptionError(f"Sujet / notion trop long ({EXPRESS_TOPIC_MAX} caractères maximum).")

    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= EXPRESS_MAX_COUNT:
        raise ConceptionError(f"Nombre de questions invalide (1 à {EXPRESS_MAX_COUNT}).")
    fmt = _normalize_format(answer_format)

    clean_diff = str(diff or "").strip()
    if clean_diff and not re.fullmatch(r"[1-5]", clean_diff):
        raise ConceptionError("Difficulté invalide (1 à 5).")

    clean_instructions = str(custom_instructions or "").strip()
    if len(clean_instructions) > EXPRESS_CUSTOM_MAX:
        raise ConceptionError(f"Consignes trop longues ({EXPRESS_CUSTOM_MAX} caractères maximum).")

    eng = check_ai_engine(privacy_state, engine, "le QCM express")

    clean_paper = "A5" if str(paper_format or "A4").strip().upper() == "A5" else "A4"
    clean_cols = 1 if int(columns) == 1 else 2

    raw_class = str(classe or "").strip()
    if raw_class:
        clean_class = _validate_name(raw_class, "Classe")
        has_csv = find_class_csv(base, clean_class) is not None
        effective_classe = clean_class
        effective_anon = bool(anonymous_mode) or (not has_csv)
    else:
        effective_classe = "anonyme"
        effective_anon = True

    clean_eval_name = str(eval_name or "").strip() or clean_theme

    return {
        "level": clean_level,
        "subject": clean_subject,
        "domain": clean_domain,
        "theme": clean_theme,
        "topic": clean_topic,
        "count": count,
        "format": fmt,
        "diff": clean_diff,
        "engine": eng,
        "custom_instructions": clean_instructions,
        "classe": effective_classe,
        "anonymous_mode": effective_anon,
        "eval_name": clean_eval_name,
        "paper_format": clean_paper,
        "columns": clean_cols,
        "two_versions": bool(two_versions),
        "shuffle": bool(shuffle),
        "show_themes": bool(show_themes),
        "build_pdf": bool(build_pdf),
    }


class _SubReporter:
    """Projette la progression ``0..100`` d'une sous-étape dans ``[start..end]``."""

    def __init__(self, parent: Any, start: float, end: float) -> None:
        self._parent = parent
        self._start = float(start)
        self._span = float(end - start)

    def update(self, pct: float, message: str = "") -> None:
        clamped = max(0.0, min(100.0, float(pct)))
        mapped = self._start + (self._span * clamped / 100.0)
        self._parent.update(mapped, message)

    def log(self, message: str) -> None:
        if hasattr(self._parent, "log"):
            self._parent.log(message)

    def cancelled(self) -> bool:
        return bool(self._parent.cancelled())


def _cancelled_result(
    *,
    level: str,
    subject: str,
    theme: str,
    engine: str,
    source_name: str,
    source_chars: int,
    truncated: bool,
) -> dict[str, Any]:
    return {
        "ok": False,
        "level": level,
        "subject": subject,
        "theme": theme,
        "relpath": "",
        "theme_created": False,
        "saved": [],
        "rejected": [],
        "evaluation": None,
        "eval_error": None,
        "engine": engine,
        "source_name": source_name,
        "source_chars": source_chars,
        "truncated": truncated,
        "errors": ["Annulé"],
    }


def _build_review_card(
    card: dict[str, Any],
    theme: str,
    fmt: str,
    diff_override: str,
    valid: bool,
    error: str | None,
) -> dict[str, Any]:
    statement = latex_to_plain_display(resolve_qcmoucourt(card.get("statement", ""), answer_format=fmt))
    meta = bank_service._block_meta(card["raw_latex"])
    return {
        "id": card["qid"],
        "theme": theme,
        "latex": card["raw_latex"],
        "preview": _truncate(statement, 400),
        "is_short": bool(card.get("is_short")),
        "correct": [latex_to_plain_display(c) for c in (card.get("correct_choices") or [])],
        "wrong": [latex_to_plain_display(c) for c in (card.get("wrong_choices") or [])],
        "skill": meta["skill"],
        "diff": int(diff_override) if diff_override else meta["diff"],
        "valid": bool(valid),
        "error": error,
    }


def _save_cards_to_bank(
    reporter: Any,
    base: Path,
    *,
    clean_level: str,
    clean_subject: str,
    clean_theme: str,
    effective_domain: str,
    existing_relpath: str,
    fmt: str,
    diff_override: str,
    entries: list[tuple[str, str, str]],
    pct_start: float,
    pct_end: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str, bool]:
    """Enregistre des blocs LaTeX dans la banque et retourne ``(saved, rejected, relpath, theme_created)``."""
    from core import ai_service

    saved: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    saved_relpath = existing_relpath
    theme_created = False
    total = max(len(entries), 1)

    for index, (qid_hint, raw_latex, stmt_hint) in enumerate(entries):
        if reporter.cancelled():
            break
        pct = pct_start + (pct_end - pct_start) * index / total
        reporter.update(pct, f"Enregistrement dans la banque ({index + 1}/{len(entries)})…")

        meta_override: dict[str, Any] | None = None
        if diff_override:
            existing_meta = bank_service._block_meta(raw_latex)
            meta_override = {
                "skill": existing_meta["skill"],
                "levels": existing_meta["levels"],
                "diff": int(diff_override),
            }

        try:
            if saved_relpath:
                res = bank_service.save_question(
                    base,
                    mode="raw",
                    relpath=saved_relpath,
                    latex=raw_latex,
                    meta=meta_override,
                )
            else:
                new_target: dict[str, Any] = {
                    "level": clean_level,
                    "subject": clean_subject,
                    "theme": clean_theme,
                }
                if effective_domain:
                    new_target["domain"] = effective_domain
                res = bank_service.save_question(
                    base,
                    mode="raw",
                    new_file=new_target,
                    latex=raw_latex,
                    meta=meta_override,
                )
                saved_relpath = str(res["relpath"])
                if res.get("created_file"):
                    theme_created = True
        except bank_service.BankError as exc:
            detail = "; ".join(exc.errors) if exc.errors else str(exc)
            rejected.append({"id": qid_hint, "error": detail})
            continue

        stmt_raw = stmt_hint
        if not stmt_raw:
            parsed = ai_service.parse_questions_into_cards(res["latex"], clean_theme, set())
            if parsed:
                stmt_raw = parsed[0].get("statement", "")
        statement = latex_to_plain_display(resolve_qcmoucourt(stmt_raw, answer_format=fmt))
        saved.append(
            {
                "id": res["qid"],
                "theme": clean_theme,
                "preview": _truncate(statement),
                "latex": res["latex"],
            }
        )
    return saved, rejected, saved_relpath, theme_created


def run_express_qcm_job(
    reporter: Any,
    base_dir: Path,
    privacy_state: Any,
    *,
    course_context: str,
    source_name: str,
    source_chars: int,
    truncated: bool,
    level: str,
    subject: str,
    theme: str,
    topic: str = "",
    count: int = 6,
    answer_format: str = "qcm",
    diff: str = "",
    engine: str = "auto",
    domain: str = "",
    custom_instructions: str = "",
    validate: bool = True,
    review_only: bool = False,
    classe: str = "",
    eval_name: str = "",
    paper_format: str = "A4",
    columns: int = 2,
    two_versions: bool = False,
    anonymous_mode: bool = False,
    shuffle: bool = False,
    show_themes: bool = True,
    build_pdf: bool = True,
) -> dict[str, Any]:
    """Génère des questions depuis un cours, enrichit la banque et compile le sujet PDF."""
    from core import ai_service
    from core.compiler import find_pdflatex

    base = Path(base_dir).resolve()
    req = check_express_request(
        base,
        privacy_state,
        level=level,
        subject=subject,
        theme=theme,
        topic=topic,
        count=count,
        answer_format=answer_format,
        diff=diff,
        engine=engine,
        domain=domain,
        custom_instructions=custom_instructions,
        classe=classe,
        eval_name=eval_name,
        paper_format=paper_format,
        columns=columns,
        two_versions=two_versions,
        anonymous_mode=anonymous_mode,
        shuffle=shuffle,
        show_themes=show_themes,
        build_pdf=build_pdf,
    )

    clean_level = req["level"]
    clean_subject = req["subject"]
    clean_theme = req["theme"]
    fmt = req["format"]
    eng = req["engine"]
    target_count = req["count"]

    bank = _questions_root(base)
    native = bank_levels.native_theme_files(bank, clean_level, clean_subject, clean_theme)
    existing_path = native[0] if native else None
    existing_relpath = existing_path.relative_to(bank).as_posix() if existing_path else ""
    effective_domain = (
        bank_levels.theme_domain(bank, clean_level, clean_subject, clean_theme)
        if existing_path
        else req["domain"]
    )
    target_str = str(existing_path) if existing_path else ""

    reporter.update(5, "Préparation de la génération depuis le cours…")
    if eng in AI_REMOTE_ENGINES and privacy_state is not None:
        try:
            privacy_state.record_call(eng, "Conception · QCM express (cours)")
        except RuntimeError as exc:
            raise AIRemoteBlockedError(str(exc)) from exc

    meta_reminder = (
        "Ajoute systématiquement `% skill: <Compétence courte en français>` juste après "
        "`\\begin{question}{...}`."
    )
    if req["diff"]:
        meta_reminder += f" Niveau de difficulté visé : {req['diff']}/5."
    else:
        meta_reminder += " Ajoute aussi `% diff: <1..5>` juste après `% skill:`."
    enriched_instructions = (
        f"{req['custom_instructions']}\n{meta_reminder}".strip()
        if req["custom_instructions"]
        else meta_reminder
    )

    existing_ids = ai_service.get_all_existing_ids(str(base))
    base_start_num = ai_service.get_next_available_id_number(target_str, clean_theme) if target_str else 1
    parsed: list[dict[str, Any]] = []
    generated_summaries: list[str] = []
    seen_statements: set[str] = set()
    engine_info = eng
    max_batches = max(1, (target_count + EXPRESS_BATCH_SIZE - 1) // EXPRESS_BATCH_SIZE + 1)

    for batch_idx in range(max_batches):
        remaining = target_count - len(parsed)
        if remaining <= 0 or reporter.cancelled():
            break
        batch_count = min(EXPRESS_BATCH_SIZE, remaining)
        batch_label = (
            f"lot {batch_idx + 1} ({len(parsed)}/{target_count})"
            if target_count > EXPRESS_BATCH_SIZE
            else eng
        )
        prompt_fn = (
            ai_service.build_structured_json_prompt
            if ai_service.should_use_structured_json(req["topic"], enriched_instructions)
            else ai_service.build_generation_prompt
        )
        prompt = prompt_fn(
            req["topic"],
            clean_level,
            clean_subject,
            clean_theme,
            batch_count,
            target_path=target_str,
            doc_context=course_context,
            custom_instructions=enriched_instructions,
            question_format=fmt,
            start_num_override=base_start_num + len(parsed),
            already_generated=generated_summaries,
            domain=effective_domain,
        )

        base_pct = 12 + int(38 * len(parsed) / max(target_count, 1))
        reporter.update(min(50, base_pct), f"Génération IA depuis le cours ({batch_label})…")
        stop_hb = threading.Event()
        started_at = time.monotonic()

        def _heartbeat(
            lbl: str = batch_label,
            pct0: int = min(48, base_pct),
            ev: threading.Event = stop_hb,
            t0: float = started_at,
        ) -> None:
            while not ev.wait(2.0):
                if reporter.cancelled():
                    break
                elapsed = int(time.monotonic() - t0)
                reporter.update(min(54, pct0 + elapsed // 3), f"Génération IA depuis le cours ({lbl})… {elapsed}s")

        hb_thread = threading.Thread(target=_heartbeat, daemon=True)
        hb_thread.start()
        try:
            if eng == "ollama":
                raw = question_ai_service._run_ollama_generation(prompt, timeout=EXPRESS_TIMEOUT_S)
                engine_info = "Ollama (local)"
            else:
                legacy_albert = eng == "albert" and llm.active_profile_id() != "albert"
                result = ai_service.run_unified_ai_generation(
                    prompt,
                    engine=eng,
                    agy_model="openweight-medium" if legacy_albert else None,
                    timeout_seconds=EXPRESS_TIMEOUT_S,
                    on_status_callback=lambda message: reporter.log(str(message)),
                )
                raw, engine_info = (result[0], str(result[1])) if isinstance(result, tuple) else (result, eng)
        finally:
            stop_hb.set()
            hb_thread.join(timeout=1.0)

        if reporter.cancelled():
            return _cancelled_result(
                level=clean_level,
                subject=clean_subject,
                theme=clean_theme,
                engine=engine_info,
                source_name=source_name,
                source_chars=source_chars,
                truncated=truncated,
            )

        batch_cards = ai_service.parse_ai_response_into_cards(
            str(raw or ""),
            clean_theme,
            existing_ids,
            default_format=fmt,
            level=clean_level,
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
            existing_ids.add(card["qid"])
            parsed.append(card)
            added_in_batch += 1
            snippet = stmt_plain[:87] + "…" if len(stmt_plain) > 90 else stmt_plain
            generated_summaries.append(f"{card['qid']}: {snippet}")
            if len(parsed) >= target_count:
                break
        if added_in_batch == 0:
            break

    if reporter.cancelled():
        return _cancelled_result(
            level=clean_level,
            subject=clean_subject,
            theme=clean_theme,
            engine=engine_info,
            source_name=source_name,
            source_chars=source_chars,
            truncated=truncated,
        )

    parsed = parsed[:target_count]
    can_sandbox = (
        validate
        and find_pdflatex() is not None
        and app_file(base, "src", "preamble.tex").is_file()
        and app_file(base, "core").is_dir()
    )

    review_cards: list[dict[str, Any]] = []
    valid_entries: list[tuple[str, str, str]] = []
    rejected: list[dict[str, Any]] = []
    val_end = 95.0 if review_only else 70.0

    for index, card in enumerate(parsed):
        if reporter.cancelled():
            return _cancelled_result(
                level=clean_level,
                subject=clean_subject,
                theme=clean_theme,
                engine=engine_info,
                source_name=source_name,
                source_chars=source_chars,
                truncated=truncated,
            )
        pct = 55 + (val_end - 55) * index / max(len(parsed), 1)
        reporter.update(pct, f"Validation des questions ({index + 1}/{len(parsed)})…")

        valid, err_msg = question_ai_service._structural_check(card, fmt)
        if valid and can_sandbox:
            ok_sb, err_sb = ai_service.validate_questions_sandbox(
                str(base), card["raw_latex"], clean_theme, short_answer_mode=fmt == "short"
            )
            valid = bool(ok_sb)
            err_msg = None if ok_sb else _tail(str(err_sb or "Erreur LaTeX."))
        if review_only:
            review_cards.append(_build_review_card(card, clean_theme, fmt, req["diff"], valid, err_msg))
        elif valid:
            valid_entries.append((card["qid"], card["raw_latex"], card.get("statement", "")))
        else:
            rejected.append({"id": card["qid"], "error": err_msg or "Question invalide."})

    if review_only:
        if not review_cards:
            reporter.update(100, "Aucune question générée.")
            return {
                "ok": False,
                "review_only": True,
                "level": clean_level,
                "subject": clean_subject,
                "domain": effective_domain,
                "theme": clean_theme,
                "answer_format": fmt,
                "diff": req["diff"],
                "cards": [],
                "engine": engine_info,
                "source_name": source_name,
                "source_chars": source_chars,
                "truncated": truncated,
                "errors": ["L'IA n'a renvoyé aucune question exploitable."],
            }
        valid_cnt = sum(1 for c in review_cards if c["valid"])
        reporter.update(
            100,
            f"{len(review_cards)} question(s) générée(s) ({valid_cnt} valide(s)) — à relire avant ajout.",
        )
        return {
            "ok": True,
            "review_only": True,
            "level": clean_level,
            "subject": clean_subject,
            "domain": effective_domain,
            "theme": clean_theme,
            "answer_format": fmt,
            "diff": req["diff"],
            "cards": review_cards,
            "engine": engine_info,
            "source_name": source_name,
            "source_chars": source_chars,
            "truncated": truncated,
            "errors": [],
        }

    saved, save_rejected, saved_relpath, theme_created = _save_cards_to_bank(
        reporter,
        base,
        clean_level=clean_level,
        clean_subject=clean_subject,
        clean_theme=clean_theme,
        effective_domain=effective_domain,
        existing_relpath=existing_relpath,
        fmt=fmt,
        diff_override=req["diff"],
        entries=valid_entries,
        pct_start=70.0,
        pct_end=80.0,
    )
    rejected.extend(save_rejected)

    if not saved:
        reporter.update(100, "Aucune question valide enregistrée dans la banque.")
        err_list = [r["error"] for r in rejected[:3]] or ["L'IA n'a renvoyé aucune question exploitable."]
        return {
            "ok": False,
            "level": clean_level,
            "subject": clean_subject,
            "theme": clean_theme,
            "relpath": saved_relpath,
            "theme_created": theme_created,
            "saved": [],
            "rejected": rejected,
            "evaluation": None,
            "eval_error": None,
            "engine": engine_info,
            "source_name": source_name,
            "source_chars": source_chars,
            "truncated": truncated,
            "errors": err_list,
        }

    evaluation: dict[str, Any] | None = None
    eval_error: str | None = None
    if req["build_pdf"]:
        selected_questions = [{"theme": clean_theme, "id": s["id"], "ab": "AB"} for s in saved]
        try:
            evaluation = conception_service.generate_evaluation_job(
                _SubReporter(reporter, 80, 100),
                base,
                classe=req["classe"],
                level=clean_level,
                subject=clean_subject,
                selected_questions=selected_questions,
                eval_name=req["eval_name"],
                answer_format=fmt,
                columns=req["columns"],
                paper_format=req["paper_format"],
                two_versions=req["two_versions"],
                anonymous_mode=req["anonymous_mode"],
                shuffle=req["shuffle"],
                show_themes=req["show_themes"],
            )
        except ConceptionError as exc:
            eval_error = str(exc)

    msg = f"{len(saved)} question(s) ajoutée(s) à la banque ({clean_theme})"
    if evaluation and evaluation.get("ok"):
        msg += f" · Sujet PDF prêt ({evaluation.get('eval_name', req['eval_name'])})"
    elif eval_error:
        msg += f" · Sujet PDF non généré : {eval_error}"
    reporter.update(100, msg)

    return {
        "ok": True,
        "level": clean_level,
        "subject": clean_subject,
        "theme": clean_theme,
        "relpath": saved_relpath,
        "theme_created": theme_created,
        "saved": saved,
        "rejected": rejected,
        "evaluation": evaluation,
        "eval_error": eval_error,
        "engine": engine_info,
        "source_name": source_name,
        "source_chars": source_chars,
        "truncated": truncated,
        "errors": [],
    }


def finalize_express_qcm_job(
    reporter: Any,
    base_dir: Path,
    *,
    level: str,
    subject: str,
    theme: str,
    cards: list[dict[str, Any]],
    domain: str = "",
    answer_format: str = "qcm",
    diff: str = "",
    classe: str = "",
    eval_name: str = "",
    paper_format: str = "A4",
    columns: int = 2,
    two_versions: bool = False,
    anonymous_mode: bool = False,
    shuffle: bool = False,
    show_themes: bool = True,
    build_pdf: bool = True,
) -> dict[str, Any]:
    """Enregistre les questions relues/cochées dans la banque et compile le sujet PDF si demandé."""
    base = Path(base_dir).resolve()
    if not isinstance(cards, list) or not cards or len(cards) > EXPRESS_MAX_COUNT:
        raise ConceptionError(f"Sélectionnez entre 1 et {EXPRESS_MAX_COUNT} question(s) à enregistrer.")

    req = check_express_request(
        base,
        None,
        level=level,
        subject=subject,
        theme=theme,
        count=len(cards),
        answer_format=answer_format,
        diff=diff,
        engine="ollama",
        domain=domain,
        classe=classe,
        eval_name=eval_name,
        paper_format=paper_format,
        columns=columns,
        two_versions=two_versions,
        anonymous_mode=anonymous_mode,
        shuffle=shuffle,
        show_themes=show_themes,
        build_pdf=build_pdf,
    )

    clean_level = req["level"]
    clean_subject = req["subject"]
    clean_theme = req["theme"]
    fmt = req["format"]

    bank = _questions_root(base)
    native = bank_levels.native_theme_files(bank, clean_level, clean_subject, clean_theme)
    existing_path = native[0] if native else None
    existing_relpath = existing_path.relative_to(bank).as_posix() if existing_path else ""
    effective_domain = (
        bank_levels.theme_domain(bank, clean_level, clean_subject, clean_theme)
        if existing_path
        else req["domain"]
    )

    entries: list[tuple[str, str, str]] = []
    for idx, item in enumerate(cards, start=1):
        qid_hint = str((item or {}).get("id") or f"{clean_theme}-{idx:02d}")
        latex_raw = str((item or {}).get("latex") or "")
        entries.append((qid_hint, latex_raw, ""))

    saved, rejected, saved_relpath, theme_created = _save_cards_to_bank(
        reporter,
        base,
        clean_level=clean_level,
        clean_subject=clean_subject,
        clean_theme=clean_theme,
        effective_domain=effective_domain,
        existing_relpath=existing_relpath,
        fmt=fmt,
        diff_override=req["diff"],
        entries=entries,
        pct_start=5.0,
        pct_end=65.0,
    )

    if not saved:
        reporter.update(100, "Aucune question valide enregistrée dans la banque.")
        err_list = [r["error"] for r in rejected[:3]] or ["Aucune question valide."]
        return {
            "ok": False,
            "level": clean_level,
            "subject": clean_subject,
            "theme": clean_theme,
            "relpath": saved_relpath,
            "theme_created": theme_created,
            "saved": [],
            "rejected": rejected,
            "evaluation": None,
            "eval_error": None,
            "errors": err_list,
        }

    evaluation: dict[str, Any] | None = None
    eval_error: str | None = None
    if req["build_pdf"]:
        selected_questions = [{"theme": clean_theme, "id": s["id"], "ab": "AB"} for s in saved]
        try:
            evaluation = conception_service.generate_evaluation_job(
                _SubReporter(reporter, 65, 100),
                base,
                classe=req["classe"],
                level=clean_level,
                subject=clean_subject,
                selected_questions=selected_questions,
                eval_name=req["eval_name"],
                answer_format=fmt,
                columns=req["columns"],
                paper_format=req["paper_format"],
                two_versions=req["two_versions"],
                anonymous_mode=req["anonymous_mode"],
                shuffle=req["shuffle"],
                show_themes=req["show_themes"],
            )
        except ConceptionError as exc:
            eval_error = str(exc)

    msg = f"{len(saved)} question(s) ajoutée(s) à la banque ({clean_theme})"
    if evaluation and evaluation.get("ok"):
        msg += f" · Sujet PDF prêt ({evaluation.get('eval_name', req['eval_name'])})"
    elif eval_error:
        msg += f" · Sujet PDF non généré : {eval_error}"
    reporter.update(100, msg)

    return {
        "ok": True,
        "level": clean_level,
        "subject": clean_subject,
        "theme": clean_theme,
        "relpath": saved_relpath,
        "theme_created": theme_created,
        "saved": saved,
        "rejected": rejected,
        "evaluation": evaluation,
        "eval_error": eval_error,
        "errors": [],
    }
