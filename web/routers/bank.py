# SPDX-License-Identifier: AGPL-3.0-or-later
"""Écran Banque (``/banque``) : gestion et création de questions.

Explorateur multi-critères (``studio.db``), éditeur visuel ``Question ↔ LaTeX`` et générateur IA
(tâche SSE, garde RGPD « local uniquement », enregistrement validé par le linter).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, TypeVar

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from web.services import bank_service as svc
from web.services import conception_service, mathalea_service, question_ai_service
from web.services.bank_service import BankError
from web.services.conception_service import AIRemoteBlockedError, ConceptionError

router = APIRouter(tags=["banque"])

NO_STORE = {"Cache-Control": "no-store"}
AI_LABEL = "Génération IA"
T = TypeVar("T")


class ChoiceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(default="", max_length=600)
    correct: bool = False


class QuestionInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(default="", max_length=120)
    theme: str = Field(default="", max_length=100)
    qtype: Literal["qcm", "questionmult", "short"] = "qcm"
    stem: str = Field(default="", max_length=4000)
    choices: list[ChoiceInput] = Field(default_factory=list, max_length=12)
    short_answers: list[str] = Field(default_factory=list, max_length=8)
    skill: str = Field(default="", max_length=120)
    levels: list[str] = Field(default_factory=list, max_length=12)
    diff: int | None = Field(default=None, ge=1, le=5)
    origin: str = Field(default="", max_length=40)


class MetaInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill: str = Field(default="", max_length=120)
    levels: list[str] = Field(default_factory=list, max_length=12)
    diff: int | None = Field(default=None, ge=1, le=5)


class NewFileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: str = Field(min_length=1, max_length=100)
    subject: str = Field(min_length=1, max_length=100)
    theme: str = Field(min_length=1, max_length=100)


class SaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["visual", "raw"]
    relpath: str | None = Field(default=None, max_length=svc.RELPATH_MAX)
    original_qid: str | None = Field(default=None, max_length=120)
    new_file: NewFileInput | None = None
    question: QuestionInput | None = None
    latex: str | None = Field(default=None, max_length=svc.LATEX_MAX)
    meta: MetaInput | None = None
    snippets: dict[str, str] | None = Field(default=None, max_length=svc.MAX_PENDING_SNIPPETS)


class AnalyseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    latex: str = Field(min_length=1, max_length=svc.LATEX_MAX)
    theme: str | None = Field(default=None, max_length=100)
    relpath: str | None = Field(default=None, max_length=svc.RELPATH_MAX)
    snippets: dict[str, str] | None = Field(default=None, max_length=svc.MAX_PENDING_SNIPPETS)


class AIGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str = Field(min_length=1, max_length=question_ai_service.AI_TOPIC_MAX)
    level: str = Field(min_length=1, max_length=100)
    subject: str = Field(min_length=1, max_length=100)
    theme: str = Field(min_length=1, max_length=100)
    count: int = Field(default=3, ge=1, le=question_ai_service.AI_MAX_COUNT)
    answer_format: Literal["qcm", "short"] = "qcm"
    # Profils OpenAI-compatibles (core.llm_openai_compat) + CLI avancés (claude / agy)
    engine: Literal[
        "auto", "ollama", "lmstudio", "albert", "mistral", "openai", "custom", "claude", "agy"
    ] = "auto"
    validate_latex: bool = True


class AISaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: str = Field(min_length=1, max_length=100)
    subject: str = Field(min_length=1, max_length=100)
    theme: str = Field(min_length=1, max_length=100)
    latex: str = Field(min_length=1, max_length=svc.LATEX_MAX)


class SubjectInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=1, max_length=80)
    label: str = Field(default="", max_length=80)


class SharedDocQuestionInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    qtype: Literal["qcm", "questionmult", "short"] = "qcm"
    stem: str = Field(min_length=1, max_length=2000)
    choices: list[ChoiceInput] = Field(default_factory=list, max_length=12)
    short_answers: list[str] = Field(default_factory=list, max_length=8)
    skill: str = Field(default="", max_length=120)
    diff: int | None = Field(default=None, ge=1, le=5)


class SharedDocumentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc_title: str = Field(default="", max_length=100)
    doc_text: str = Field(min_length=1, max_length=3000)
    doc_id: str = Field(default="", max_length=100)
    relpath: str | None = Field(default=None, max_length=svc.RELPATH_MAX)
    new_file: NewFileInput | None = None
    levels: list[str] = Field(default_factory=list, max_length=12)
    diff: int | None = Field(default=None, ge=1, le=5)
    skill: str = Field(default="", max_length=120)
    questions: list[SharedDocQuestionInput] = Field(min_length=2, max_length=10)


class MathaleaSuggestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ref: str = Field(default="", max_length=60)
    titre: str = Field(default="", max_length=200)
    theme_code: str = Field(default="", max_length=60)
    theme_label: str = Field(default="", max_length=200)
    bank_level: str = Field(default="2nde", max_length=40)


class MathaleaGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    uuid: str = Field(default="", max_length=40)
    ref: str = Field(default="", max_length=60)
    titre: str = Field(default="", max_length=200)
    level: str = Field(min_length=1, max_length=100)
    subject: str = Field(min_length=1, max_length=100)
    theme: str = Field(min_length=1, max_length=100)
    relpath: str | None = Field(default=None, max_length=svc.RELPATH_MAX)
    skill: str = Field(default="", max_length=120)
    count: int = Field(default=3, ge=1, le=mathalea_service.MATHALEA_MAX_COUNT)
    seed: str = Field(default="", max_length=32)
    qcm_mode_s3: bool = False
    # Compilation pdflatex de chaque carte avant import (désactivable explicitement, ex. tests).
    validate_latex: bool = True
    raw_tex: str | None = Field(default=None, max_length=mathalea_service.MATHALEA_RAW_MAX)


class MathaleaSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: str = Field(min_length=1, max_length=100)
    subject: str = Field(min_length=1, max_length=100)
    theme: str = Field(min_length=1, max_length=100)
    relpath: str | None = Field(default=None, max_length=svc.RELPATH_MAX)
    skill: str = Field(default="", max_length=120)
    latex: str = Field(min_length=1, max_length=svc.LATEX_MAX)


class DuplicateQuestionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    relpath: str = Field(min_length=1, max_length=svc.RELPATH_MAX)
    qid: str = Field(min_length=1, max_length=120)
    target_relpath: str | None = Field(default=None, max_length=svc.RELPATH_MAX)
    new_qid: str | None = Field(default=None, max_length=120)


class MoveQuestionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    relpath: str = Field(min_length=1, max_length=svc.RELPATH_MAX)
    qid: str = Field(min_length=1, max_length=120)
    target_relpath: str | None = Field(default=None, max_length=svc.RELPATH_MAX)
    new_file: NewFileInput | None = None


class BulkItemInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    relpath: str = Field(min_length=1, max_length=svc.RELPATH_MAX)
    qid: str = Field(min_length=1, max_length=120)


class BulkQuestionsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["delete", "tag", "move"]
    items: list[BulkItemInput] = Field(min_length=1, max_length=200)
    target_relpath: str | None = Field(default=None, max_length=svc.RELPATH_MAX)
    new_file: NewFileInput | None = None
    set_skill: bool = False
    skill: str = Field(default="", max_length=120)
    set_levels: bool = False
    levels: list[str] = Field(default_factory=list, max_length=12)
    set_diff: bool = False
    diff: int | None = Field(default=None, ge=1, le=5)


class RenameThemeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    relpath: str = Field(min_length=1, max_length=svc.RELPATH_MAX)
    new_theme: str = Field(min_length=1, max_length=100)


class MergeThemeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_relpath: str = Field(min_length=1, max_length=svc.RELPATH_MAX)
    target_relpath: str = Field(min_length=1, max_length=svc.RELPATH_MAX)
    delete_source: bool = True


class DraftLoupeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["visual", "raw"]
    question: QuestionInput | None = None
    latex: str | None = Field(default=None, max_length=svc.LATEX_MAX)
    relpath: str | None = Field(default=None, max_length=svc.RELPATH_MAX)
    theme: str | None = Field(default=None, max_length=100)
    level: str | None = Field(default=None, max_length=100)
    subject: str | None = Field(default=None, max_length=100)
    snippets: dict[str, str] | None = Field(default=None, max_length=svc.MAX_PENDING_SNIPPETS)


def _base_dir(request: Request) -> Path:
    return request.app.state.base_dir


async def _call[T](func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    try:
        return await run_in_threadpool(func, *args, **kwargs)
    except BankError as exc:
        raise HTTPException(status_code=400, detail={"message": str(exc), "errors": exc.errors}) from exc


@router.get("/banque", response_class=HTMLResponse, include_in_schema=False)
async def bank_page(request: Request) -> HTMLResponse:
    from web.app import NAV_ITEMS

    return request.app.state.templates.TemplateResponse(
        request,
        "pages/bank.html",
        {
            "nav_items": NAV_ITEMS,
            "active": "banque",
            "page_title": "Banque",
            # Profil OpenAI-compatible actif (Paramètres) pour le sélecteur de moteur du générateur IA
            "llm_profile": await run_in_threadpool(conception_service.active_llm_profile),
            "ai_max_count": question_ai_service.AI_MAX_COUNT,
            "ai_topic_max": question_ai_service.AI_TOPIC_MAX,
        },
    )


@router.get("/api/banque/facettes")
async def api_facets(
    request: Request,
    level: str | None = None,
    subject: str | None = None,
    theme: str | None = None,
) -> JSONResponse:
    data = await _call(
        svc.facets,
        _base_dir(request),
        level=level or None,
        subject=subject or None,
        theme=theme or None,
    )
    return JSONResponse(data, headers=NO_STORE)


@router.get("/api/banque/questions")
async def api_search(
    request: Request,
    level: str | None = None,
    subject: str | None = None,
    theme: str | None = None,
    skill: str | None = None,
    diff: str | None = None,
    qformat: Literal["qcm", "questionmult", "short"] | None = None,
    q: str | None = None,
    no_skill: bool = False,
    limit: int = 200,
) -> JSONResponse:
    data = await _call(
        svc.search_page,
        _base_dir(request),
        level=level or None,
        subject=subject or None,
        theme=theme or None,
        skill=skill or None,
        diff=diff or None,
        qformat=qformat,
        text=q or None,
        no_skill=no_skill,
        limit=limit,
    )
    return JSONResponse(data, headers=NO_STORE)


@router.get("/api/banque/question")
async def api_get_question(request: Request, relpath: str, qid: str) -> JSONResponse:
    data = await _call(svc.get_question, _base_dir(request), relpath, qid)
    return JSONResponse(data, headers=NO_STORE)


@router.post("/api/banque/convertir")
async def api_convert(payload: QuestionInput) -> JSONResponse:
    """Aperçu LaTeX en direct du formulaire visuel (aucune écriture)."""
    return JSONResponse(svc.convert_question(payload.model_dump()), headers=NO_STORE)


@router.post("/api/banque/analyser")
async def api_analyse(request: Request, payload: AnalyseRequest) -> JSONResponse:
    """Tente d'ouvrir un bloc LaTeX dans l'éditeur visuel (aucune écriture)."""
    data = await _call(
        svc.analyse_latex,
        payload.latex,
        payload.theme,
        base_dir=_base_dir(request),
        relpath=payload.relpath or None,
        snippets=payload.snippets,
    )
    return JSONResponse(data, headers=NO_STORE)


@router.post("/api/banque/question")
async def api_save_question(request: Request, payload: SaveRequest) -> JSONResponse:
    """Crée ou modifie une question dans la banque active (validée par le linter avant écriture)."""
    data = await _call(
        svc.save_question,
        _base_dir(request),
        mode=payload.mode,
        relpath=payload.relpath or None,
        original_qid=payload.original_qid or None,
        new_file=payload.new_file.model_dump() if payload.new_file else None,
        question=payload.question.model_dump() if payload.question else None,
        latex=payload.latex,
        meta=payload.meta.model_dump() if payload.meta else None,
        snippets=payload.snippets,
    )
    return JSONResponse(data, headers=NO_STORE)


@router.delete("/api/banque/question")
async def api_delete_question(request: Request, relpath: str, qid: str) -> JSONResponse:
    """Supprime une question d'un fichier de la banque."""
    data = await _call(svc.delete_question, _base_dir(request), relpath, qid)
    return JSONResponse(data, headers=NO_STORE)


