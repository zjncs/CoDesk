"""Desktop-to-Backend contract tests covering chat payload, capsule delete, privacy cascade, and resumption."""

from __future__ import annotations

import io
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from codesk.sensing.screen_capture import CapturedFrame
from codesk.server.app import create_app
from codesk.server.hub import CoDeskHub


def _fake_jpg(color: tuple[int, int, int], label: str) -> bytes:
    img = Image.new("RGB", (320, 180), color)
    ImageDraw.Draw(img).text((16, 16), label, fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80)
    return buf.getvalue()


def test_chat_history_exposes_both_text_and_content(tmp_path: Path) -> None:
    hub = CoDeskHub(
        db_path=":memory:",
        offline_capture=True,
        settings_path=tmp_path / "settings.json",
        memory_dir=tmp_path / "memory",
    )
    client = TestClient(create_app(hub))

    r_chat = client.post("/api/chat", json={"text": "我刚才写到哪一步了？"})
    assert r_chat.status_code == 200
    assert r_chat.json()["reply"]

    st = client.get("/api/state").json()
    assert len(st["chat_history"]) == 2
    for msg in st["chat_history"]:
        assert msg["text"] == msg["content"]
        assert len(msg["text"]) > 0


def test_capsule_delete_via_keep_false_actually_deletes_and_cleans_markdown(tmp_path: Path) -> None:
    clock = [1000.0]
    hub = CoDeskHub(
        db_path=":memory:",
        offline_capture=True,
        settings_path=tmp_path / "settings.json",
        memory_dir=tmp_path / "memory",
        time_fn=lambda: clock[0],
    )
    client = TestClient(create_app(hub))
    client.post("/api/session/start", json={"goal": "三应用切换测试", "capture_mode": "pixel_plus_ax"})

    hub.ingest_frame(
        CapturedFrame(timestamp_ms=1000_000, active_sec=5.0, image_bytes=_fake_jpg((20, 40, 80), "Chrome"), width=320, height=180),
        injected_ocr="FastAPI CORS middleware configuration docs",
        app_hint="Google Chrome",
        window_title="FastAPI Docs",
    )
    clock[0] = 1040.0
    hub.ingest_frame(
        CapturedFrame(timestamp_ms=1040_000, active_sec=40.0, image_bytes=_fake_jpg((10, 90, 60), "VSCode"), width=320, height=180),
        injected_ocr="app.py add_middleware CORSMiddleware pytest",
        app_hint="Code",
        window_title="app.py",
    )
    clock[0] = 1080.0
    end_res = client.post("/api/session/end").json()
    caps = end_res["capsules"]
    assert len(caps) >= 1
    cap_id = caps[0]["id"]

    # Sending {"keep": false} (desktop UI payload) MUST delete, NOT confirm!
    r_del = client.post(f"/api/capsule/{cap_id}/confirm", json={"keep": False})
    assert r_del.status_code == 200
    assert r_del.json()["status"] == "deleted"

    # Must no longer appear in active state capsules or Markdown topic files
    st_after = client.get("/api/state").json()
    assert all(c["id"] != cap_id for c in st_after["capsules"])
    for f in client.get("/api/memory/files").json()["files"]:
        assert f"<!-- capsule:{cap_id} -->" not in f["content"]


def test_privacy_redact_cascades_to_capsules_and_markdown_and_resumption(tmp_path: Path) -> None:
    clock = [2000.0]
    hub = CoDeskHub(
        db_path=":memory:",
        offline_capture=True,
        settings_path=tmp_path / "settings.json",
        memory_dir=tmp_path / "memory",
        time_fn=lambda: clock[0],
    )
    client = TestClient(create_app(hub))
    client.post("/api/session/start", json={"goal": "隐私删段联调", "capture_mode": "pixel_plus_ax"})

    hub.ingest_frame(
        CapturedFrame(timestamp_ms=2000_000, active_sec=10.0, image_bytes=_fake_jpg((30, 30, 30), "Secret"), width=320, height=180),
        injected_ocr="Sensitive banking password screen",
        app_hint="Safari",
        window_title="Bank",
    )
    clock[0] = 2050.0
    end_res = client.post("/api/session/end").json()
    sid = end_res["session_id"]
    assert len(end_res["capsules"]) >= 1
    cap_id = end_res["capsules"][0]["id"]

    # Redact [0, 30] -> must purge buffered frames, generated capsule, and Markdown block
    r_red = client.post("/api/privacy/redact", json={"session_id": sid, "start_sec": 0.0, "end_sec": 30.0})
    assert r_red.status_code == 200
    st = client.get("/api/state").json()
    assert all(c["id"] != cap_id for c in st["capsules"])
    for f in client.get("/api/memory/files").json()["files"]:
        assert f"<!-- capsule:{cap_id} -->" not in f["content"]

    # Now create a confirmed capsule and verify /api/resumption surfaces it immediately
    client.post("/api/session/start", json={"goal": "完成工作续接验收", "capture_mode": "pixel_plus_ax"})
    hub.ingest_frame(
        CapturedFrame(timestamp_ms=2100_000, active_sec=15.0, image_bytes=_fake_jpg((40, 60, 120), "Terminal"), width=320, height=180),
        injected_ocr="pytest tests/test_desktop_contracts.py passed",
        app_hint="Terminal",
        window_title="zsh",
    )
    clock[0] = 2130.0
    end2 = client.post("/api/session/end").json()
    c2_id = end2["capsules"][0]["id"]
    client.post(
        f"/api/capsule/{c2_id}/confirm",
        json={"action": "edit", "confirmed_stop_point": "已跑通三应用切换测试", "next_step": "打 macOS dmg 安装包"},
    )
    resump = client.get("/api/resumption").json()
    assert resump["has_resumption"] is True
    assert resump["stop_point"] == "已跑通三应用切换测试"
    assert resump["next_step"] == "打 macOS dmg 安装包"
