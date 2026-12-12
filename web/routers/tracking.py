# SPDX-License-Identifier: AGPL-3.0-or-later
"""Écran Suivi Élèves : évolution longitudinale, heatmap de compétences et export CSV."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, TypeVar
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from web.services import tracking_service as svc
from web.services.tracking_service import (
    TrackingError,
    TrackingForbiddenError,
    TrackingGenerationError,
    TrackingNotFoundError,
)

router = APIRouter(tags=["suivi"])

NO_STORE = "no-store"
T = TypeVar("T")


class RemediationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skills: list[str] = Field(min_length=1, max_length=svc.MAX_REMEDIATION_SKILLS)
    subject: str | None = Field(default=None, max_length=80)
    nb_questions: int = Field(default=6, ge=1, le=30)
    answer_format: Literal["short", "qcm"] = "short"


class GroupModel(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=80)
    kind: str = Field(default="custom", max_length=20)
    skill_ids: list[str] = Field(default_factory=list, max_length=12)
    student_ids: list[str] = Field(default_factory=list, max_length=200)
    ai_variant_ids: list[str] = Field(default_factory=list, max_length=20)


class GroupsSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str | None = Field(default=None, max_length=80)
    eval: str | None = Field(default=None, max_length=81)
    groups: list[GroupModel] = Field(max_length=12)


class GroupPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str | None = Field(default=None, max_length=80)
    eval: str | None = Field(default=None, max_length=81)
    skill_ids: list[str] = Field(min_length=1, max_length=svc.MAX_REMEDIATION_SKILLS)
    nb_questions: int = Field(default=6, ge=1, le=30)
    answer_format: Literal["short", "qcm"] = "short"


class LotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str | None = Field(default=None, max_length=80)
    eval: str | None = Field(default=None, max_length=81)
    nb_questions: int = Field(default=6, ge=1, le=30)
    answer_format: Literal["short", "qcm"] = "short"
    group_ids: list[str] | None = Field(default=None, max_length=12)
    # « ai » : fiche 100 % IA (option explicite, jamais automatique) ; « bank » : banque + générateurs
    source: Literal["bank", "ai"] = "bank"
    engine: str = Field(default="ollama", max_length=20)
    consent: bool = False
    include_memo: bool = True


class BankSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str | None = Field(default=None, max_length=80)
    eval: str | None = Field(default=None, max_length=81)
    variant_id: str = Field(min_length=1, max_length=64)
    theme: str = Field(min_length=2, max_length=60)


class AIVariantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str | None = Field(default=None, max_length=80)
    eval: str | None = Field(default=None, max_length=81)
    qid: str = Field(min_length=1, max_length=120)
    count: int = Field(default=2, ge=1, le=svc.AI_VARIANT_MAX)
    engine: str = Field(default="ollama", max_length=20)
    consent: bool = False
    answer_format: Literal["short", "qcm"] | None = None


class RemediationEleaSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lot_id: str = Field(min_length=1, max_length=60)
    target_url: str = Field(min_length=8, max_length=500)
    create_title: str = Field(default="", max_length=150)
    section: str = Field(default="", max_length=120)
    include_corrige: bool = True
    subject: str | None = Field(default=None, max_length=80)
    eval: str | None = Field(default=None, max_length=81)


def _base_dir(request: Request) -> Path:
    return request.app.state.base_dir


async def _call[T](func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    try:
        return await run_in_threadpool(func, *args, **kwargs)
    except TrackingNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TrackingForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except TrackingGenerationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except TrackingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _parse_remediation(request: Request) -> RemediationRequest:
    return await _parse_body(request, RemediationRequest)


async def _parse_body[M: BaseModel](request: Request, model: type[M]) -> M:
    """Validation explicite : toute entrée invalide renvoie 400."""
    try:
        data = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Corps JSON invalide.") from exc
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or 'corps'} : {err['msg']}" for err in exc.errors()
        )
        raise HTTPException(status_code=400, detail=f"Paramètres invalides ({details}).") from exc


@router.get("/suivi", response_class=HTMLResponse, include_in_schema=False)
async def tracking_page(request: Request) -> HTMLResponse:
    from web.app import NAV_ITEMS

    classes = await run_in_threadpool(svc.list_classes, _base_dir(request))
    return request.app.state.templates.TemplateResponse(
        request,
        "pages/tracking.html",
        {
            "nav_items": NAV_ITEMS,
            "active": "suivi",
            "page_title": "Suivi élèves",
            "classes": classes,
        },
    )


@router.get("/api/suivi/classes")
async def api_classes(request: Request) -> JSONResponse:
    classes = await _call(svc.list_classes, _base_dir(request))
    return JSONResponse({"classes": classes}, headers={"Cache-Control": NO_STORE})


@router.get("/api/suivi/classes/{classe}")
async def api_class_tracking(
    request: Request,
    classe: str,
    subject: str | None = None,
    projection: bool = False,
) -> JSONResponse:
    data = await _call(svc.get_class_tracking, _base_dir(request), classe, subject, projection=projection)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.get("/api/suivi/classes/{classe}/competences")
async def api_class_skills(
    request: Request,
    classe: str,
    subject: str | None = None,
    projection: bool = False,
) -> JSONResponse:
    data = await _call(svc.get_class_skills, _base_dir(request), classe, subject, projection=projection)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.get("/api/suivi/classes/{classe}/questions")
async def api_class_questions(
    request: Request,
    classe: str,
    subject: str | None = None,
) -> JSONResponse:
    data = await _call(svc.get_class_questions, _base_dir(request), classe, subject)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.get("/api/suivi/classes/{classe}/export.csv")
async def api_export_csv(
    request: Request,
    classe: str,
    subject: str | None = None,
) -> Response:
    filename, content = await _call(svc.export_tracking_csv_bytes, _base_dir(request), classe, subject)
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Cache-Control": NO_STORE,
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@router.post("/api/suivi/classes/{classe}/remediation")
async def api_generate_remediation(request: Request, classe: str) -> JSONResponse:
    payload = await _parse_remediation(request)
    path = await _call(
        svc.generate_remediation_pdf,
        _base_dir(request),
        classe,
        payload.subject,
        payload.skills,
        payload.nb_questions,
        payload.answer_format,
    )
    base_url = f"/api/suivi/classes/{quote(classe, safe='')}/remediation.pdf"
    return JSONResponse(
        {
            "ok": True,
            "filename": path.name,
            "download_url": base_url,
            "corrige_url": f"{base_url}?corrige=1",
        },
        headers={"Cache-Control": NO_STORE},
    )


@router.get("/api/suivi/classes/{classe}/remediation.pdf")
async def api_download_remediation(request: Request, classe: str, corrige: bool = False) -> FileResponse:
    path = await _call(svc.resolve_remediation_pdf, _base_dir(request), classe, corrige)
    return FileResponse(
        path,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{path.name}"', "Cache-Control": NO_STORE},
    )


# --------------------------------------------------------------------------- groupes de besoins


@router.get("/api/suivi/classes/{classe}/remediation/groupes")
async def api_remediation_groups(
    request: Request,
    classe: str,
    subject: str | None = None,
    eval: str | None = None,  # noqa: A002 - nom du paramètre d'URL
) -> JSONResponse:
    data = await _call(svc.get_remediation_groups, _base_dir(request), classe, subject, eval)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.put("/api/suivi/classes/{classe}/remediation/groupes")
async def api_save_remediation_groups(request: Request, classe: str) -> JSONResponse:
    payload = await _parse_body(request, GroupsSaveRequest)
    groups = [g.model_dump() for g in payload.groups]
    data = await _call(svc.save_remediation_groups, _base_dir(request), classe, payload.subject, payload.eval, groups)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.delete("/api/suivi/classes/{classe}/remediation/groupes")
async def api_reset_remediation_groups(
    request: Request,
    classe: str,
    subject: str | None = None,
    eval: str | None = None,  # noqa: A002 - nom du paramètre d'URL
) -> JSONResponse:
    data = await _call(svc.reset_remediation_groups, _base_dir(request), classe, subject, eval)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.post("/api/suivi/classes/{classe}/remediation/apercu")
async def api_remediation_preview(request: Request, classe: str) -> JSONResponse:
    payload = await _parse_body(request, GroupPreviewRequest)
    data = await _call(
        svc.preview_group_exercises,
        _base_dir(request),
        classe,
        payload.subject,
        payload.eval,
        payload.skill_ids,
        payload.nb_questions,
        payload.answer_format,
    )
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.post("/api/suivi/classes/{classe}/remediation/lot", status_code=202)
async def api_remediation_lot(request: Request, classe: str) -> JSONResponse:
    payload = await _parse_body(request, LotRequest)
    if payload.source == "ai":
        privacy_state = request.app.state.privacy_state
        ai_plan = await _call(
            svc.check_ai_sheet_request,
            _base_dir(request),
            privacy_state,
            classe,
            payload.subject,
            payload.eval,
            payload.nb_questions,
            payload.answer_format,
            payload.group_ids,
            payload.engine,
            payload.consent,
            payload.include_memo,
        )
        job_id = request.app.state.job_manager.submit(
            svc.run_ai_sheet_job,
            _base_dir(request),
            privacy_state,
            ai_plan,
            label=f"Fiches 100 % IA · {ai_plan['classe']}",
        )
        return JSONResponse({"job_id": job_id}, status_code=202, headers={"Cache-Control": NO_STORE})
    plan = await _call(
        svc.prepare_remediation_lot,
        _base_dir(request),
        classe,
        payload.subject,
        payload.eval,
        payload.nb_questions,
        payload.answer_format,
        payload.group_ids,
    )
    job_id = request.app.state.job_manager.submit(
        svc.run_remediation_lot_job, plan, label=f"Lot de remédiation · {plan['classe']}"
    )
    return JSONResponse({"job_id": job_id}, status_code=202, headers={"Cache-Control": NO_STORE})


@router.get("/api/suivi/classes/{classe}/remediation/lots/{lot_id}/{filename}")
async def api_remediation_lot_file(request: Request, classe: str, lot_id: str, filename: str) -> FileResponse:
    path = await _call(svc.resolve_lot_file, _base_dir(request), classe, lot_id, filename)
    is_zip = path.suffix == ".zip"
    disposition = "attachment" if is_zip else "inline"
    return FileResponse(
        path,
        media_type="application/zip" if is_zip else "application/pdf",
        headers={"Content-Disposition": f'{disposition}; filename="{path.name}"', "Cache-Control": NO_STORE},
    )


@router.post("/api/suivi/classes/{classe}/remediation/ia", status_code=202)
async def api_remediation_ai_variant(request: Request, classe: str) -> JSONResponse:
    """Variantes IA d'une question ratée : déclenchement explicite, énoncé seul (aucune donnée élève)."""
    payload = await _parse_body(request, AIVariantRequest)
    privacy_state = request.app.state.privacy_state
    checked = await _call(
        svc.check_ai_variant_request,
        _base_dir(request),
        privacy_state,
        classe,
        payload.subject,
        payload.eval,
        payload.qid,
        payload.count,
        payload.engine,
        payload.consent,
    )
    job_id = request.app.state.job_manager.submit(
        svc.run_ai_variant_job,
        _base_dir(request),
        privacy_state,
        checked,
        payload.answer_format,
        label=f"Variantes IA · {payload.qid}",
    )
    return JSONResponse({"job_id": job_id}, status_code=202, headers={"Cache-Control": NO_STORE})


