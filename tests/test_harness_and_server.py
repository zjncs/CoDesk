"""End-to-end tests for AgentHarness pipeline, TraceSpan emission, FastAPI endpoints, and no-store headers."""

from __future__ import annotations

import io
from PIL import Image, ImageDraw
from fastapi.testclient import TestClient

from codesk.core.harness import AgentHarness, TraceSpan
from codesk.core.workspace_graph import FrameEvent
from codesk.sensing.screen_capture import CapturedFrame
from codesk.server.app import create_app
from codesk.server.hub import CoDeskHub


def _png(bg: tuple[int, int, int], rect: tuple[int, int, int, int] | None = None) -> bytes:
    img = Image.new("RGB", (320, 180), bg)
    if rect is not None:
        ImageDraw.Draw(img).rectangle(rect, fill=(25, 25, 220))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_agent_harness_end_to_end_pipeline_and_traces() -> None:
    emitted: list[TraceSpan] = []
    harness = AgentHarness(on_trace=emitted.append)

    f1 = CapturedFrame(1000, 0.0, _png((240, 240, 240)), 320, 180)
    f2 = CapturedFrame(31000, 30.0, _png((240, 240, 240), (80, 40, 240, 140)), 320, 180)

    ev1, diff1, pet1 = harness.ingest_frame(
        "sess_h1",
        f1,
        app_hint="Preview",
        window_title="Diffusion_Models.pdf",
        injected_ocr="DDPM reverse process variance schedule beta_t",
    )
    ev2, diff2, pet2 = harness.ingest_frame(
        "sess_h1",
        f2,
        app_hint="VSCode",
        window_title="ddpm_sampler.py",
        injected_ocr="def p_sample(x_t, t): RuntimeError shape mismatch",
    )
    assert diff1.is_keyframe is True
    assert diff2.is_keyframe is True
    assert pet1.value in {"NOTING_DIFF", "COMPANION_QUIET"}
    assert ev1.image_b64 and ev2.image_b64

    result = harness.run_pipeline(
        "sess_h1",
        strategy="study_notes",
        goal_title="理解 DDPM 采样公式并跑通代码",
    )
    assert len(result.graph.nodes) == 2
    assert len(result.graph.edges) >= 1
    assert len(result.capsules) >= 1
    assert result.metadata.input_events == 2
    assert result.metadata.output_capsules == len(result.capsules)

    # Verify all required TraceSpan kinds were emitted and persisted.
    kinds = {sp.kind for sp in emitted}
    assert {"SENSING", "PRIVACY", "GRAPH", "COGNITIVE_GAP", "DIFF", "STRATEGY"}.issubset(kinds)

    # Confirm capsule and verify DAILY_KB trace + online update.
    cap_id = result.capsules[0].capsule_id
    confirmed = harness.confirm_capsule(
        cap_id,
        action="edit",
        confirmed_stop_point="确认 DDPM 采样均值系数公式",
        next_step="补充 DDIM 确定性采样单元测试",
        preference_note="推导类胶囊保留公式切片",
    )
    assert confirmed is not None
    assert confirmed.status == "edited"
    assert any(sp.kind == "DAILY_KB" for sp in emitted)

    # Zero-context chat emits CHAT trace and returns grounded reply.
    chat_res = harness.chat("sess_h1", "刚才为什么报错 shape mismatch？")
    assert chat_res["reply"]
    assert cap_id in chat_res["context_capsules"]
    assert any(sp.kind == "CHAT" for sp in emitted)


