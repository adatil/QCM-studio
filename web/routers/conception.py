# SPDX-License-Identifier: AGPL-3.0-or-later
"""Écran Conception : navigation dans la banque de questions et aperçu PDF (WebP)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from web.services import conception_service as svc
from web.services.conception_service import ConceptionError

router = APIRouter(tags=["conception"])

COMPILE_LABEL = "Aperçu PDF"
LOUPE_LABEL = "Loupe question"
AI_LABEL = "Génération IA"
DETAILED_LABEL = "Corrigé détaillé (IA)"
DETAILED_RECOMPILE_LABEL = "Recompilation du corrigé détaillé"
IMMUTABLE_CACHE = "private, max-age=31536000, immutable"


class QuestionRef(BaseModel):
    theme: str = Field(min_length=1, max_length=100)
    id: str = Field(min_length=1, max_length=120)
    ab: Literal["A", "B", "AB"] = "AB"


class CompileRequest(BaseModel):
    level: str = Field(min_length=1, max_length=100)
    subject: str = Field(min_length=1, max_length=100)
    questions: list[QuestionRef] = Field(min_length=1, max_length=svc.MAX_QUESTIONS)
    answer_format: Literal["qcm", "short"] = "qcm"
    columns: int = Field(default=2, ge=1, le=2)
    show_themes: bool = True
    is_solution: bool = False


class LoupeRequest(BaseModel):
    level: str = Field(min_length=1, max_length=100)
    subject: str = Field(min_length=1, max_length=100)
    theme: str = Field(min_length=1, max_length=100)
    id: str = Field(min_length=1, max_length=120)
    answer_format: Literal["qcm", "short"] = "qcm"
    is_solution: bool = False


class GenerateRequest(BaseModel):
    classe: str = Field(min_length=1, max_length=100)
    level: str = Field(min_length=1, max_length=100)
    subject: str = Field(min_length=1, max_length=100)
    questions: list[QuestionRef] = Field(min_length=1, max_length=svc.MAX_QUESTIONS)
    eval_name: str = Field(default="", max_length=120)
    answer_format: Literal["qcm", "short"] = "qcm"
    columns: int = Field(default=2, ge=1, le=2)
    paper_format: Literal["A4", "A5"] = "A4"
    two_versions: bool = False
    split_manual_ab: bool = False
    anonymous_mode: bool = False
    shuffle: bool = False
    show_themes: bool = True


class TirageRequest(BaseModel):
    level: str = Field(min_length=1, max_length=100)
    subject: str = Field(min_length=1, max_length=100)
    theme_counts: dict[str, int]
    answer_format: Literal["qcm", "short"] = "qcm"
    bank_source: Literal["all", "static", "dynamic"] = "all"
    seed: int | None = None
    exclude_qids: list[str] = Field(default_factory=list, max_length=2000)
    exclude_class: str | None = Field(default=None, min_length=1, max_length=100)


class QuestionLevelsRequest(BaseModel):
    level: str = Field(min_length=1, max_length=100)
    subject: str = Field(min_length=1, max_length=100)
    theme: str = Field(min_length=1, max_length=100)
    qid: str = Field(min_length=1, max_length=120)
    levels: list[str] = Field(min_length=1, max_length=12)


class AIGenerateRequest(BaseModel):
    topic: str = Field(min_length=1, max_length=svc.AI_TOPIC_MAX)
    level: str = Field(min_length=1, max_length=100)
    subject: str = Field(min_length=1, max_length=100)
    theme: str = Field(min_length=1, max_length=100)
    count: int = Field(default=3, ge=1, le=svc.AI_MAX_COUNT)
    answer_format: Literal["qcm", "short"] = "qcm"
    # Profils OpenAI-compatibles (core.llm_openai_compat) + CLI avancés (claude / agy)
    engine: Literal[
        "auto", "ollama", "lmstudio", "albert", "mistral", "openai", "custom", "claude", "agy"
    ] = "auto"
    validate_latex: bool = True


class DetailedSolutionRequest(BaseModel):
    engine: Literal[
        "auto", "ollama", "lmstudio", "albert", "mistral", "openai", "custom", "claude", "agy"
    ] = "auto"
    detail_level: Literal["standard", "approfondi", "concis"] = "standard"
    include_tips: bool = True
    explain_distractors: bool = False
    custom_instructions: str = Field(default="", max_length=svc.DETAILED_CUSTOM_MAX)


class DetailedRecompileRequest(BaseModel):
    tex: str = Field(min_length=1, max_length=svc.DETAILED_TEX_MAX)


class AISaveRequest(BaseModel):
    level: str = Field(min_length=1, max_length=100)
    subject: str = Field(min_length=1, max_length=100)
    theme: str = Field(min_length=1, max_length=100)
    latex: str = Field(min_length=1, max_length=svc.AI_BLOCK_MAX)


def _base_dir(request: Request) -> Path:
    return request.app.state.base_dir


def _preview_dir(request: Request) -> Path:
    return request.app.state.preview_dir


def _is_htmx(request: Request) -> bool:
    return request.headers.get("hx-request", "").lower() == "true"


def _render(request: Request, template: str, context: dict[str, Any], **kwargs: Any) -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(request, template, context, **kwargs)


def _bad_request(exc: ConceptionError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


def _safe_subjects(base: Path, level: str) -> list[str]:
    try:
        return svc.list_subjects(base, level) if level else []
    except ConceptionError:
        return []


def _safe_themes(base: Path, level: str, subject: str) -> list[dict[str, Any]]:
    try:
        return svc.list_themes(base, level, subject) if level and subject else []
    except ConceptionError:
        return []


# --------------------------------------------------------------------------- page


@router.get("/conception", response_class=HTMLResponse, include_in_schema=False)
async def conception_page(request: Request) -> HTMLResponse:
    from web.app import NAV_ITEMS

    base = _base_dir(request)
    levels = svc.list_levels(base)
    level = levels[0] if levels else ""
    subjects = _safe_subjects(base, level)
    # Matière initiale : la première qui contient des thèmes.
    subject, themes = (subjects[0] if subjects else ""), []
    for candidate in subjects:
        found = _safe_themes(base, level, candidate)
        if found:
            subject, themes = candidate, found
            break
    classes = svc.list_available_classes(base)
    return _render(
        request,
        "pages/conception.html",
        {
            "nav_items": NAV_ITEMS,
            "active": "conception",
            "page_title": "Conception",
            "classes": classes,
            "levels": levels,
            "level": level,
            "subjects": subjects,
            "subject": subject,
            "themes": themes,
            # Profil OpenAI-compatible actif (Paramètres) avec son étiquette RGPD, ou None
            "llm_profile": await run_in_threadpool(svc.active_llm_profile),
            # Évaluations déjà générées (corrigé détaillé IA pour Pronote)
            "generated_evals": await run_in_threadpool(svc.list_generated_evaluations, base),
        },
    )


# --------------------------------------------------------------------------- banque de questions


@router.get("/api/conception/matieres")
async def api_subjects(request: Request, level: str = "") -> Response:
    base = _base_dir(request)
    try:
        subjects = svc.list_subjects(base, level) if level else []
    except ConceptionError as exc:
        raise _bad_request(exc) from exc
    if _is_htmx(request):
        response = _render(request, "partials/subjects_options.html", {"subjects": subjects})
        response.headers["HX-Trigger-After-Settle"] = "amc-subjects-loaded"
        return response
    return JSONResponse({"level": level, "subjects": subjects})


@router.get("/api/conception/themes")
async def api_themes(request: Request, level: str = "", subject: str = "") -> Response:
    base = _base_dir(request)
    try:
        themes = svc.list_themes(base, level, subject) if level and subject else []
    except ConceptionError as exc:
        raise _bad_request(exc) from exc
    if _is_htmx(request):
        return _render(request, "partials/themes_list.html", {"themes": themes, "reset_questions": True})
    return JSONResponse({"level": level, "subject": subject, "themes": themes})


@router.get("/api/conception/questions")
async def api_questions(
    request: Request,
    level: str = "",
    subject: str = "",
    theme: str = "",
    answer_format: str = "qcm",
) -> Response:
    base = _base_dir(request)
    try:
        questions = svc.list_questions(base, level, subject, theme, answer_format) if theme else []
    except ConceptionError as exc:
        raise _bad_request(exc) from exc
    if _is_htmx(request):
        return _render(
            request,
            "partials/questions_list.html",
            {"questions": questions, "theme": theme, "answer_format": answer_format},
        )
    return JSONResponse({"theme": theme, "answer_format": answer_format, "questions": questions})


@router.get("/api/conception/recherche")
async def api_search_questions(
    request: Request,
    level: str | None = None,
    subject: str | None = None,
    theme: str | None = None,
    skill: str | None = None,
    diff: str | None = None,
    answer_format: Literal["qcm", "short"] | None = None,
    q: str | None = None,
    exclude_class: str | None = None,
    limit: int = 200,
) -> JSONResponse:
    """Recherche multi-critères dans toute la banque (index ``studio.db``)."""
    try:
        questions = await run_in_threadpool(
            svc.search_questions,
            _base_dir(request),
            level=level or None,
            subject=subject or None,
            theme=theme or None,
            skill=skill or None,
            diff=diff or None,
            answer_format=answer_format,
            text=q or None,
            exclude_class=exclude_class or None,
            limit=limit,
        )
    except ConceptionError as exc:
        raise _bad_request(exc) from exc
    return JSONResponse({"count": len(questions), "questions": questions})


# --------------------------------------------------------------------------- aperçu PDF


@router.post("/api/conception/compiler", status_code=202)
async def api_compile(request: Request, payload: CompileRequest) -> JSONResponse:
    base = _base_dir(request)
    questions = [q.model_dump() for q in payload.questions]
    try:
        svc.resolve_selection(base, payload.level, payload.subject, questions)
    except ConceptionError as exc:
        raise _bad_request(exc) from exc
    job_id = request.app.state.job_manager.submit(
        svc.compile_preview_pdf,
        base,
        _preview_dir(request),
        payload.level,
        payload.subject,
        questions,
        answer_format=payload.answer_format,
        columns=payload.columns,
        show_themes=payload.show_themes,
        is_solution=payload.is_solution,
        label=COMPILE_LABEL,
    )
    headers = {}
    if _is_htmx(request):
        headers["HX-Trigger"] = json.dumps({"amc:job": {"id": job_id, "label": COMPILE_LABEL}})
    return JSONResponse({"job_id": job_id}, status_code=202, headers=headers)


@router.post("/api/conception/loupe", status_code=202)
async def api_loupe(request: Request, payload: LoupeRequest) -> JSONResponse:
    """Aperçu d'une question seule : 200 si déjà en cache, sinon 202 + tâche suivie en SSE."""
    args = (
        _base_dir(request),
        _preview_dir(request),
        payload.level,
        payload.subject,
        payload.theme,
        payload.id,
    )
    options = {"answer_format": payload.answer_format, "is_solution": payload.is_solution}
    try:
        cached = await run_in_threadpool(svc.find_cached_loupe, *args, **options)
    except ConceptionError as exc:
        raise _bad_request(exc) from exc
    if cached is not None:
        return JSONResponse(
            {
                "cached": True,
                "ok": True,
                "rev": cached["rev"],
                "page_count": int(cached.get("page_count", 0)),
                "question_id": payload.id,
                "theme": payload.theme,
            }
        )
    job_id = request.app.state.job_manager.submit(
        svc.compile_question_loupe, *args, label=LOUPE_LABEL, **options
    )
    headers = {}
    if _is_htmx(request):
        headers["HX-Trigger"] = json.dumps({"amc:job": {"id": job_id, "label": LOUPE_LABEL}})
    return JSONResponse({"cached": False, "job_id": job_id}, status_code=202, headers=headers)


