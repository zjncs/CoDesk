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
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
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
    condition: str | None = None


class ExperimentConditionRequest(BaseModel):
    condition: str = "goal_and_materials"


class MaterialCreateRequest(BaseModel):
    kind: str = "url"
    label: str = ""
    url: str = ""
    app_name: str = ""
    window_title: str = ""
    screenshot_b64: str = ""
    status: str = "whitelisted"
    goal_title: str | None = None


class MaterialDecisionRequest(BaseModel):
    action: str = "accept"


class PersonalKnowledgeRequest(BaseModel):
    title: str
    method_text: str
    condition_text: str = ""
    source_ref: str = ""
    goal_title: str | None = None


class NoteCompileRequest(BaseModel):
    goal_title: str | None = None
    session_id: str | None = None


class NoteSaveRequest(BaseModel):
    content: str


class FrameIngestRequest(BaseModel):
    image_b64: str = ""
    app_hint: str = ""
    window_title: str = ""
    force_vlm: bool = False
    idle_seconds: float = Field(default=0, ge=0)
    session_id: str | None = None


_DEBUG_HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"/><title>CoDesk 实时观察与交互面板</title>
<style>
:root{--bg:#f8fafc;--card:#ffffff;--ink:#0f172a;--sub:#475569;--muted:#64748b;--border:#e2e8f0;--accent:#0f766e;--blue:#2563eb;--amber:#b45309}
*{box-sizing:border-box}
body{margin:0;padding:20px 24px 48px;background:var(--bg);color:var(--ink);font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","SF Pro Text",sans-serif;font-size:14px;line-height:1.6}
header{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:12px;margin-bottom:16px}
h1{font-size:19px;margin:0;color:#0f172a}
.controls{display:flex;align-items:center;gap:14px;font-size:13px;color:var(--sub)}
.controls label{display:inline-flex;align-items:center;gap:5px;cursor:pointer}
.btn{padding:5px 11px;border-radius:7px;border:1px solid var(--border);background:#fff;color:var(--ink);cursor:pointer;font-size:12.5px}
.btn:hover{background:#f1f5f9}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px;margin-bottom:18px}
.kpi{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:12px 14px}
.kpi .lbl{font-size:11.5px;color:var(--muted)}
.kpi .val{font-size:18px;font-weight:700;color:#0f172a;margin-top:2px;font-family:ui-monospace,Menlo,monospace}
.kpi .hint{font-size:11.5px;color:var(--sub);margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.grid{display:grid;grid-template-columns:1.35fr 1fr;gap:16px;align-items:start}
@media(max-width:900px){.grid{grid-template-columns:1fr}}
.panel{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:16px 18px}
.panel h2{font-size:15px;margin:0 0 12px;padding-bottom:8px;border-bottom:1px solid var(--border);display:flex;justify-content:space-between;align-items:center}
.feed{display:flex;flex-direction:column;gap:10px}
.item{border:1px solid var(--border);border-left:4px solid #94a3b8;border-radius:8px;padding:10px 13px;background:#fcfdff}
.item.vlm{border-left-color:var(--accent);background:#f0fdfa}
.item.chat{border-left-color:var(--blue);background:#eff6ff}
.item.graph{border-left-color:#6366f1;background:#eef2ff}
.item.privacy{border-left-color:#e11d48;background:#fff1f2}
.item .top{display:flex;justify-content:space-between;align-items:center;gap:8px;font-size:12px;color:var(--muted);margin-bottom:5px}
.pill{display:inline-block;padding:1px 7px;border-radius:999px;font-size:11px;font-weight:600;background:#e2e8f0;color:#334155}
.pill.vlm{background:#ccfbf1;color:#0f766e}
.pill.chat{background:#dbeafe;color:#1d4ed8}
.pill.done{background:#dcfce7;color:#15803d}
.item .body{font-size:13.5px;color:var(--ink);white-space:pre-wrap}
.cap{border:1px solid var(--border);border-radius:9px;padding:11px 13px;margin-bottom:10px;background:#fafafa}
.cap .ctitle{font-weight:700;font-size:14px;display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:6px}
.cap .cdraft{font-size:13px;color:var(--ink);margin-bottom:6px}
.cap .cnext{font-size:12.5px;color:var(--accent);background:#f0fdfa;padding:6px 9px;border-radius:6px}
.chat-msg{padding:8px 11px;border-radius:9px;margin-bottom:8px;font-size:13px}
.chat-msg.user{background:#eff6ff;border:1px solid #bfdbfe}
.chat-msg.assistant{background:#f8fafc;border:1px solid var(--border)}
details{margin-top:6px;font-size:11.5px;color:var(--muted)}
pre{margin:6px 0 0;padding:8px;background:#0f172a;color:#e2e8f0;border-radius:6px;overflow:auto;max-height:180px;font-size:11px}
.empty{color:var(--muted);font-size:13px;padding:18px 0;text-align:center}
</style></head><body>
<header>
  <h1>🐾 CoDesk 后台实时观察与交互面板</h1>
  <div class="controls">
    <label><input type="checkbox" id="showLow"/> 显示底层跳帧（L0/L1）</label>
    <label><input type="checkbox" id="autoRefresh" checked/> 自动刷新 (2.5s)</label>
    <button class="btn" id="refreshBtn">立即刷新</button>
  </div>
</header>
<div class="kpis" id="kpis"></div>
<div class="grid">
  <div class="panel">
    <h2><span>实时看图与交互时间轴</span><span id="feedCount" class="pill">0 条</span></h2>
    <div class="feed" id="feed"></div>
  </div>
  <div style="display:flex;flex-direction:column;gap:16px">
    <div class="panel">
      <h2><span>当前工作停点胶囊</span><span id="capCount" class="pill">0 条</span></h2>
      <div id="caps"></div>
    </div>
    <div class="panel">
      <h2><span>快聊交互记录</span><span id="chatCount" class="pill">0 条</span></h2>
      <div id="chats"></div>
    </div>
    <div class="panel">
      <h2><span>已沉淀 Skills</span><span id="skillCount" class="pill">0 个</span></h2>
      <div id="skills"></div>
    </div>
  </div>
</div>
<script>
const token = new URLSearchParams(location.search).get('token') || '';
const headers = {'X-CoDesk-Token': token};
const esc = s => String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
const fmtMMSS = sec => { const n = Math.max(0, Math.floor(sec||0)); return String(Math.floor(n/60)).padStart(2,'0')+':'+String(n%60).padStart(2,'0'); };

async function load(){
  if (document.querySelector('details[open]') || (window.getSelection && window.getSelection().toString())) return;
  const [s, u, sk] = await Promise.all([
    fetch('/api/state', {headers}).then(r=>r.json()).catch(()=>({})),
    fetch('/api/usage', {headers}).then(r=>r.json()).catch(()=>({})),
    fetch('/api/skills', {headers}).then(r=>r.json()).catch(()=>({skills:[],count:0})),
  ]);
  const vg = s.visual_gate || {};
  document.getElementById('kpis').innerHTML = [
    {lbl:'当前会话状态', val: s.session_status || 'idle', hint: '目标：' + (s.daily_goal || '未设置') + ' · ' + fmtMMSS(s.active_sec)},
    {lbl:'L2 多模态看图', val: `${vg.l2_vlm_calls||0} 次`, hint: `L0 静屏跳过 ${vg.l0_skipped||0} 帧 · 省流 ${Math.round((vg.vlm_save_ratio||0)*100)}%`},
    {lbl:'今日模型消耗', val: `¥${Number(u.total_cost_cny||0).toFixed(4)}`, hint: `今日调用 ${u.total_calls||0} 次 · 平均 ${Math.round(u.avg_latency_ms||0)}ms`},
    {lbl:'胶囊 / Skills', val: `${(s.capsules||[]).length} / ${sk.count||0}`, hint: `桌宠状态：${s.pet_state||'IDLE'}`},
  ].map(k=>`<div class="kpi"><div class="lbl">${esc(k.lbl)}</div><div class="val">${esc(k.val)}</div><div class="hint">${esc(k.hint)}</div></div>`).join('');

  const showLow = document.getElementById('showLow').checked;
  const traces = (s.traces||[]).slice().reverse().filter(t => {
    if (showLow) return true;
    const title = t.title || '';
    if (t.kind === 'SENSING' && !title.includes('L2 视觉模型看图')) return false;
    if (t.kind === 'PRIVACY' && (t.summary||'').includes('硬删除 0 帧')) return false;
    if (t.kind === 'COGNITIVE_GAP' || t.kind === 'DIFF') return false;
    return true;
  });
  document.getElementById('feedCount').textContent = `${traces.length} 条`;
  document.getElementById('feed').innerHTML = traces.slice(0, 40).map(t => {
    const isVlm = (t.title||'').includes('L2 视觉模型看图');
    const cls = isVlm ? 'vlm' : (t.kind === 'CHAT' ? 'chat' : (t.kind === 'GRAPH' || t.kind === 'STRATEGY' ? 'graph' : (t.kind === 'PRIVACY' ? 'privacy' : '')));
    const pillCls = isVlm ? 'vlm' : (t.kind === 'CHAT' ? 'chat' : '');
    const mainText = (isVlm && t.payload && t.payload.visual_summary) ? t.payload.visual_summary : (t.summary || '');
    return `<div class="item ${cls}">
      <div class="top">
        <span><span class="pill ${pillCls}">${esc(isVlm ? 'VLM 看图' : t.kind)}</span> <b>${esc(t.title||'')}</b></span>
        <span>${esc(t.clock||'')} ${t.duration_ms!=null ? '· ' + Math.round(t.duration_ms) + 'ms' : ''}</span>
      </div>
      <div class="body">${esc(mainText)}</div>
      <details><summary>原始参数</summary><pre>${esc(JSON.stringify(t.payload||{}, null, 2))}</pre></details>
    </div>`;
  }).join('') || '<div class="empty">暂无高价值视觉或交互记录。打开桌宠点「开始看屏」后，每次 VLM 看图与对话过程会实时出现在这里。</div>';

  const caps = s.capsules || [];
  document.getElementById('capCount').textContent = `${caps.length} 条`;
  document.getElementById('caps').innerHTML = caps.map(c => `
    <div class="cap">
      <div class="ctitle"><span>${esc(c.title||'未命名停点')}</span><span class="pill ${c.status==='confirmed'?'done':''}">${esc(c.status||'draft')}</span></div>
      <div class="cdraft">${esc(c.confirmed_stop_point || c.inferred_draft || '')}</div>
      ${c.next_step ? `<div class="cnext">下一步：${esc(c.next_step)}</div>` : ''}
    </div>
  `).join('') || '<div class="empty">暂无停点胶囊</div>';

  const chats = s.chat_history || [];
  document.getElementById('chatCount').textContent = `${chats.length} 条`;
  document.getElementById('chats').innerHTML = chats.slice(-10).map(m =>
    `<div class="chat-msg ${m.role==='user'?'user':'assistant'}"><b>${m.role==='user'?'我':'CoDesk'}：</b>${esc(m.text||m.content||'')}</div>`
  ).join('') || '<div class="empty">暂无快聊记录</div>';

  const skills = sk.skills || [];
  document.getElementById('skillCount').textContent = `${skills.length} 个`;
  document.getElementById('skills').innerHTML = skills.map(x =>
    `<div class="cap"><div class="ctitle"><span>${esc(x.skill_id||x.path)}</span><span class="pill done">Skill</span></div><div class="cdraft">${esc((x.preview||'').slice(0,220))}</div></div>`
  ).join('') || '<div class="empty">确认过有效排错或工作流卡片后会自动沉淀到这里</div>';
}

document.getElementById('refreshBtn').onclick = load;
document.getElementById('showLow').onchange = load;
load();
setInterval(() => { if (document.getElementById('autoRefresh').checked) load(); }, 2500);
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
            if (
                (request.url.path == "/debug" and os.environ.get("CODESK_DEBUG") == "1")
                or request.url.path.startswith("/api/notes/assets/")
            ):
                supplied = supplied or request.query_params.get("token", "")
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
        return active_hub.chat(text, session_id=body.session_id, condition=body.condition)

    @app.post("/api/experiment/condition")
    async def api_experiment_condition(body: ExperimentConditionRequest) -> dict[str, Any]:
        try:
            cond = active_hub.set_experiment_condition(body.condition)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"experiment_condition": cond}

    @app.get("/api/materials")
    async def api_list_materials(goal_title: str | None = None) -> dict[str, Any]:
        return active_hub.list_materials(goal_title=goal_title)

    @app.post("/api/materials")
    async def api_add_material(body: MaterialCreateRequest) -> dict[str, Any]:
        mat = active_hub.add_material(
            kind=body.kind,
            label=body.label,
            url=body.url,
            app_name=body.app_name,
            window_title=body.window_title,
            screenshot_b64=body.screenshot_b64,
            status=body.status,
            goal_title=body.goal_title,
        )
        return {"material": mat, "materials": active_hub.list_materials(body.goal_title)}

    @app.post("/api/materials/{material_id}/decision")
    async def api_decide_material(material_id: str, body: MaterialDecisionRequest) -> dict[str, Any]:
        try:
            res = active_hub.decide_material(material_id, body.action)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if res is None:
            raise HTTPException(status_code=404, detail="未找到该材料。")
        return {"result": res, "materials": active_hub.list_materials()}

    @app.get("/api/materials/{material_id}/screenshot")
    async def api_material_screenshot(material_id: str) -> dict[str, Any]:
        snap = active_hub.get_material_screenshot(material_id)
        if snap is None:
            raise HTTPException(status_code=404, detail="该材料没有保存画面快照。")
        return snap

    @app.get("/api/timeline")
    async def api_timeline(session_id: str | None = None, limit: int = Query(default=30, ge=1, le=200)) -> dict[str, Any]:
        return {"items": active_hub.get_timeline(session_id=session_id, limit=limit)}

    @app.get("/api/timeline/{event_id}/screenshot")
    async def api_timeline_screenshot(event_id: str, session_id: str | None = None) -> dict[str, Any]:
        snap = active_hub.get_event_screenshot(event_id, session_id=session_id)
        if snap is None:
            raise HTTPException(status_code=404, detail="未找到对应的原始画面。")
        return snap

    @app.get("/api/trajectory")
    async def api_trajectory(session_id: str | None = None) -> dict[str, Any]:
        return active_hub.get_trajectory(session_id=session_id)

    @app.get("/api/notes")
    async def api_list_notes() -> dict[str, Any]:
        return {"items": active_hub.list_notes()}

    @app.post("/api/notes/compile")
    async def api_compile_note(body: NoteCompileRequest | None = None) -> dict[str, Any]:
        req = body or NoteCompileRequest()
        note = active_hub.compile_session_note(
            goal_title=req.goal_title, session_id=req.session_id
        )
        return {"note": note, "items": active_hub.list_notes()}

    @app.put("/api/notes/{slug}")
    async def api_save_note(slug: str, body: NoteSaveRequest) -> dict[str, Any]:
        note = active_hub.save_note(slug, body.content)
        return {"note": note, "items": active_hub.list_notes()}

    @app.delete("/api/notes/{slug}")
    async def api_delete_note(slug: str) -> dict[str, Any]:
        deleted = active_hub.delete_note(slug)
        if not deleted:
            raise HTTPException(status_code=404, detail="未找到该笔记。")
        return {"deleted": True, "items": active_hub.list_notes()}

    @app.get("/api/notes/assets/{filename}")
    async def api_note_asset(filename: str) -> FileResponse:
        path = active_hub.get_note_asset_path(filename)
        if path is None:
            raise HTTPException(status_code=404, detail="未找到该图片资源。")
        return FileResponse(path, media_type="image/jpeg")

    @app.get("/api/knowledge")
    async def api_list_knowledge() -> dict[str, Any]:
        return {"items": active_hub.list_personal_knowledge()}

    @app.post("/api/knowledge")
    async def api_create_knowledge(body: PersonalKnowledgeRequest) -> dict[str, Any]:
        try:
            item = active_hub.save_personal_knowledge(
                title=body.title,
                method_text=body.method_text,
                condition_text=body.condition_text,
                source_ref=body.source_ref,
                goal_title=body.goal_title,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"item": item, "items": active_hub.list_personal_knowledge()}

    @app.put("/api/knowledge/{item_id}")
    async def api_update_knowledge(item_id: str, body: PersonalKnowledgeRequest) -> dict[str, Any]:
        try:
            item = active_hub.save_personal_knowledge(
                item_id=item_id,
                title=body.title,
                method_text=body.method_text,
                condition_text=body.condition_text,
                source_ref=body.source_ref,
                goal_title=body.goal_title,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"item": item, "items": active_hub.list_personal_knowledge()}

    @app.delete("/api/knowledge/{item_id}")
    async def api_delete_knowledge(item_id: str) -> dict[str, Any]:
        deleted = active_hub.delete_personal_knowledge(item_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="未找到该知识条目。")
        return {"deleted": True, "items": active_hub.list_personal_knowledge()}

    @app.get("/api/debug/runs")
    async def api_debug_runs(limit: int = Query(default=40, ge=1, le=200)) -> dict[str, Any]:
        return {"items": active_hub.list_debug_runs(limit=limit)}

    @app.delete("/api/debug/runs")
    async def api_clear_debug_runs(session_id: str | None = None) -> dict[str, Any]:
        cleared = active_hub.clear_debug_runs(session_id=session_id)
        return {"cleared": cleared}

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
