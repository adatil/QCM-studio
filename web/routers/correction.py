# SPDX-License-Identifier: AGPL-3.0-or-later
"""Écran Correction : synthèse des évaluations, mosaïque des réponses courtes, export Pronote."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from core.project_lock import ProjectLockedError
from web.services import correction_service as svc
from web.services.correction_service import (
    CorrectionDataError,
    CorrectionError,
    CorrectionForbiddenError,
    CorrectionNotFoundError,
)

router = APIRouter(tags=["correction"])

CROP_CACHE = "private, max-age=3600"
NO_STORE = "no-store"

T = TypeVar("T")
M = TypeVar("M", bound=BaseModel)


class GradeBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    copy_ids: list[str | int] = Field(min_length=1, max_length=svc.MAX_BATCH)
    points: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    is_correct: bool | None = None
    comment: str | None = Field(default=None, max_length=svc.MAX_COMMENT)


class GradeGroupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_ai_latex: str = Field(min_length=1, max_length=svc.MAX_TARGET_LATEX)
    points: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    is_correct: bool


def _base_dir(request: Request) -> Path:
    return request.app.state.base_dir


async def _call[T](func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Exécute un traitement du service hors boucle et traduit ses erreurs en HTTP."""
    try:
        return await run_in_threadpool(func, *args, **kwargs)
    except ProjectLockedError as exc:
        who = exc.owner or "une autre application"
        raise HTTPException(
            status_code=409,
            detail=f"Évaluation en cours de modification par « {who} ». Réessayez dans un instant.",
        ) from exc
    except CorrectionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except CorrectionForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except CorrectionDataError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except CorrectionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _parse_body[M: BaseModel](request: Request, model: type[M], optional: bool = False) -> M:
    """Validation explicite : toute entrée invalide renvoie 400 (et non 422).

    ``optional`` : un corps vide équivaut à ``{}`` (paramètres tous facultatifs).
    """
    if optional and not (await request.body()).strip():
        data: Any = {}
    else:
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


# --------------------------------------------------------------------------- page


@router.get("/correction", response_class=HTMLResponse, include_in_schema=False)
async def correction_page(request: Request) -> HTMLResponse:
    from core import ai_cli
    from web.app import NAV_ITEMS

    evaluations = await run_in_threadpool(svc.list_evaluations_summary, _base_dir(request))
    default_eval_id = ""
    for ev in evaluations:
        if ev.get("copies_count", 0) > 0:
            default_eval_id = ev["id"]
            break
    if not default_eval_id and evaluations:
        default_eval_id = evaluations[0]["id"]
    return request.app.state.templates.TemplateResponse(
        request,
        "pages/correction.html",
        {
            "nav_items": NAV_ITEMS,
            "active": "correction",
            "page_title": "Correction",
            "evaluations": evaluations,
            "default_eval_id": default_eval_id,
            "ollama_available": shutil.which("ollama") is not None,
            "claude_available": ai_cli.claude_available(),
            "agy_available": ai_cli.agy_available(),
            # Profil OpenAI-compatible actif (Paramètres) avec son étiquette RGPD, ou None
            "llm_profile": await run_in_threadpool(svc.active_profile_engine),
        },
    )


# --------------------------------------------------------------------------- API lecture


@router.get("/api/correction/evaluations")
async def api_evaluations(request: Request) -> JSONResponse:
    evaluations = await _call(svc.list_evaluations_summary, _base_dir(request))
    return JSONResponse({"evaluations": evaluations}, headers={"Cache-Control": NO_STORE})


@router.get("/api/correction/evaluations/{eval_id}")
async def api_overview(request: Request, eval_id: str, noms: bool = False) -> JSONResponse:
    data = await _call(svc.load_evaluation_overview, _base_dir(request), eval_id, include_names=noms)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.get("/api/correction/evaluations/{eval_id}/mosaique")
async def api_short_questions(request: Request, eval_id: str) -> JSONResponse:
    questions = await _call(svc.list_short_questions, _base_dir(request), eval_id)
    return JSONResponse({"eval_id": eval_id, "questions": questions}, headers={"Cache-Control": NO_STORE})


