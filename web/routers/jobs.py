# SPDX-License-Identifier: AGPL-3.0-or-later
"""API des tâches de fond : liste, détail, annulation et flux SSE de progression."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from web.jobs import Job, JobManager

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


def _manager(request: Request) -> JobManager:
    return request.app.state.job_manager


def _get_job(request: Request, jid: str) -> Job:
    job = _manager(request).get(jid)
    if job is None:
        raise HTTPException(status_code=404, detail="Tâche inconnue")
    return job


def _parse_last_id(raw: str | None) -> int:
    try:
        return int(str(raw).strip()) if raw is not None else -1
    except ValueError:
        return -1


@router.get("")
async def list_jobs(request: Request, limit: int = 20) -> dict[str, Any]:
    jobs = _manager(request).list_recent(limit=max(1, min(limit, 100)))
    return {"jobs": [job.to_dict() for job in jobs]}


@router.get("/{jid}")
async def get_job(request: Request, jid: str) -> dict[str, Any]:
    return _get_job(request, jid).to_dict()


@router.delete("/{jid}")
async def cancel_job(request: Request, jid: str) -> dict[str, Any]:
    job = _get_job(request, jid)
    cancelled = _manager(request).cancel(jid)
    return {"id": job.id, "cancelled": cancelled, "status": job.status}


@router.get("/{jid}/events")
async def job_events(request: Request, jid: str, last_id: int | None = None) -> StreamingResponse:
    _get_job(request, jid)
    header_id = request.headers.get("last-event-id")
    start = _parse_last_id(header_id) if header_id is not None else (last_id if last_id is not None else -1)
    return StreamingResponse(
        _manager(request).stream(jid, last_id=start),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