def test_fastapi_endpoints_dual_clock_and_no_store_headers() -> None:
    clock_now = [1000.0]
    hub = CoDeskHub(db_path=":memory:", offline_capture=True, time_fn=lambda: clock_now[0])
    app = create_app(hub=hub)
    client = TestClient(app)

    # 1. Health & State + Cache-Control: no-store
    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"
    assert "no-store" in r_health.headers.get("cache-control", "").lower()

    r_state = client.get("/api/state")
    assert r_state.status_code == 200
    assert r_state.json()["session_status"] == "idle"
    assert "no-store" in r_state.headers.get("cache-control", "").lower()

    # 2. Set Daily Goal
    r_goal = client.post(
        "/api/goal",
        json={"title": "完成 CoDesk 全链路验证", "target_minutes": 45},
    )
    assert r_goal.status_code == 200
    assert r_goal.json()["daily_goal"] == "完成 CoDesk 全链路验证"

    # 3. Start session -> ingest frames -> pause (excluded from active_sec) -> resume -> end
    r_start = client.post(
        "/api/session/start",
        json={"goal": "完成 CoDesk 全链路验证", "capture_mode": "pixel_only", "strategy": "work_stoppoint"},
    )
    assert r_start.status_code == 200
    sid = r_start.json()["session_id"]
    assert sid

    hub.ingest_frame(
        image_bytes=_png((250, 250, 250)),
        active_sec=0.0,
        app_hint="VSCode",
        window_title="server.py",
        injected_ocr="FastAPI create_app WebSocket /ws/live",
    )
    clock_now[0] += 60.0  # 60s active
    hub.ingest_frame(
        image_bytes=_png((250, 250, 250), (30, 30, 280, 150)),
        active_sec=60.0,
        app_hint="Terminal",
        window_title="pytest",
        injected_ocr="pytest -q all green",
    )

    r_pause = client.post("/api/session/pause")
    assert r_pause.status_code == 200
    assert r_pause.json()["session_status"] == "paused"
    assert r_pause.json()["pet_state"] == "UNKNOWN_REST"

    clock_now[0] += 120.0  # 120s paused -> MUST be excluded from active_sec!

    r_resume = client.post("/api/session/resume")
    assert r_resume.status_code == 200
    assert r_resume.json()["session_status"] == "active"

    clock_now[0] += 30.0  # +30s active -> total active = 90s, wall = 210s, paused = 120s

    # 4. Privacy redact segment (hard-delete receipt)
    r_redact = client.post(
        "/api/privacy/redact",
        json={"session_id": sid, "start_sec": 55.0, "end_sec": 65.0, "reason": "test_privacy"},
    )
    assert r_redact.status_code == 200
    redact_data = r_redact.json()
    assert redact_data["redacted_frames"] == 1
    assert redact_data["deleted_bytes"] > 0
    assert redact_data["receipt"]["session_id"] == sid

    # 5. End session -> verify dual clock and generated capsules
    r_end = client.post("/api/session/end")
    assert r_end.status_code == 200
    end_data = r_end.json()
    assert end_data["active_sec"] == 90.0
    assert end_data["paused_sec"] == 120.0
    assert end_data["wall_sec"] == 210.0
    assert len(end_data["capsules"]) >= 1

    # 6. Confirm capsule
    cap_id = end_data["capsules"][0]["capsule_id"]
    r_conf = client.post(
        f"/api/capsule/{cap_id}/confirm",
        json={
            "action": "confirm",
            "confirmed_stop_point": "FastAPI 端点已验证",
            "next_step": "执行消融实验脚本",
        },
    )
    assert r_conf.status_code == 200
    assert r_conf.json()["status"] == "confirmed"

    # 7. Zero-context chat
    r_chat = client.post("/api/chat", json={"text": "我现在停在哪一步？", "session_id": sid})
    assert r_chat.status_code == 200
    assert r_chat.json()["reply"]

    # 8. Daily report
    r_report = client.get("/api/daily-report")
    assert r_report.status_code == 200
    rep = r_report.json()
    assert rep["capsules_confirmed"] >= 1
    assert rep["markdown"].startswith("# CoDesk 一日陪伴日报")
    assert "no-store" in r_report.headers.get("cache-control", "").lower()

    # 9. WebSocket /ws/live initial state & ping-pong
    with client.websocket_connect("/ws/live") as ws:
        init_msg = ws.receive_json()
        assert init_msg["type"] == "state"
        ws.send_text("ping")
        pong = ws.receive_json()
        assert pong["type"] == "pong"