@router.post("/api/banque/question/dupliquer")
async def api_duplicate_question(request: Request, payload: DuplicateQuestionRequest) -> JSONResponse:
    """Duplique une question avec un nouvel identifiant."""
    data = await _call(
        svc.duplicate_question,
        _base_dir(request),
        payload.relpath,
        payload.qid,
        target_relpath=payload.target_relpath or None,
        new_qid=payload.new_qid or None,
    )
    return JSONResponse(data, headers=NO_STORE)


@router.post("/api/banque/question/deplacer")
async def api_move_question(request: Request, payload: MoveQuestionRequest) -> JSONResponse:
    """Déplace une question vers un autre thème (existant ou nouveau)."""
    data = await _call(
        svc.move_question,
        _base_dir(request),
        payload.relpath,
        payload.qid,
        target_relpath=payload.target_relpath or None,
        new_file=payload.new_file.model_dump() if payload.new_file else None,
    )
    return JSONResponse(data, headers=NO_STORE)


@router.post("/api/banque/questions/lot")
async def api_bulk_questions(request: Request, payload: BulkQuestionsRequest) -> JSONResponse:
    """Applique une action par lot (tag, move, delete) sur les questions sélectionnées."""
    data = await _call(
        svc.bulk_questions_action,
        _base_dir(request),
        action=payload.action,
        items=[it.model_dump() for it in payload.items],
        target_relpath=payload.target_relpath or None,
        new_file=payload.new_file.model_dump() if payload.new_file else None,
        set_skill=payload.set_skill,
        skill=payload.skill,
        set_levels=payload.set_levels,
        levels=payload.levels,
        set_diff=payload.set_diff,
        diff=payload.diff,
    )
    return JSONResponse(data, headers=NO_STORE)


