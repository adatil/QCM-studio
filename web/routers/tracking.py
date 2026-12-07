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
from web.services.tracking_service import TrackingError, TrackingGenerationError, TrackingNotFoundError

router = APIRouter(tags=["suivi"])

NO_STORE = "no-store"
T = TypeVar("T")


class RemediationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skills: list[str] = Field(min_length=1, max_length=svc.MAX_REMEDIATION_SKILLS)
    subject: str | None = Field(default=None, max_length=80)
    nb_questions: int = Field(default=6, ge=1, le=30)
    answer_format: Literal["short", "qcm"] = "short"


def _base_dir(request: Request) -> Path:
    return request.app.state.base_dir


async def _call[T](func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    try:
        return await run_in_threadpool(func, *args, **kwargs)
    except TrackingNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TrackingGenerationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except TrackingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _parse_remediation(request: Request) -> RemediationRequest:
    """Validation explicite : toute entrée invalide renvoie 400."""
    try:
        data = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Corps JSON invalide.") from exc
    try:
        return RemediationRequest.model_validate(data)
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
