"""FastAPI application and WebSocket live-stream endpoint for CoDesk."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from codesk.server.hub import CoDeskHub


class SessionStartRequest(BaseModel):
    goal: str | None = None
    goal_title: str | None = None
    capture_mode: str | None = None
    strategy: str | None = None
    target_minutes: int = Field(default=60, ge=1, le=1440)


class GoalRequest(BaseModel):
    title: str | None = None
    goal: str | None = None
    text: str | None = None
    target_minutes: int = Field(default=60, ge=1, le=1440)
    date_str: str | None = None


class CapsuleConfirmRequest(BaseModel):
    action: str = "confirm"
    status: str | None = None
    confirmed_stop_point: str | None = None
    conf_text: str | None = None
    next_step: str | None = None
    conf_next_step: str | None = None
    edited_title: str | None = None
    preference_note: str | None = None


class PrivacyRedactRequest(BaseModel):
    session_id: str | None = None
    start_sec: float | None = None
    end_sec: float | None = None
    window_minutes: float | None = None
    keywords: list[str] = Field(default_factory=list)
    reason: str = "user_requested_range_delete"


class ChatRequest(BaseModel):
    text: str | None = None
    message: str | None = None
    session_id: str | None = None


def _resolve_ui_dir() -> Path:
    # src/codesk/server/app.py -> repo root -> desktop/ui
    repo_root = Path(__file__).resolve().parents[3]
    return repo_root / "desktop" / "ui"


def create_app(hub: CoDeskHub | None = None) -> FastAPI:
    """Create and configure the CoDesk FastAPI application."""
    active_hub = hub or CoDeskHub()
    app = FastAPI(
        title="CoDesk Companion Server",
        version="0.2.0",
        description="CoDesk desktop companion REST + WebSocket API",
    )
    app.state.hub = active_hub

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def no_cache_middleware(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        return response

    ui_dir = _resolve_ui_dir()
    if ui_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(ui_dir)), name="static")

    @app.get("/", include_in_schema=False)
    async def serve_index() -> Any:
        index_path = ui_dir / "index.html"
        if index_path.is_file():
            return FileResponse(
                str(index_path),
                headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
            )
        return JSONResponse(
            {
                "service": "codesk",
                "status": "ok",
                "message": "CoDesk API is running; desktop/ui/index.html not found.",
            }
        )

    @app.get("/api/health")
    async def api_health() -> dict[str, Any]:
        st = active_hub.get_state()
        return {
            "status": "ok",
            "service": "codesk",
            "version": "0.2.0",
            "capture_mode": st["capture_mode"],
            "session_status": st["session_status"],
        }

    @app.get("/api/state")
    async def api_state() -> dict[str, Any]:
        return active_hub.get_state()

    @app.post("/api/session/start")
    async def api_session_start(
        body: SessionStartRequest | None = None,
    ) -> dict[str, Any]:
        req = body or SessionStartRequest()
        resolved_goal = req.goal or req.goal_title
        return active_hub.start_session(
            goal=resolved_goal,
            capture_mode=req.capture_mode,
            strategy=req.strategy,
            target_minutes=req.target_minutes,
        )

    @app.post("/api/session/pause")
    async def api_session_pause() -> dict[str, Any]:
        return active_hub.pause_session()

    @app.post("/api/session/resume")
    async def api_session_resume() -> dict[str, Any]:
        return active_hub.resume_session()

    @app.post("/api/session/end")
    async def api_session_end() -> dict[str, Any]:
        return active_hub.end_session()

    @app.post("/api/goal")
    async def api_goal(body: GoalRequest) -> dict[str, Any]:
        title = (body.title or body.goal or body.text or "").strip()
        if not title:
            raise HTTPException(status_code=422, detail="Goal title is required.")
        goal = active_hub.set_daily_goal(
            title,
            target_minutes=body.target_minutes,
            date_str=body.date_str,
        )
        return {
            "goal": goal.to_dict(),
            "daily_goal": goal.title,
            "state": active_hub.get_state(),
        }

    @app.post("/api/capsule/{capsule_id}/confirm")
    async def api_capsule_confirm(
        capsule_id: str,
        body: CapsuleConfirmRequest | None = None,
    ) -> dict[str, Any]:
        req = body or CapsuleConfirmRequest()
        action = req.action
        if req.status and req.status.lower() in {"rejected", "deleted"}:
            action = "delete"
        elif req.status and req.status.lower() == "edited":
            action = "edit"

        stop_point = (
            req.confirmed_stop_point
            if req.confirmed_stop_point is not None
            else req.conf_text
        )
        next_step = (
            req.next_step if req.next_step is not None else req.conf_next_step
        )

        updated = active_hub.confirm_capsule(
            capsule_id,
            action=action,
            confirmed_stop_point=stop_point,
            next_step=next_step,
            edited_title=req.edited_title,
            preference_note=req.preference_note,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Capsule '{capsule_id}' not found.")
        return {"capsule": updated, "status": updated["status"]}

    @app.post("/api/privacy/redact")
    async def api_privacy_redact(
        body: PrivacyRedactRequest | None = None,
    ) -> dict[str, Any]:
        req = body or PrivacyRedactRequest()
        receipt = active_hub.redact_privacy_segment(
            session_id=req.session_id,
            start_sec=req.start_sec,
            end_sec=req.end_sec,
            window_minutes=req.window_minutes,
            keywords=req.keywords,
            reason=req.reason,
        )
        return {
            "receipt": receipt.to_dict(),
            "redacted_frames": receipt.redacted_frames,
            "deleted_bytes": receipt.deleted_bytes,
        }

    @app.post("/api/chat")
    async def api_chat(body: ChatRequest) -> dict[str, Any]:
        text = (body.text or body.message or "").strip()
        if not text:
            raise HTTPException(status_code=422, detail="Chat text is required.")
        return active_hub.chat(text, session_id=body.session_id)

    @app.get("/api/daily-report")
    async def api_daily_report(
        date_str: str | None = Query(default=None),
    ) -> dict[str, Any]:
        return active_hub.get_daily_report(date_str=date_str)

    @app.websocket("/ws/live")
    async def ws_live(websocket: WebSocket) -> None:
        await websocket.accept()
        queue = active_hub.broadcaster.subscribe()
        try:
            await websocket.send_json({"type": "state", "data": active_hub.get_state()})

            async def _sender() -> None:
                while True:
                    msg = await queue.get()
                    await websocket.send_json(msg)

            async def _receiver() -> None:
                while True:
                    raw = await websocket.receive_text()
                    if raw.strip().lower() == "ping":
                        await websocket.send_json({"type": "pong"})

            sender_task = asyncio.create_task(_sender())
            receiver_task = asyncio.create_task(_receiver())
            done, pending = await asyncio.wait(
                {sender_task, receiver_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            for task in done:
                exc = task.exception()
                if exc and not isinstance(exc, (WebSocketDisconnect, asyncio.CancelledError)):
                    raise exc
        except WebSocketDisconnect:
            pass
        finally:
            active_hub.broadcaster.unsubscribe(queue)

    return app