@router.get("/api/correction/evaluations/{eval_id}/mosaique/{qid}")
async def api_mosaic(request: Request, eval_id: str, qid: str, noms: bool = False) -> JSONResponse:
    data = await _call(svc.get_mosaic_question, _base_dir(request), eval_id, qid, include_names=noms)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.get("/api/correction/evaluations/{eval_id}/vignettes/{copy_id}/{qid}.webp")
async def api_crop(request: Request, eval_id: str, copy_id: str, qid: str) -> Response:
    content = await _call(svc.render_crop_webp, _base_dir(request), eval_id, copy_id, qid)
    return Response(content=content, media_type="image/webp", headers={"Cache-Control": CROP_CACHE})


@router.get("/api/correction/evaluations/{eval_id}/copies/{copy_id}/pages")
async def api_copy_pages(request: Request, eval_id: str, copy_id: str) -> JSONResponse:
    pages = await _call(svc.list_copy_pages, _base_dir(request), eval_id, copy_id)
    return JSONResponse({"copy_id": copy_id, "pages": pages}, headers={"Cache-Control": NO_STORE})


@router.get("/api/correction/evaluations/{eval_id}/copies/{copy_id}/pages/{page}.webp")
async def api_copy_page_webp(
    request: Request, eval_id: str, copy_id: str, page: int, annotated: bool = True, rotate: int = 0
) -> Response:
    content = await _call(
        svc.render_copy_page_webp,
        _base_dir(request),
        eval_id,
        copy_id,
        page,
        annotated=annotated,
        rotate=rotate,
    )
    # Les cadres annotés changent à chaque correction : jamais mis en cache
    cache = NO_STORE if annotated else CROP_CACHE
    return Response(content=content, media_type="image/webp", headers={"Cache-Control": cache})


@router.get("/api/correction/evaluations/{eval_id}/copies/fusionnees.pdf")
async def api_merged_pdf(request: Request, eval_id: str) -> FileResponse:
    # Déclarée avant /copies/{copy_id} : sinon « fusionnees.pdf » serait pris pour un numéro de copie
    path = await _call(svc.resolve_merged_pdf, _base_dir(request), eval_id)
    return FileResponse(
        path,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{path.name}"', "Cache-Control": NO_STORE},
    )


@router.get("/api/correction/evaluations/{eval_id}/copies/{copy_id}")
async def api_copy_detail(request: Request, eval_id: str, copy_id: str, noms: bool = False) -> JSONResponse:
    data = await _call(svc.get_copy_detail, _base_dir(request), eval_id, copy_id, include_names=noms)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.get("/api/correction/evaluations/{eval_id}/pronote")
async def api_pronote(request: Request, eval_id: str) -> PlainTextResponse:
    text = await _call(svc.build_pronote_tsv, _base_dir(request), eval_id)
    return PlainTextResponse(
        text, media_type="text/plain; charset=utf-8", headers={"Cache-Control": NO_STORE}
    )


# --------------------------------------------------------------------------- API écriture


@router.post("/api/correction/evaluations/{eval_id}/mosaique/{qid}/noter")
async def api_grade_batch(request: Request, eval_id: str, qid: str, noms: bool = False) -> JSONResponse:
    payload = await _parse_body(request, GradeBatchRequest)
    data = await _call(
        svc.grade_short_answers_batch,
        _base_dir(request),
        eval_id,
        qid,
        [str(c) for c in payload.copy_ids],
        payload.points,
        is_correct=payload.is_correct,
        comment=payload.comment,
        include_names=noms,
    )
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.post("/api/correction/evaluations/{eval_id}/mosaique/{qid}/noter-groupe")
async def api_grade_group(request: Request, eval_id: str, qid: str, noms: bool = False) -> JSONResponse:
    payload = await _parse_body(request, GradeGroupRequest)
    data = await _call(
        svc.grade_short_group,
        _base_dir(request),
        eval_id,
        qid,
        payload.target_ai_latex,
        payload.points,
        payload.is_correct,
        include_names=noms,
    )
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


class ConfirmAiRequest(BaseModel):
    qid: str | None = Field(default=None, max_length=120)


class GradeScaleRequest(BaseModel):
    grade_scale: float | None = Field(default=None, gt=0, le=1000)
    include_names: bool = False


class ManualCopyRequest(BaseModel):
    student_id: str = Field(default="", max_length=64)
    version: str | None = Field(default=None, max_length=4)
    include_names: bool = False