@router.post("/api/banque/theme/renommer")
async def api_rename_theme(request: Request, payload: RenameThemeRequest) -> JSONResponse:
    """Renomme un fichier thème et ses blocs ``\\element``."""
    data = await _call(svc.rename_theme, _base_dir(request), payload.relpath, payload.new_theme)
    return JSONResponse(data, headers=NO_STORE)


@router.post("/api/banque/theme/fusionner")
async def api_merge_themes(request: Request, payload: MergeThemeRequest) -> JSONResponse:
    """Fusionne un thème source vers un thème cible."""
    data = await _call(
        svc.merge_themes,
        _base_dir(request),
        payload.source_relpath,
        payload.target_relpath,
        delete_source=payload.delete_source,
    )
    return JSONResponse(data, headers=NO_STORE)


@router.delete("/api/banque/theme")
async def api_delete_theme(request: Request, relpath: str) -> JSONResponse:
    """Supprime un fichier thème vide."""
    data = await _call(svc.delete_theme, _base_dir(request), relpath)
    return JSONResponse(data, headers=NO_STORE)


@router.post("/api/banque/loupe-brouillon", status_code=202)
async def api_draft_loupe(request: Request, payload: DraftLoupeRequest) -> JSONResponse:
    """Compile un aperçu PDF/WebP d'un brouillon en cours d'édition (avant enregistrement)."""
    base = _base_dir(request)
    preview_dir = request.app.state.preview_dir
    level = (payload.level or "").strip() or "2nde"
    subject = (payload.subject or "").strip() or "maths"
    theme = (payload.theme or "").strip() or "apercu"

    if payload.relpath:
        _p, cls = await _call(svc._resolve_relpath, svc._bank(base), payload.relpath, must_exist=False)
        level = (payload.level or "").strip() or cls.get("level_home") or "2nde"
        subject = (payload.subject or "").strip() or cls.get("subject") or "maths"
        theme = (payload.theme or "").strip() or cls.get("theme") or "apercu"

    if payload.mode == "visual":
        q_dict = payload.question.model_dump() if payload.question else {}
        if not str(q_dict.get("theme") or "").strip():
            q_dict["theme"] = theme
        if not str(q_dict.get("id") or "").strip():
            q_dict["id"] = "brouillon-apercu"
        conv = svc.convert_question(q_dict)
        if not conv.get("ok"):
            raise HTTPException(
                status_code=400,
                detail={"message": "Question incomplète.", "errors": conv.get("errors") or ["Question invalide."]},
            )
        latex = str(conv["latex"])
        snippets = conv.get("snippets") or {}
    else:
        raw_latex = str(payload.latex or "").strip()
        if not raw_latex:
            raise HTTPException(status_code=400, detail="Bloc LaTeX vide.")
        try:
            latex, _qid = conception_service._validate_element_block(raw_latex, theme)
        except ConceptionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        snippets = await _call(svc._clean_snippets, payload.snippets)

    label = "Aperçu PDF (brouillon)"
    job_id = request.app.state.job_manager.submit(
        conception_service.compile_draft_loupe,
        base,
        preview_dir,
        latex,
        label=label,
        theme=theme,
        level=level,
        subject=subject,
        snippets=snippets,
        relpath=payload.relpath or None,
    )
    return JSONResponse({"job_id": job_id, "label": label}, status_code=202, headers=NO_STORE)


