# SPDX-License-Identifier: AGPL-3.0-or-later
"""Écran Paramètres : diagnostic environnement, connexions IA/RGPD et préférences UI."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from web.services import settings_service as svc
from web.services.settings_service import SettingsError

router = APIRouter(tags=["parametres"])

NO_STORE = "no-store"


class ApiKeyRequest(BaseModel):
    # Pas de contrainte pydantic ici : une erreur 422 renverrait la valeur saisie (la clé) dans
    # la réponse. La validation (vide, longueur, retours à la ligne) est faite par core.secrets.
    value: str


class LLMProfileRequest(BaseModel):
    provider: str = Field(default="", max_length=40)
    base_url: str = Field(default="", max_length=500)
    model: str = Field(default="", max_length=200)
    vision_model: str = Field(default="", max_length=200)
    acknowledge_offshore: bool = False


class UserConfigRequest(BaseModel):
    """Champs facultatifs : seuls ceux fournis (non ``None``) sont modifiés."""

    banque_dir: str | None = Field(default=None, max_length=1024)
    courses_dir: str | None = Field(default=None, max_length=1024)
    official_bo_pdf: str | None = Field(default=None, max_length=1024)
    elea_url: str | None = Field(default=None, max_length=2000)
    webdav_url: str | None = Field(default=None, max_length=2000)
    webdav_username: str | None = Field(default=None, max_length=200)
    webdav_levels: str | None = Field(default=None, max_length=500)
    webdav_subjects: str | None = Field(default=None, max_length=500)
    theme: str | None = Field(default=None, max_length=20)
    density: str | None = Field(default=None, max_length=20)
    first_run_done: bool | None = None


def _config_dir(request: Request) -> Path | None:
    return getattr(request.app.state, "config_dir", None)


def _json(payload: dict) -> JSONResponse:
    return JSONResponse(payload, headers={"Cache-Control": NO_STORE})


@router.get("/parametres", response_class=HTMLResponse, include_in_schema=False)
async def settings_page(request: Request) -> HTMLResponse:
    from web.app import NAV_ITEMS

    cfg = _config_dir(request)
    state = request.app.state.privacy_state
    diag = await run_in_threadpool(svc.get_environment_diagnostics, request.app.state.base_dir)
    conns = await run_in_threadpool(svc.get_connections_status, state, cfg)
    llm_view = await run_in_threadpool(svc.get_llm_overview, state, cfg)
    user_cfg = await run_in_threadpool(svc.get_user_configuration, request.app.state.base_dir)
    return request.app.state.templates.TemplateResponse(
        request,
        "pages/settings.html",
        {
            "nav_items": NAV_ITEMS,
            "active": "parametres",
            "page_title": "Paramètres",
            "diag": diag,
            "conns": conns,
            "llm": llm_view,
            "user_cfg": user_cfg,
        },
        headers={"Cache-Control": NO_STORE},
    )


@router.get("/api/parametres/configuration")
async def api_get_configuration(request: Request) -> JSONResponse:
    view = await run_in_threadpool(svc.get_user_configuration, request.app.state.base_dir)
    return _json(view)


@router.post("/api/parametres/configuration")
async def api_save_configuration(request: Request, body: UserConfigRequest) -> JSONResponse:
    payload = body.model_dump(exclude_none=True)
    try:
        result = await run_in_threadpool(svc.save_user_configuration, payload, request.app.state.base_dir)
    except SettingsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _json(result)


@router.get("/api/parametres/diagnostic")
async def api_diagnostic(request: Request) -> JSONResponse:
    cfg = _config_dir(request)
    diag = await run_in_threadpool(svc.get_environment_diagnostics, request.app.state.base_dir)
    conns = await run_in_threadpool(svc.get_connections_status, request.app.state.privacy_state, cfg)
    return _json({"diagnostic": diag, "connections": conns})


@router.post("/api/parametres/tester/{provider}")
async def api_test_connection(request: Request, provider: str) -> JSONResponse:
    try:
        result = await run_in_threadpool(
            svc.test_connection,
            provider,
            request.app.state.privacy_state,
            4.0,
            _config_dir(request),
            getattr(request.app.state, "llm_transport", None),
        )
    except SettingsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _json(result)


@router.get("/api/parametres/ia")
async def api_llm_overview(request: Request) -> JSONResponse:
    view = await run_in_threadpool(svc.get_llm_overview, request.app.state.privacy_state, _config_dir(request))
    return _json(view)


@router.post("/api/parametres/ia/profil")
async def api_llm_profile(request: Request, body: LLMProfileRequest) -> JSONResponse:
    try:
        result = await run_in_threadpool(
            lambda: svc.save_llm_profile(
                body.provider,
                base_url=body.base_url,
                model=body.model,
                vision_model=body.vision_model,
                acknowledge_offshore=body.acknowledge_offshore,
                config_dir=_config_dir(request),
            )
        )
    except SettingsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _json(result)


@router.put("/api/parametres/ia/cle/{provider}")
async def api_store_key(request: Request, provider: str, body: ApiKeyRequest) -> JSONResponse:
    try:
        result = await run_in_threadpool(svc.store_api_key, provider, body.value, _config_dir(request))
    except SettingsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _json(result)


@router.delete("/api/parametres/ia/cle/{provider}")
async def api_delete_key(request: Request, provider: str) -> JSONResponse:
    try:
        result = await run_in_threadpool(svc.remove_api_key, provider, _config_dir(request))
    except SettingsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _json(result)


class WebDAVTestRequest(BaseModel):
    url: str | None = Field(default=None, max_length=2000)
    username: str | None = Field(default=None, max_length=200)
    password: str | None = Field(default=None, max_length=4096)


@router.put("/api/parametres/webdav/mot-de-passe")
async def api_store_webdav_password(request: Request, body: ApiKeyRequest) -> JSONResponse:
    try:
        result = await run_in_threadpool(svc.store_webdav_password, body.value, _config_dir(request))
    except SettingsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _json(result)


@router.delete("/api/parametres/webdav/mot-de-passe")
async def api_delete_webdav_password(request: Request) -> JSONResponse:
    try:
        result = await run_in_threadpool(svc.remove_webdav_password, _config_dir(request))
    except SettingsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _json(result)


@router.post("/api/parametres/webdav/tester")
async def api_test_webdav(request: Request, body: WebDAVTestRequest | None = None) -> JSONResponse:
    req = body or WebDAVTestRequest()
    result = await run_in_threadpool(
        svc.test_webdav,
        req.url,
        req.username,
        req.password,
        _config_dir(request),
        getattr(request.app.state, "webdav_transport", None),
    )
    return _json(result)