class ManualCopyAnswersRequest(BaseModel):
    qcm: dict[str, list[str]] = Field(default_factory=dict)
    short: dict[str, str] = Field(default_factory=dict)
    include_names: bool = False


@router.post("/api/correction/evaluations/{eval_id}/mosaique/confirmer-ia")
async def api_confirm_all_ai(request: Request, eval_id: str) -> JSONResponse:
    payload = await _parse_body(request, ConfirmAiRequest, optional=True)
    data = await _call(svc.confirm_all_ai_short_answers, _base_dir(request), eval_id, qid=payload.qid)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.post("/api/correction/evaluations/{eval_id}/echelle")
async def api_update_grade_scale(request: Request, eval_id: str) -> JSONResponse:
    payload = await _parse_body(request, GradeScaleRequest)
    data = await _call(
        svc.update_grade_scale,
        _base_dir(request),
        eval_id,
        grade_scale=payload.grade_scale,
        include_names=payload.include_names,
    )
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.post("/api/correction/evaluations/{eval_id}/copies/manuelle")
async def api_create_manual_copy(request: Request, eval_id: str) -> JSONResponse:
    payload = await _parse_body(request, ManualCopyRequest)
    data = await _call(
        svc.create_manual_copy,
        _base_dir(request),
        eval_id,
        payload.student_id,
        version=payload.version,
        include_names=payload.include_names,
    )
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.post("/api/correction/evaluations/{eval_id}/copies/{copy_id}/reponses")
async def api_submit_manual_copy_answers(
    request: Request, eval_id: str, copy_id: str
) -> JSONResponse:
    payload = await _parse_body(request, ManualCopyAnswersRequest)
    data = await _call(
        svc.submit_manual_copy_answers,
        _base_dir(request),
        eval_id,
        copy_id,
        qcm=payload.qcm,
        short=payload.short,
        include_names=payload.include_names,
    )
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


MAX_SCAN_PDF_BYTES = 100 * 1024 * 1024


@router.post("/api/correction/evaluations/{eval_id}/scanner", status_code=202)
async def api_scan_pdf(
    request: Request,
    eval_id: str,
    file: UploadFile = File(...),
    scoring_mode: str = Form("mz1"),
    grade_scale: str = Form(""),
    use_name_ai: str = Form(""),
    mode: str = Form("auto"),
) -> JSONResponse:
    await _call(svc.resolve_eval_dir, _base_dir(request), eval_id)
    if mode not in ("auto", "incremental", "replace"):
        raise HTTPException(status_code=400, detail="Mode de scan invalide.")
    pdf_bytes = await file.read(MAX_SCAN_PDF_BYTES + 1)
    if len(pdf_bytes) > MAX_SCAN_PDF_BYTES:
        raise HTTPException(status_code=400, detail="PDF trop volumineux (max 100 Mo).")
    if not pdf_bytes.startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail="Le fichier envoyé n'est pas un PDF valide.")

    scale_val: float | None = None
    if grade_scale.strip():
        try:
            scale_val = float(grade_scale.replace(",", "."))
            if scale_val <= 0:
                raise ValueError
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Échelle de note invalide.") from exc

    job_id = request.app.state.job_manager.submit(
        svc.run_scan_job,
        _base_dir(request),
        eval_id,
        pdf_bytes,
        file.filename or "scans.pdf",
        scoring_mode,
        scale_val,
        # OCR des noms par Ollama local uniquement (RGPD) : jamais de moteur distant au scan
        use_name_ai=use_name_ai.strip().lower() in ("1", "true", "on", "yes"),
        mode=mode,
        label=f"Scan OMR · {eval_id}",
    )
    return JSONResponse({"job_id": job_id}, status_code=202, headers={"Cache-Control": NO_STORE})



class EleaSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_url: str = Field(min_length=8, max_length=500)
    create_title: str = Field(default="", max_length=200)
    section: str = Field(default="", max_length=120)
    max_grade: float = Field(default=20.0, gt=0.0, le=100.0)