@router.get("/api/conception/apercu/{rev}/meta")
async def api_preview_meta(request: Request, rev: str) -> Response:
    try:
        meta = svc.read_preview_meta(_preview_dir(request), rev)
    except ConceptionError as exc:
        raise HTTPException(status_code=404, detail="Aperçu introuvable") from exc
    if meta is None:
        raise HTTPException(status_code=404, detail="Aperçu introuvable")
    data = {
        "rev": rev,
        "page_count": int(meta.get("page_count", 0)),
        "ok": bool(meta.get("ok")),
        "errors": list(meta.get("errors", [])),
        "log": str(meta.get("log", "")),
    }
    if _is_htmx(request):
        return _render(request, "partials/preview_panel.html", {"preview": data})
    return JSONResponse(data)


@router.get("/api/conception/apercu/{rev}/pages/{page}.webp")
async def api_preview_page(request: Request, rev: str, page: int) -> FileResponse:
    try:
        path = svc.get_preview_page_path(_preview_dir(request), rev, page)
    except ConceptionError as exc:
        raise HTTPException(status_code=404, detail="Page introuvable") from exc
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Page introuvable")
    return FileResponse(path, media_type="image/webp", headers={"Cache-Control": IMMUTABLE_CACHE})


@router.post("/api/conception/generer", status_code=202)
async def api_generate_evaluation(request: Request, payload: GenerateRequest) -> JSONResponse:
    """Lance la génération complète d'une évaluation (sujet PDF + corrigé + archivage)."""
    base = _base_dir(request)
    selected = [q.model_dump() for q in payload.questions]
    try:
        svc.resolve_selection(base, payload.level, payload.subject, selected)
    except ConceptionError as exc:
        raise _bad_request(exc) from exc

    job_id = request.app.state.job_manager.submit(
        svc.generate_evaluation_job,
        base,
        label=f"Génération · {payload.classe}",
        classe=payload.classe,
        level=payload.level,
        subject=payload.subject,
        selected_questions=selected,
        eval_name=payload.eval_name,
        answer_format=payload.answer_format,
        columns=payload.columns,
        paper_format=payload.paper_format,
        two_versions=payload.two_versions,
        split_manual_ab=payload.split_manual_ab,
        anonymous_mode=payload.anonymous_mode,
        shuffle=payload.shuffle,
        show_themes=payload.show_themes,
    )
    return JSONResponse({"job_id": job_id}, status_code=202)