# --------------------------------------------------------------------------- génération IA


@router.post("/api/banque/ia/generer", status_code=202)
async def api_ai_generate(request: Request, payload: AIGenerateRequest) -> JSONResponse:
    """Génération IA de questions à relire (tâche suivie en SSE) ; respecte le verrou « local uniquement »."""
    base = _base_dir(request)
    privacy_state = request.app.state.privacy_state
    options = payload.model_dump(exclude={"validate_latex"})
    try:
        question_ai_service.check_ai_request(base, privacy_state, **options)
    except AIRemoteBlockedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ConceptionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    job_id = request.app.state.job_manager.submit(
        question_ai_service.generate_ai_questions_job,
        base,
        privacy_state,
        label=AI_LABEL,
        validate=payload.validate_latex,
        **options,
    )
    return JSONResponse({"job_id": job_id, "label": AI_LABEL}, status_code=202, headers=NO_STORE)


@router.post("/api/banque/ia/enregistrer")
async def api_ai_save(request: Request, payload: AISaveRequest) -> JSONResponse:
    """Enregistre une question générée (relue) dans la banque active, via la validation de l'éditeur."""
    data = await _call(
        question_ai_service.save_ai_question,
        _base_dir(request),
        payload.level,
        payload.subject,
        payload.theme,
        payload.latex,
    )
    return JSONResponse(data, headers=NO_STORE)