@router.post("/api/correction/evaluations/{eval_id}/elea/bundle")
async def api_elea_bundle(
    request: Request,
    eval_id: str,
    file: UploadFile = File(...),
) -> JSONResponse:
    raw = await file.read(10 * 1024 * 1024 + 1)
    data = await _call(svc.export_elea_manual_bundle, _base_dir(request), eval_id, raw)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.get("/api/correction/evaluations/{eval_id}/elea/download/{kind}")
async def api_elea_download(request: Request, eval_id: str, kind: str) -> FileResponse:
    path = await _call(svc.resolve_elea_artifact, _base_dir(request), eval_id, kind)
    media = "application/zip" if kind == "zip" else "text/csv; charset=utf-8"
    return FileResponse(
        path,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{path.name}"', "Cache-Control": NO_STORE},
    )


@router.get("/api/correction/evaluations/{eval_id}/elea/config")
async def api_elea_config(request: Request, eval_id: str) -> JSONResponse:
    data = await _call(svc.get_elea_defaults, _base_dir(request), eval_id)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.post("/api/correction/evaluations/{eval_id}/elea/sync", status_code=202)
async def api_elea_sync(request: Request, eval_id: str) -> JSONResponse:
    payload = await _parse_body(request, EleaSyncRequest)
    await _call(svc.resolve_eval_dir, _base_dir(request), eval_id)
    # URL non Moodle/Éléa (cours, section ou devoir) : 400 immédiat, avant d'ouvrir Chrome
    info = await _call(svc.validate_elea_url, payload.target_url)
    if info["kind"] in ("course", "section") and not payload.create_title.strip():
        raise HTTPException(
            status_code=400,
            detail="URL de cours ou de section Éléa : indiquez le titre du devoir à créer.",
        )
    job_id = request.app.state.job_manager.submit(
        svc.run_elea_sync_job,
        _base_dir(request),
        eval_id,
        payload.target_url,
        payload.create_title,
        payload.section,
        payload.max_grade,
        label=f"Synchro Éléa · {eval_id}",
    )
    return JSONResponse({"job_id": job_id}, status_code=202, headers={"Cache-Control": NO_STORE})


# --------------------------------------------------------------------------- doutes QCM


class ResolveDoubtRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    letters: list[str] = Field(default_factory=list, max_length=26)


class AssociateStudentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    student_id: str = Field(default="", max_length=64)


def _eval_url(eval_id: str) -> str:
    return f"/api/correction/evaluations/{quote(eval_id, safe='')}"


@router.get("/api/correction/evaluations/{eval_id}/doutes")
async def api_doubts(request: Request, eval_id: str, noms: bool = False) -> JSONResponse:
    data = await _call(svc.list_ambiguous_qcm, _base_dir(request), eval_id, include_names=noms)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.get("/api/correction/evaluations/{eval_id}/doutes/{copy_id}/{qid}.webp")
async def api_doubt_crop(request: Request, eval_id: str, copy_id: str, qid: str) -> Response:
    content = await _call(svc.render_qcm_doubt_webp, _base_dir(request), eval_id, copy_id, qid)
    return Response(content=content, media_type="image/webp", headers={"Cache-Control": NO_STORE})


@router.post("/api/correction/evaluations/{eval_id}/doutes/{copy_id}/{qid}")
async def api_resolve_doubt(
    request: Request, eval_id: str, copy_id: str, qid: str, noms: bool = False
) -> JSONResponse:
    payload = await _parse_body(request, ResolveDoubtRequest)
    data = await _call(
        svc.resolve_ambiguous_qcm,
        _base_dir(request),
        eval_id,
        copy_id,
        qid,
        payload.letters,
        include_names=noms,
    )
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


# --------------------------------------------------------------------------- édition depuis la visionneuse


class CopyShortGradeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    points: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    comment: str | None = Field(default=None, max_length=svc.MAX_COMMENT)


@router.post("/api/correction/evaluations/{eval_id}/copies/{copy_id}/qcm/{qid}")
async def api_copy_set_qcm(
    request: Request, eval_id: str, copy_id: str, qid: str, noms: bool = False
) -> JSONResponse:
    payload = await _parse_body(request, ResolveDoubtRequest)
    data = await _call(
        svc.set_copy_qcm_answer,
        _base_dir(request),
        eval_id,
        copy_id,
        qid,
        payload.letters,
        include_names=noms,
    )
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.post("/api/correction/evaluations/{eval_id}/copies/{copy_id}/courtes/{qid}")
async def api_copy_grade_short(
    request: Request, eval_id: str, copy_id: str, qid: str, noms: bool = False
) -> JSONResponse:
    payload = await _parse_body(request, CopyShortGradeRequest)
    data = await _call(
        svc.grade_copy_short_answer,
        _base_dir(request),
        eval_id,
        copy_id,
        qid,
        payload.points,
        comment=payload.comment,
        include_names=noms,
    )
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


