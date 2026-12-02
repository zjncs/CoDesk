from __future__ import annotations

import base64
import io
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from codesk.core.task_tracking import TaskTracker
from codesk.core.workspace_graph import FrameEvent
from codesk.server.app import create_app
from codesk.server.hub import CoDeskHub


def event(sec: int, app: str, title: str, text: str, *, static: bool = False) -> FrameEvent:
    return FrameEvent(
        event_id=f"e{sec}", timestamp_ms=sec * 1000, active_sec=sec,
        app_hint=app, window_title=title, ocr_text=text, is_static=static,
    )


def test_observable_drift_is_sustained_and_active() -> None:
    tracker = TaskTracker(drift_after=20, cooldown=60)
    goal = "修复登录页"
    assert tracker.observe(event(0, "Code", "登录页", "修复登录页"), goal, 30) == ""
    assert tracker.observe(event(2, "Chrome", "Bilibili", ""), goal, 30) == ""
    assert tracker.observe(event(25, "Chrome", "Bilibili", ""), goal, 30, idle_seconds=70) == ""
    assert tracker.state["status"] == "uncertain"
    assert tracker.observe(event(30, "Chrome", "Bilibili", ""), goal, 30) == ""
    assert "刚才的目标" in tracker.observe(event(52, "Chrome", "Bilibili", ""), goal, 30)
    assert tracker.observe(event(53, "Chrome", "Bilibili", ""), goal, 30) == ""
    assert tracker.observe(event(54, "Code", "登录页", "修复登录页"), goal, 30) == ""
    assert tracker.state["returned_to_task"] is True
    assert "设定的时间" in tracker.observe(event(1800, "Code", "登录页", "修复登录页"), goal, 30)


def test_related_terminal_check_requires_evidence() -> None:
    tracker = TaskTracker()
    frames = (
        event(2, "Terminal", "pytest test_login.py", "AssertionError test_login"),
        event(8, "Chrome", "test_login AssertionError docs", "AssertionError test_login"),
        event(20, "Code", "test_login.py", "edit test_login"),
        event(28, "Terminal", "pytest unrelated", "7 passed"),
    )
    for frame in frames:
        assert tracker.observe(frame, "debug login", 30) == ""
    assert tracker.trajectory is not None
    assert tracker.trajectory["reason"]
    assert tracker.trajectory["outcome"] == "unverified"
    tracker.observe(event(31, "Terminal", "pytest test_login.py", "test_login 8 passed"), "debug login", 30)
    assert tracker.trajectory["outcome"] == "check_passed"
    assert [step["kind"] for step in tracker.trajectory["steps"]] == ["error", "reference", "edit", "success"]


def test_desktop_api_guards_capture_and_reads_latest_frame(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CODESK_APP_TOKEN", "local-token")
    hub = CoDeskHub(db_path=str(tmp_path / "data.db"), settings_path=tmp_path / "settings.json", memory_dir=tmp_path / "memory")
    client = TestClient(create_app(hub))
    assert client.get("/api/health").status_code == 401
    client.headers.update({"X-CoDesk-Token": "local-token"})
    assert client.get("/api/health", headers={"Origin": "https://untrusted.example"}).status_code == 403
    assert client.get("/debug").status_code == 404
    start = client.post("/api/session/start", json={"goal": "修复登录页", "target_minutes": 23}).json()
    assert start["target_minutes"] == 23
    assert client.get("/api/health").json()["session_id"] == start["session_id"]
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (20, 40, 60)).save(buf, format="JPEG")
    payload = {"image_b64": base64.b64encode(buf.getvalue()).decode(), "app_hint": "Code", "window_title": "登录页"}
    assert client.post("/api/frame/ingest", json=payload | {"session_id": "stale"}).json()["skipped"]
    assert client.post("/api/frame/ingest", json=payload | {"session_id": start["session_id"]}).is_success
    reply = client.post("/api/chat", json={"text": "看到了什么？"}).json()["reply"]
    assert "登录页" in reply
    assert client.get("/api/state?desktop=true").json()["traces"] == []
    assert client.get("/api/memory/library").json() == {"skills": []}
    assert client.post("/api/task/dismiss", json={}).is_success
    assert client.post("/api/session/pause").is_success
    assert client.post("/api/frame/ingest", json=payload).status_code == 409
    hub.store.close()


def test_quiet_frame_keeps_recent_text_for_same_window(tmp_path: Path) -> None:
    hub = CoDeskHub(
        settings_path=tmp_path / "settings.json",
        memory_dir=tmp_path / "memory",
    )
    client = TestClient(create_app(hub))
    client.post("/api/session/start", json={"goal": "Login test"}).raise_for_status()
    hub.ingest_frame(active_sec=1, app_hint="Code", window_title="Login.js", injected_ocr="Session marker ACME")
    hub.ingest_frame(active_sec=3, app_hint="Code", window_title="Login.js", injected_ocr="")
    assert "ACME" in client.post("/api/chat", json={"text": "What is on screen?"}).json()["reply"]
    hub.ingest_frame(active_sec=4, app_hint="Code", window_title="Settings.js", injected_ocr="")
    assert "ACME" not in client.post("/api/chat", json={"text": "What is on screen?"}).json()["reply"]
    hub.store.close()


def test_confirmed_terminal_workflow_becomes_removable_skill(tmp_path: Path) -> None:
    hub = CoDeskHub(
        db_path=tmp_path / "data.db",
        settings_path=tmp_path / "settings.json",
        memory_dir=tmp_path / "memory",
    )
    client = TestClient(create_app(hub))
    run = client.post("/api/session/start", json={"goal": "Repair test_login"}).json()
    scenes = (
        (2, "Terminal", "pytest test_login.py", "AssertionError session_fixture test_login"),
        (6, "Chrome", "test_login session_fixture reference", "session_fixture test_login guide"),
        (10, "Code", "test_login.py", "rewrite session_fixture for test_login"),
        (15, "Terminal", "pytest test_login.py", "test_login session_fixture 8 passed"),
    )
    for active, app_name, title, text in scenes:
        hub.ingest_frame(active_sec=active, injected_ocr=text, app_hint=app_name, window_title=title)
    assert client.get("/api/state?desktop=true").json()["task"]["trajectory"]["outcome"] == "check_passed"
    output = client.post("/api/session/end").raise_for_status().json()
    assert not client.get("/api/memory/library").json()["skills"]
    cap = output["capsules"][0]
    client.post(
        f"/api/capsule/{cap['id']}/confirm",
        json={"action": "edit", "confirmed_stop_point": "Repaired login fixture", "preference_note": "Start with the test command"},
    ).raise_for_status()
    assert client.get("/api/memory/library").json()["skills"] == ["Repaired login fixture"]
    skill_file = tmp_path / "memory" / "skills" / cap["id"] / "SKILL.md"
    assert "重新运行检查" in skill_file.read_text()
    assert "Start with the test command" in (tmp_path / "memory" / "rules.md").read_text()
    client.post("/api/privacy/redact", json={"session_id": run["session_id"], "start_sec": 0, "end_sec": 20}).raise_for_status()
    assert not skill_file.exists()
    assert "Start with the test command" not in (tmp_path / "memory" / "rules.md").read_text()
    hub.store.close()