@router.post("/api/conception/tirage")
async def api_random_draw(request: Request, payload: TirageRequest) -> JSONResponse:
    """Tirage aléatoire de ``N`` questions compatibles par thème (statiques et/ou dynamiques 🎲)."""
    try:
        questions = await run_in_threadpool(
            svc.pick_random_questions,
            _base_dir(request),
            payload.level,
            payload.subject,
            payload.theme_counts,
            answer_format=payload.answer_format,
            bank_source=payload.bank_source,
            seed=payload.seed,
            exclude_qids=payload.exclude_qids,
            exclude_class=payload.exclude_class,
        )
    except ConceptionError as exc:
        raise _bad_request(exc) from exc
    requested = sum(max(n, 0) for n in payload.theme_counts.values())
    return JSONResponse({"questions": questions, "requested": requested, "drawn": len(questions)})


@router.patch("/api/conception/question/niveaux")
async def api_update_question_levels(request: Request, payload: QuestionLevelsRequest) -> JSONResponse:
    """Met à jour le tag ``% niveaux:`` d'une question statique dans son fichier ``.tex``."""
    try:
        res = await run_in_threadpool(
            svc.update_question_levels,
            _base_dir(request),
            payload.level,
            payload.subject,
            payload.theme,
            payload.qid,
            payload.levels,
        )
    except ConceptionError as exc:
        raise _bad_request(exc) from exc
    return JSONResponse(res)