# --------------------------------------------------------------------------- association des noms


@router.get("/api/correction/evaluations/{eval_id}/noms")
async def api_name_associations(request: Request, eval_id: str) -> JSONResponse:
    data = await _call(svc.list_name_associations, _base_dir(request), eval_id)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.get("/api/correction/evaluations/{eval_id}/noms/{copy_id}/entete.webp")
async def api_name_header(request: Request, eval_id: str, copy_id: str) -> Response:
    content = await _call(svc.render_name_header_webp, _base_dir(request), eval_id, copy_id)
    return Response(content=content, media_type="image/webp", headers={"Cache-Control": NO_STORE})


class NameRecognitionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    engine: str = Field(default="ollama", max_length=20)
    force: bool = False
    # Confirmation RGPD explicite de l'enseignant (exigée pour Albert 🟡 par check_student_data_allowed)
    consent: bool = False


@router.post("/api/correction/evaluations/{eval_id}/noms/reconnaitre")
async def api_recognize_names(request: Request, eval_id: str) -> JSONResponse:
    # Déclarée avant /noms/{copy_id} : sinon « reconnaitre » serait pris pour un numéro de copie
    payload = await _parse_body(request, NameRecognitionRequest, optional=True)
    data = await _call(
        svc.run_smart_name_recognition,
        _base_dir(request),
        eval_id,
        request.app.state.privacy_state,
        engine=payload.engine,
        force=payload.force,
        consent=payload.consent,
    )
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.post("/api/correction/evaluations/{eval_id}/noms/{copy_id}")
async def api_set_copy_student(request: Request, eval_id: str, copy_id: str) -> JSONResponse:
    payload = await _parse_body(request, AssociateStudentRequest)
    data = await _call(svc.set_copy_student, _base_dir(request), eval_id, copy_id, payload.student_id)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


# --------------------------------------------------------------------------- absents & rattrapage


@router.get("/api/correction/evaluations/{eval_id}/absents")
async def api_missing_students(request: Request, eval_id: str) -> JSONResponse:
    data = await _call(svc.list_missing_students, _base_dir(request), eval_id)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.post("/api/correction/evaluations/{eval_id}/rattrapage")
async def api_generate_makeup(request: Request, eval_id: str) -> JSONResponse:
    path = await _call(svc.generate_makeup_pdf, _base_dir(request), eval_id)
    return JSONResponse(
        {"ok": True, "filename": path.name, "download_url": f"{_eval_url(eval_id)}/rattrapage.pdf"},
        headers={"Cache-Control": NO_STORE},
    )


@router.get("/api/correction/evaluations/{eval_id}/rattrapage.pdf")
async def api_download_makeup(request: Request, eval_id: str) -> FileResponse:
    path = await _call(svc.resolve_makeup_pdf, _base_dir(request), eval_id)
    return FileResponse(
        path,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{path.name}"', "Cache-Control": NO_STORE},
    )


# --------------------------------------------------------------------------- pages orphelines


class AssignOrphanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    copy_id: str | int
    page_num: int = Field(ge=1, le=svc.MAX_PAGE_NUM)
    rotate: int = Field(default=0, ge=0, le=270)
    student_id: str | None = Field(default=None, max_length=80)


@router.get("/api/correction/evaluations/{eval_id}/orphelines")
async def api_orphans(request: Request, eval_id: str) -> JSONResponse:
    data = await _call(svc.list_orphan_pages, _base_dir(request), eval_id)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.get("/api/correction/evaluations/{eval_id}/orphelines/{index}.webp")
async def api_orphan_webp(request: Request, eval_id: str, index: int, rotate: int = 0) -> Response:
    content = await _call(svc.render_orphan_webp, _base_dir(request), eval_id, index, rotate)
    # Les index se décalent après chaque rattachement : jamais mis en cache
    return Response(content=content, media_type="image/webp", headers={"Cache-Control": NO_STORE})