# --------------------------------------------------------------------------- Import / Export & Médias


def _safe_filename_header(filename: str, fallback: str) -> str:
    clean = "".join(c if c.isascii() and (c.isalnum() or c in "._-") else "_" for c in (filename or ""))
    return clean.strip("._") or fallback


@router.get("/api/banque/export/csv")
async def api_export_csv(
    request: Request,
    level: str | None = None,
    subject: str | None = None,
    theme: str | None = None,
    skill: str | None = None,
    diff: str | None = None,
    format: str | None = None,  # noqa: A002
    q: str | None = None,
    no_skill: bool = False,
) -> Response:
    content, fname = await _call(
        svc.export_csv,
        _base_dir(request),
        level=level or None,
        subject=subject or None,
        theme=theme or None,
        skill=skill or None,
        diff=diff or None,
        fmt=format or None,
        text=q or None,
        no_skill=no_skill,
    )
    safe_name = _safe_filename_header(fname, "banque_questions.csv")
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}"', **NO_STORE},
    )


@router.get("/api/banque/import/gabarit.csv")
async def api_import_csv_template() -> Response:
    content = svc.csv_template_bytes()
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="gabarit_questions.csv"', **NO_STORE},
    )


async def _read_import_bytes(file: UploadFile | None, text: str) -> bytes:
    if file is not None and file.filename:
        return await file.read()
    return (text or "").encode("utf-8")


