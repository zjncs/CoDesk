"""FastAPI application and WebSocket live-stream endpoint for CoDesk."""

from __future__ import annotations

import asyncio
import base64
import os
from hmac import compare_digest
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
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
    keep: bool | None = None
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


class FrameIngestRequest(BaseModel):
    image_b64: str = ""
    app_hint: str = ""
    window_title: str = ""
    force_vlm: bool = False
    idle_seconds: float = Field(default=0, ge=0)
    session_id: str | None = None


_DEBUG_HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"/><title>CoDesk Developer Debug Trace</title>
<style>
body{margin:0;padding:18px;background:#090c12;color:#e2e8f0;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}
h1{font-size:15px;margin:0 0 12px;color:#7dd3fc}
.bar{display:flex;gap:10px;margin-bottom:14px;color:#94a3b8}
.row{padding:8px 10px;border-left:3px solid #38bdf8;background:#111622;margin-bottom:6px;border-radius:6px}
.meta{color:#94a3b8;font-size:11px;margin-bottom:4px}
pre{margin:6px 0 0;padding:8px;background:#06080d;border-radius:6px;overflow:auto;max-height:180px;color:#cbd5e1}
</style></head><body>
<h1>CoDesk Developer Trace Console (Backend Only)</h1>
<div class="bar" id="bar">Loading...</div>
<div id="list"></div>
<script>
async function load(){
  const s = await fetch('/api/state', {headers:{'X-CoDesk-Token':new URLSearchParams(location.search).get('token')||''}}).then(r=>r.json());
  document.getElementById('bar').textContent =
    `status=${s.session_status} | active=${Math.round(s.active_sec||0)}s | mode=${s.capture_mode} | pet=${s.pet_state} | capsules=${(s.capsules||[]).length} | traces=${(s.traces||[]).length}`;
  const list = (s.traces||[]).slice(-60).reverse();
  document.getElementById('list').innerHTML = list.map(t =>
    `<div class="row"><div class="meta">${t.clock||''} · <b>${t.kind}</b> ${t.duration_ms!=null?`(${Math.round(t.duration_ms)}ms)`:''}</div>`+
    `<div>${t.title||''} — ${t.summary||''}</div>`+
    `<pre>${JSON.stringify(t.payload||{}, null, 2)}</pre></div>`
  ).join('') || '<div style="color:#64748b">No traces yet. Start a session from the CoDesk desktop pet.</div>';
}
load(); setInterval(load, 2000);
</script></body></html>"""


def create_app(hub: CoDeskHub | None = None) -> FastAPI:
    """Create and configure the CoDesk FastAPI backend for the Desktop Pet app."""
    active_hub = hub or CoDeskHub()
    app_token = os.environ.get("CODESK_APP_TOKEN", "")
    app = FastAPI(
        title="CoDesk Companion Engine",
        version="0.2.0",
        description="CoDesk desktop pet REST + WebSocket backend engine",
    )
    app.state.hub = active_hub

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["null", "http://127.0.0.1:8895"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def no_cache_middleware(request: Request, call_next: Any) -> Any:
        origin = request.headers.get("origin")
        if origin not in {None, "null", "http://127.0.0.1:8895"}:
            return JSONResponse({"detail": "CoDesk is a local desktop service."}, status_code=403)
        if app_token and request.method != "OPTIONS":
            supplied = request.headers.get("x-codesk-token", "")
            if request.url.path == "/debug" and os.environ.get("CODESK_DEBUG") == "1":
                supplied = request.query_params.get("token", "")
            if not compare_digest(supplied.encode(), app_token.encode()):
                return JSONResponse({"detail": "Desktop access token required."}, status_code=401)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        return response

    @app.get("/", include_in_schema=False)
    async def serve_root() -> JSONResponse:
        return JSONResponse(
            {
                "service": "codesk",
                "status": "ok",
                "mode": "desktop-pet-engine",
                "debug_url": "/debug",
            }
        )

    @app.get("/debug", include_in_schema=False)
    async def serve_debug() -> HTMLResponse:
        if os.environ.get("CODESK_DEBUG") != "1":
            raise HTTPException(status_code=404)
        return HTMLResponse(_DEBUG_HTML)

    @app.get("/api/health")
    async def api_health() -> dict[str, Any]:
        st = active_hub.get_health_snapshot()
        return {
            "status": "ok",
            "service": "codesk",
            "version": "0.2.0",
            "api_revision": 3,
            "capture_mode": st["capture_mode"],
            "session_status": st["session_status"],
            "session_id": st["session_id"],
        }

    @app.get("/api/state")
    async def api_state(desktop: bool = False) -> dict[str, Any]:
        return active_hub.get_state(include_diagnostics=not desktop, include_capsules=not desktop)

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
        if req.keep is False:
            action = "delete"
        elif req.status and req.status.lower() in {"rejected", "deleted"}:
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
        try:
            receipt = active_hub.redact_privacy_segment(
                session_id=req.session_id,
                start_sec=req.start_sec,
                end_sec=req.end_sec,
                window_minutes=req.window_minutes,
                keywords=req.keywords,
                reason=req.reason,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "receipt": receipt.to_dict(),
            "redacted_frames": receipt.redacted_frames,
            "deleted_bytes": receipt.deleted_bytes,
        }

    @app.post("/api/chat")
    def api_chat(body: ChatRequest) -> dict[str, Any]:
        text = (body.text or body.message or "").strip()
        if not text:
            raise HTTPException(status_code=422, detail="Chat text is required.")
        return active_hub.chat(text, session_id=body.session_id)

    @app.post("/api/task/dismiss")
    async def api_dismiss_task() -> dict[str, bool]:
        active_hub.dismiss_task_cue()
        return {"ok": True}

    _electron_frame_counter = {"count": 0, "session": None}

    @app.post("/api/frame/ingest")
    def api_frame_ingest(body: FrameIngestRequest) -> dict[str, Any]:
        """Accept a live JPEG frame captured directly by Electron desktopCapturer."""
        if len(body.image_b64) > 3_000_000:
            raise HTTPException(status_code=413, detail="Screenshot is too large.")
        raw_bytes = b""
        if body.image_b64:
            try:
                raw_bytes = base64.b64decode(body.image_b64)
            except Exception:
                raw_bytes = b""
        if not raw_bytes:
            raise HTTPException(status_code=422, detail="A valid screenshot is required.")
        if active_hub.get_health_snapshot()["session_status"] != "active":
            raise HTTPException(status_code=409, detail="Screen capture is not active.")
        app_hint = body.app_hint.strip()
        win_title = body.window_title.strip()
        if not app_hint and active_hub._capture_mode == "pixel_plus_ax":
            app_hint, win_title = active_hub._read_macos_frontmost_app()
        res = active_hub.ingest_frame(
            image_bytes=raw_bytes or None,
            app_hint=app_hint,
            window_title=win_title,
            auto_start=False, idle_seconds=body.idle_seconds, expected_session_id=body.session_id,
        )
        if not res.get("skipped"):
            sid = res.get("session_id")
            if sid != _electron_frame_counter["session"]:
                _electron_frame_counter.update(count=0, session=sid)
            _electron_frame_counter["count"] += 1
            if _electron_frame_counter["count"] % 6 == 0:
                sid = res.get("session_id")
                if sid:
                    with active_hub._lock:
                        if active_hub._session_id == sid and active_hub._clock.status == "active":
                            live_res = active_hub.harness.run_pipeline(
                                sid,
                                events=active_hub.harness.get_session_events(sid)[-300:],
                                strategy=active_hub._strategy,
                                goal_title=active_hub._goal_title,
                                capture_mode=active_hub._capture_mode,
                            )
                            active_hub._last_result = live_res
                            from codesk.server.hub import serialize_capsule_for_api
                            caps_out = [serialize_capsule_for_api(c) for c in live_res.capsules]
                        else:
                            caps_out = []
                    for cap_dict in caps_out:
                        active_hub.broadcaster.publish("capsule", cap_dict)
        return res

    @app.get("/api/daily-report")
    async def api_daily_report(
        date_str: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    ) -> dict[str, Any]:
        return active_hub.get_daily_report(date_str=date_str)

    @app.get("/api/resumption")
    async def api_resumption() -> dict[str, Any]:
        return active_hub.get_resumption_snapshot()

    @app.get("/api/memory/library")
    def api_library() -> dict[str, list[str]]:
        return active_hub.get_library()

    @app.get("/api/settings")
    async def api_get_settings() -> dict[str, Any]:
        return active_hub.get_settings()

    @app.post("/api/settings")
    async def api_update_settings(body: dict[str, Any]) -> dict[str, Any]:
        return active_hub.update_settings(body)

    @app.get("/api/permissions")
    async def api_permissions() -> dict[str, Any]:
        return active_hub.check_permissions()

    @app.get("/api/memory/files")
    async def api_memory_files() -> dict[str, Any]:
        return active_hub.list_memory_files()

    @app.get("/api/skills")
    async def api_skills() -> dict[str, Any]:
        all_files = active_hub.list_memory_files().get("files", [])
        skills = [f for f in all_files if str(f.get("path", "")).startswith("skills/")]
        return {"skills": skills, "count": len(skills)}

    @app.post("/api/curate")
    async def api_curate() -> dict[str, Any]:
        return active_hub.run_curator()

    @app.get("/api/usage")
    async def api_usage(date_str: str | None = Query(default=None)) -> dict[str, Any]:
        return active_hub.get_usage_summary(date_str=date_str)

    @app.get("/api/memory/slots")
    async def api_memory_slots() -> dict[str, Any]:
        return active_hub.list_memory_slots()

    @app.post("/api/memory/audit")
    async def api_memory_audit() -> dict[str, int]:
        return active_hub.audit_memory_lifecycle()

    @app.websocket("/ws/live")
    async def ws_live(websocket: WebSocket) -> None:
        supplied = websocket.query_params.get("token", "")
        if (
            websocket.headers.get("origin") not in {None, "null", "http://127.0.0.1:8895"}
            or (app_token and not compare_digest(supplied.encode(), app_token.encode()))
        ):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        queue = active_hub.broadcaster.subscribe()
        try:
            diagnostics = os.environ.get("CODESK_DEBUG") == "1"
            await websocket.send_json({"type": "state", "data": active_hub.get_state(include_diagnostics=diagnostics, include_capsules=diagnostics)})

            async def _sender() -> None:
                while True:
                    msg = await queue.get()
                    if not diagnostics and msg["type"] == "state":
                        msg = {**msg, "data": {**msg["data"], "traces": [], "capsules": []}}
                    if not diagnostics and msg["type"] == "capsule":
                        details = msg["data"]
                        msg = {**msg, "data": {"id": details.get("id"), "status": details.get("status")}}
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
