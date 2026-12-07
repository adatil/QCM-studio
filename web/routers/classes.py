# SPDX-License-Identifier: AGPL-3.0-or-later
"""Écran Gestion des classes : import CSV Pronote, édition des élèves, niveau/matière."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from web.services import classes_service as svc
from web.services import conception_service as conception_svc
from web.services.classes_service import ClassError, ClassNotFoundError

router = APIRouter(tags=["classes"])

NO_STORE = "no-store"
T = TypeVar("T")


class StudentInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int | None = None
    nom: str = Field(default="", max_length=120)
    prenom: str = Field(default="", max_length=120)


class SaveClassRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: str = Field(default="", max_length=80)
    subject: str = Field(default="", max_length=80)
    students: list[StudentInput] = Field(default_factory=list, max_length=200)


def _base_dir(request: Request) -> Path:
    return request.app.state.base_dir


async def _call[T](func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    try:
        return await run_in_threadpool(func, *args, **kwargs)
    except ClassNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ClassError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/classes", response_class=HTMLResponse, include_in_schema=False)
async def classes_page(request: Request) -> HTMLResponse:
    from web.app import NAV_ITEMS

    base = _base_dir(request)
    classes = await run_in_threadpool(svc.list_classes_summary, base)
    levels = await run_in_threadpool(conception_svc.list_levels, base)
    return request.app.state.templates.TemplateResponse(
        request,
        "pages/classes.html",
        {
            "nav_items": NAV_ITEMS,
            "active": "classes",
            "page_title": "Classes",
            "classes": classes,
            "levels": levels,
        },
    )


@router.get("/api/classes")
async def api_list_classes(request: Request) -> JSONResponse:
    classes = await _call(svc.list_classes_summary, _base_dir(request))
    return JSONResponse({"classes": classes}, headers={"Cache-Control": NO_STORE})


@router.get("/api/classes/{classe}")
async def api_get_class(request: Request, classe: str) -> JSONResponse:
    data = await _call(svc.get_class_detail, _base_dir(request), classe)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.put("/api/classes/{classe}")
async def api_save_class(request: Request, classe: str, payload: SaveClassRequest) -> JSONResponse:
    data = await _call(
        svc.save_class,
        _base_dir(request),
        classe,
        [st.model_dump() for st in payload.students],
        level=payload.level,
        subject=payload.subject,
    )
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.post("/api/classes/importer", status_code=201)
async def api_import_class(
    request: Request,
    classe: str = Form(...),
    level: str = Form(""),
    subject: str = Form(""),
    file: UploadFile = File(...),
) -> JSONResponse:
    raw = await file.read(5 * 1024 * 1024 + 1)
    data = await _call(svc.import_class_csv, _base_dir(request), classe, raw, level=level, subject=subject)
    return JSONResponse(data, status_code=201, headers={"Cache-Control": NO_STORE})


@router.delete("/api/classes/{classe}")
async def api_delete_class(request: Request, classe: str) -> JSONResponse:
    await _call(svc.delete_class, _base_dir(request), classe)
    return JSONResponse({"ok": True, "deleted": classe}, headers={"Cache-Control": NO_STORE})