@router.post("/api/banque/import/apercu")
async def api_import_preview(
    request: Request,
    fmt: str = Form("csv"),
    relpath: str = Form(""),
    level: str = Form(""),
    subject: str = Form(""),
    theme: str = Form(""),
    text: str = Form(""),
    file: UploadFile | None = File(None),
) -> JSONResponse:
    raw = await _read_import_bytes(file, text)
    data = await _call(
        svc.preview_import,
        _base_dir(request),
        fmt=fmt,
        raw_bytes=raw,
        relpath=relpath or None,
        level=level,
        subject=subject,
        theme=theme,
    )
    return JSONResponse(data, headers=NO_STORE)


@router.post("/api/banque/import/appliquer")
async def api_import_commit(
    request: Request,
    fmt: str = Form("csv"),
    relpath: str = Form(""),
    level: str = Form(""),
    subject: str = Form(""),
    theme: str = Form(""),
    text: str = Form(""),
    skip_duplicates: bool = Form(True),
    file: UploadFile | None = File(None),
) -> JSONResponse:
    raw = await _read_import_bytes(file, text)
    data = await _call(
        svc.commit_import,
        _base_dir(request),
        fmt=fmt,
        raw_bytes=raw,
        relpath=relpath or None,
        level=level,
        subject=subject,
        theme=theme,
        skip_duplicates=skip_duplicates,
    )
    return JSONResponse(data, headers=NO_STORE)


@router.post("/api/banque/image")
async def api_upload_image(
    request: Request,
    relpath: str = Form(""),
    level: str = Form(""),
    subject: str = Form(""),
    file: UploadFile = File(...),
) -> JSONResponse:
    raw = await file.read()
    data = await _call(
        svc.upload_image,
        _base_dir(request),
        raw_bytes=raw,
        filename=file.filename or "figure.png",
        relpath=relpath or None,
        level=level,
        subject=subject,
    )
    return JSONResponse(data, headers=NO_STORE)


@router.get("/api/banque/theme/export")
async def api_export_theme_zip(request: Request, relpath: str) -> Response:
    content, fname = await _call(svc.export_theme_zip, _base_dir(request), relpath)
    safe_name = _safe_filename_header(fname, "theme.zip")
    return Response(
        content=content,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}"', **NO_STORE},
    )


@router.post("/api/banque/theme/import")
async def api_import_theme_zip(
    request: Request,
    level: str = Form(...),
    subject: str = Form(...),
    theme: str = Form(""),
    file: UploadFile = File(...),
) -> JSONResponse:
    raw = await file.read()
    data = await _call(
        svc.import_theme_zip,
        _base_dir(request),
        raw_bytes=raw,
        level=level,
        subject=subject,
        theme=theme,
    )
    return JSONResponse(data, headers=NO_STORE)


@router.post("/api/banque/webdav/sync")
async def api_webdav_sync(request: Request) -> JSONResponse:
    data = await _call(
        svc.sync_bank_webdav,
        _base_dir(request),
        config_dir=getattr(request.app.state, "config_dir", None),
        transport=getattr(request.app.state, "webdav_transport", None),
    )
    return JSONResponse(data, headers=NO_STORE)


@router.get("/api/banque/matieres")
async def api_list_subjects(request: Request) -> JSONResponse:
    items = await _call(svc.list_subjects, _base_dir(request))
    return JSONResponse({"subjects": items}, headers=NO_STORE)


@router.post("/api/banque/matieres")
async def api_save_subject(request: Request, body: SubjectInput) -> JSONResponse:
    item = await _call(svc.save_subject, _base_dir(request), body.slug, body.label)
    return JSONResponse({"subject": item}, headers=NO_STORE)