@router.post("/api/suivi/classes/{classe}/remediation/ia/banque")
async def api_remediation_ai_to_bank(request: Request, classe: str) -> JSONResponse:
    """Enregistre un exercice IA validé (variante ou fiche 100 % IA) dans la banque de questions."""
    payload = await _parse_body(request, BankSaveRequest)
    data = await _call(
        svc.save_ai_variant_to_bank,
        _base_dir(request),
        classe,
        payload.subject,
        payload.eval,
        payload.variant_id,
        payload.theme,
    )
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.get("/api/suivi/classes/{classe}/remediation/elea/config")
async def api_remediation_elea_config(
    request: Request,
    classe: str,
    subject: str | None = None,
    eval: str | None = None,
) -> JSONResponse:
    """Valeurs par défaut pour diffuser un lot d'entraînement sur Éléa."""
    data = await _call(svc.get_remediation_elea_defaults, _base_dir(request), classe, subject, eval)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.post("/api/suivi/classes/{classe}/remediation/elea/sync", status_code=202)
async def api_remediation_elea_sync(request: Request, classe: str) -> JSONResponse:
    """Lance en arrière-plan la diffusion d'un lot d'entraînement vers un Devoir Éléa."""
    payload = await _parse_body(request, RemediationEleaSyncRequest)
    base = _base_dir(request)
    from web.services.correction_service import validate_elea_url

    try:
        info = validate_elea_url(payload.target_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if info["kind"] in ("course", "section") and not payload.create_title.strip():
        raise HTTPException(status_code=400, detail="Indiquez un titre de devoir à créer sur Éléa.")
    job_id = request.app.state.job_manager.submit(
        svc.run_remediation_elea_sync_job,
        base,
        classe,
        payload.subject,
        payload.eval,
        payload.lot_id,
        payload.target_url,
        payload.create_title,
        payload.section,
        payload.include_corrige,
        label=f"Diffusion Éléa · {classe}",
    )
    return JSONResponse({"job_id": job_id}, status_code=202, headers={"Cache-Control": NO_STORE})