@router.post("/api/conception/ia/generer", status_code=202)
async def api_ai_generate(request: Request, payload: AIGenerateRequest) -> JSONResponse:
    """Génération IA de questions (tâche suivie en SSE) ; respecte le verrou « local uniquement »."""
    base = _base_dir(request)
    privacy_state = request.app.state.privacy_state
    options = {
        "topic": payload.topic,
        "level": payload.level,
        "subject": payload.subject,
        "theme": payload.theme,
        "count": payload.count,
        "answer_format": payload.answer_format,
        "engine": payload.engine,
    }
    try:
        svc.check_ai_request(base, privacy_state, **options)
    except svc.AIRemoteBlockedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ConceptionError as exc:
        raise _bad_request(exc) from exc
    job_id = request.app.state.job_manager.submit(
        svc.generate_ai_questions_job,
        base,
        privacy_state,
        label=AI_LABEL,
        validate=payload.validate_latex,
        **options,
    )
    headers = {}
    if _is_htmx(request):
        headers["HX-Trigger"] = json.dumps({"amc:job": {"id": job_id, "label": AI_LABEL}})
    return JSONResponse({"job_id": job_id}, status_code=202, headers=headers)


@router.post("/api/conception/ia/enregistrer")
async def api_ai_save(request: Request, payload: AISaveRequest) -> JSONResponse:
    """Ajoute une question générée (relue) à la banque active ``<banque>/<niveau>/<matière>/<thème>.tex``."""
    try:
        result = await run_in_threadpool(
            svc.save_generated_question,
            _base_dir(request),
            payload.level,
            payload.subject,
            payload.theme,
            payload.latex,
        )
    except ConceptionError as exc:
        raise _bad_request(exc) from exc
    return JSONResponse(result)