@router.delete("/api/banque/matieres/{slug}")
async def api_delete_subject(request: Request, slug: str) -> JSONResponse:
    removed = await _call(svc.remove_subject, _base_dir(request), slug)
    if not removed:
        raise HTTPException(status_code=404, detail="Matière personnalisée introuvable.")
    return JSONResponse({"deleted": slug}, headers=NO_STORE)


@router.post("/api/banque/document-partage")
async def api_save_shared_document(request: Request, body: SharedDocumentRequest) -> JSONResponse:
    data = await _call(
        svc.save_shared_document,
        _base_dir(request),
        doc_title=body.doc_title,
        doc_text=body.doc_text,
        doc_id=body.doc_id,
        relpath=body.relpath,
        new_file=body.new_file.model_dump() if body.new_file else None,
        levels=body.levels,
        diff=body.diff,
        skill=body.skill,
        questions=[q.model_dump() for q in body.questions],
    )
    return JSONResponse(data, headers=NO_STORE)


# --------------------------------------------------------------------------- MathALÉA (CoopMaths)


@router.get("/api/banque/mathalea/catalogue")
async def api_mathalea_catalog(
    level: str = "",
    theme: str = "",
    text: str = "",
    amc_only: bool = True,
    amc_type: str = "",
    limit: int = 100,
) -> JSONResponse:
    data = await run_in_threadpool(
        mathalea_service.browse_catalog,
        level=level,
        theme=theme,
        text=text,
        amc_only=amc_only,
        amc_type=amc_type,
        limit=limit,
    )
    return JSONResponse(data, headers=NO_STORE)


@router.post("/api/banque/mathalea/catalogue/actualiser")
async def api_mathalea_refresh(request: Request) -> JSONResponse:
    try:
        data = await run_in_threadpool(
            mathalea_service.refresh_catalog,
            request.app.state.privacy_state,
        )
    except AIRemoteBlockedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Impossible de joindre CoopMaths : {exc}") from exc
    return JSONResponse(data, headers=NO_STORE)


@router.post("/api/banque/mathalea/suggerer")
async def api_mathalea_suggest(request: Request, payload: MathaleaSuggestRequest) -> JSONResponse:
    data = await run_in_threadpool(
        mathalea_service.suggest_classification,
        _base_dir(request),
        ref=payload.ref,
        titre=payload.titre,
        theme_code=payload.theme_code,
        theme_label=payload.theme_label,
        bank_level=payload.bank_level,
    )
    return JSONResponse(data, headers=NO_STORE)


@router.post("/api/banque/mathalea/generer", status_code=202)
async def api_mathalea_generate(request: Request, payload: MathaleaGenerateRequest) -> JSONResponse:
    base = _base_dir(request)
    privacy_state = request.app.state.privacy_state
    options = payload.model_dump()
    try:
        mathalea_service.check_mathalea_request(
            base,
            privacy_state,
            uuid=payload.uuid,
            ref=payload.ref,
            level=payload.level,
            subject=payload.subject,
            theme=payload.theme,
            count=payload.count,
            raw_tex=payload.raw_tex,
            seed=payload.seed,
        )
    except AIRemoteBlockedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ConceptionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    label = f"Import MathALÉA ({payload.ref or 'export .tex'})"
    job_id = request.app.state.job_manager.submit(
        mathalea_service.generate_mathalea_job,
        base,
        privacy_state,
        label=label,
        **options,
    )
    return JSONResponse({"job_id": job_id, "label": label}, status_code=202, headers=NO_STORE)


@router.post("/api/banque/mathalea/enregistrer")
async def api_mathalea_save(request: Request, payload: MathaleaSaveRequest) -> JSONResponse:
    data = await _call(
        mathalea_service.save_mathalea_card,
        _base_dir(request),
        level=payload.level,
        subject=payload.subject,
        theme=payload.theme,
        relpath=payload.relpath,
        skill=payload.skill,
        latex=payload.latex,
    )
    return JSONResponse(data, headers=NO_STORE)