@router.post("/api/correction/evaluations/{eval_id}/orphelines/{index}/rattacher")
async def api_assign_orphan(request: Request, eval_id: str, index: int) -> JSONResponse:
    payload = await _parse_body(request, AssignOrphanRequest)
    data = await _call(
        svc.assign_orphan_page,
        _base_dir(request),
        eval_id,
        index,
        str(payload.copy_id),
        payload.page_num,
        rotate=payload.rotate,
        student_id=payload.student_id,
    )
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.post("/api/correction/evaluations/{eval_id}/orphelines/{index}/ignorer")
async def api_dismiss_orphan(request: Request, eval_id: str, index: int) -> JSONResponse:
    data = await _call(svc.dismiss_orphan_page, _base_dir(request), eval_id, index)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.post("/api/correction/evaluations/{eval_id}/copies/{copy_id}/relire")
async def api_reprocess_copy(request: Request, eval_id: str, copy_id: str) -> JSONResponse:
    data = await _call(svc.reprocess_copy_pages, _base_dir(request), eval_id, copy_id)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.post("/api/correction/evaluations/{eval_id}/copies/{copy_id}/supprimer")
async def api_delete_copy(request: Request, eval_id: str, copy_id: str) -> JSONResponse:
    data = await _call(svc.delete_copy, _base_dir(request), eval_id, copy_id)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


@router.post("/api/correction/evaluations/{eval_id}/copies/{copy_id}/pages/{page_num}/detacher")
async def api_detach_copy_page(request: Request, eval_id: str, copy_id: str, page_num: int) -> JSONResponse:
    data = await _call(svc.detach_copy_page, _base_dir(request), eval_id, copy_id, page_num)
    return JSONResponse(data, headers={"Cache-Control": NO_STORE})


# --------------------------------------------------------------------------- pré-correction IA (mosaïque)


class MosaicAiRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    engine: str = Field(default="ollama", max_length=20)
    target_qids: list[str] | None = Field(default=None, min_length=1, max_length=svc.MAX_TARGET_QIDS)
    # Confirmation RGPD explicite de l'enseignant (exigée pour Albert 🟡 par check_student_data_allowed)
    consent: bool = False


@router.post("/api/correction/evaluations/{eval_id}/mosaique/precorriger-ia", status_code=202)
async def api_mosaic_ai(request: Request, eval_id: str) -> JSONResponse:
    payload = await _parse_body(request, MosaicAiRequest, optional=True)
    privacy_state = request.app.state.privacy_state
    # Contrôles synchrones (moteur, RGPD, évaluation) avant de lancer la tâche de fond
    await _call(svc.check_ai_engine_allowed, privacy_state, payload.engine)
    await _call(svc.resolve_eval_dir, _base_dir(request), eval_id)
    job_id = request.app.state.job_manager.submit(
        svc.run_mosaic_ai_job,
        _base_dir(request),
        eval_id,
        privacy_state,
        engine=payload.engine,
        target_qids=payload.target_qids,
        consent=payload.consent,
        label=f"Pré-correction IA · {eval_id}",
    )
    return JSONResponse({"job_id": job_id}, status_code=202, headers={"Cache-Control": NO_STORE})


# --------------------------------------------------------------------------- PDF annotés fusionnés


class MergePdfRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    regenerate: bool = False


@router.post("/api/correction/evaluations/{eval_id}/copies/fusionner-pdf", status_code=202)
async def api_merge_pdf(request: Request, eval_id: str) -> JSONResponse:
    payload = await _parse_body(request, MergePdfRequest, optional=True)
    await _call(svc.resolve_eval_dir, _base_dir(request), eval_id)
    job_id = request.app.state.job_manager.submit(
        svc.build_merged_annotated_pdf,
        _base_dir(request),
        eval_id,
        regenerate=payload.regenerate,
        label=f"PDF copies annotées · {eval_id}",
    )
    return JSONResponse(
        {"job_id": job_id, "download_url": f"{_eval_url(eval_id)}/copies/fusionnees.pdf"},
        status_code=202,
        headers={"Cache-Control": NO_STORE},
    )
