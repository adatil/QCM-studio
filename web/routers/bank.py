# SPDX-License-Identifier: AGPL-3.0-or-later
"""Écran Banque (``/banque``) : explorateur multi-critères et éditeur visuel ``Question ↔ LaTeX``."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, TypeVar

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from web.services import bank_service as svc
from web.services.bank_service import BankError

router = APIRouter(tags=["banque"])

NO_STORE = {"Cache-Control": "no-store"}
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
        {"nav_items": NAV_ITEMS, "active": "banque", "page_title": "Banque"},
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