@router.get("/api/conception/evaluations/{eval_id}/pdf/{kind}")
async def api_download_generated_pdf(request: Request, eval_id: str, kind: str) -> FileResponse:
    from web.services.correction_service import CorrectionError, CorrectionNotFoundError

    try:
        path = await run_in_threadpool(svc.resolve_generated_pdf, _base_dir(request), eval_id, kind)
    except (ConceptionError, CorrectionNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except CorrectionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return FileResponse(
        path,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{path.name}"', "Cache-Control": "no-store"},
    )


# --------------------------------------------------------------------------- corrigé détaillé (IA) pour Pronote


def _job_headers(request: Request, job_id: str, label: str) -> dict[str, str]:
    if _is_htmx(request):
        return {"HX-Trigger": json.dumps({"amc:job": {"id": job_id, "label": label}})}
    return {}


@router.get("/api/conception/evaluations")
async def api_generated_evaluations(request: Request) -> JSONResponse:
    """Évaluations générées (identifiant + libellé), pour le corrigé détaillé."""
    evals = await run_in_threadpool(svc.list_generated_evaluations, _base_dir(request))
    return JSONResponse({"evaluations": evals})


@router.get("/api/conception/evaluations/{eval_id}/corrige-detaille")
async def api_detailed_read(request: Request, eval_id: str) -> JSONResponse:
    """Code LaTeX existant du corrigé détaillé (éditable) et présence du PDF."""
    from web.services.correction_service import CorrectionNotFoundError

    try:
        data = await run_in_threadpool(svc.read_detailed_solution, _base_dir(request), eval_id)
    except CorrectionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConceptionError as exc:
        raise _bad_request(exc) from exc
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@router.post("/api/conception/evaluations/{eval_id}/corrige-detaille", status_code=202)
async def api_detailed_generate(request: Request, eval_id: str, payload: DetailedSolutionRequest) -> JSONResponse:
    """Rédaction IA + compilation du corrigé détaillé A4 (tâche SSE) ; respecte le verrou « local uniquement »."""
    from web.services.correction_service import CorrectionNotFoundError

    base = _base_dir(request)
    privacy_state = request.app.state.privacy_state
    options = {
        "eval_id": eval_id,
        "engine": payload.engine,
        "detail_level": payload.detail_level,
        "custom_instructions": payload.custom_instructions,
    }
    try:
        await run_in_threadpool(svc.check_detailed_solution_request, base, privacy_state, **options)
    except svc.AIRemoteBlockedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except CorrectionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConceptionError as exc:
        raise _bad_request(exc) from exc
    job_id = request.app.state.job_manager.submit(
        svc.generate_detailed_solution_job,
        base,
        privacy_state,
        label=DETAILED_LABEL,
        include_tips=payload.include_tips,
        explain_distractors=payload.explain_distractors,
        **options,
    )
    return JSONResponse({"job_id": job_id}, status_code=202, headers=_job_headers(request, job_id, DETAILED_LABEL))


@router.post("/api/conception/evaluations/{eval_id}/corrige-detaille/recompiler", status_code=202)
async def api_detailed_recompile(request: Request, eval_id: str, payload: DetailedRecompileRequest) -> JSONResponse:
    """Recompile le LaTeX édité du corrigé détaillé, sans relancer l'IA."""
    from web.services.correction_service import CorrectionNotFoundError

    base = _base_dir(request)
    try:
        await run_in_threadpool(svc.read_detailed_solution, base, eval_id)
    except CorrectionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConceptionError as exc:
        raise _bad_request(exc) from exc
    job_id = request.app.state.job_manager.submit(
        svc.recompile_detailed_solution_job,
        base,
        label=DETAILED_RECOMPILE_LABEL,
        eval_id=eval_id,
        tex=payload.tex,
    )
    return JSONResponse(
        {"job_id": job_id}, status_code=202, headers=_job_headers(request, job_id, DETAILED_RECOMPILE_LABEL)
    )
