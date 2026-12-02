"""Desktop-to-Backend contract tests covering chat payload, capsule delete, privacy cascade, and resumption."""

from __future__ import annotations

import io
from pathlib import Path
import sqlite3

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


def test_resumption_does_not_leak_across_projects_or_restart(tmp_path: Path) -> None:
    """Confirming Project A then creating Project B must never pair B's goal with A's stop-point."""
    db_path = tmp_path / "codesk.db"
    mem_dir = tmp_path / "memory"
    settings_path = tmp_path / "settings.json"
    clock = [3000.0]

    hub1 = CoDeskHub(
        db_path=db_path,
        offline_capture=True,
        settings_path=settings_path,
        memory_dir=mem_dir,
        time_fn=lambda: clock[0],
    )
    client1 = TestClient(create_app(hub1))

    # Project A: ingest, end, and confirm stop-point
    client1.post("/api/session/start", json={"goal": "Project A", "capture_mode": "pixel_plus_ax"})
    hub1.ingest_frame(
        CapturedFrame(timestamp_ms=3000_000, active_sec=8.0, image_bytes=_fake_jpg((20, 60, 100), "ProjA"), width=320, height=180),
        injected_ocr="Project A API router refactoring",
        app_hint="Code",
        window_title="router.py",
    )
    clock[0] = 3040.0
    end_a = client1.post("/api/session/end").json()
    cap_a_id = end_a["capsules"][0]["id"]
    client1.post(
        f"/api/capsule/{cap_a_id}/confirm",
        json={"action": "edit", "confirmed_stop_point": "Project A 路由重构停点", "next_step": "补齐 Project A 单测"},
    )
    r_a = client1.get("/api/resumption").json()
    assert r_a["goal"] == "Project A"
    assert r_a["stop_point"] == "Project A 路由重构停点"
    assert r_a["capsule_id"] == cap_a_id

    # Project B: brand new project with no capsules yet -> must NOT inherit Project A's stop-point!
    clock[0] = 3100.0
    client1.post("/api/session/start", json={"goal": "Project B", "capture_mode": "pixel_plus_ax"})
    r_b = client1.get("/api/resumption").json()
    assert r_b["goal"] == "Project B"
    assert r_b["stop_point"] == ""
    assert r_b["next_step"] == ""
    assert r_b["capsule_id"] is None
    hub1.store.close()

    # Restart backend on same SQLite DB -> Project B still must not leak Project A
    hub2 = CoDeskHub(
        db_path=db_path,
        offline_capture=True,
        settings_path=settings_path,
        memory_dir=mem_dir,
        time_fn=lambda: clock[0],
    )
    client2 = TestClient(create_app(hub2))
    r_b_restarted = client2.get("/api/resumption").json()
    assert r_b_restarted["goal"] == "Project B"
    assert r_b_restarted["stop_point"] == ""
    assert r_b_restarted["capsule_id"] is None

    # Switching back to Project A restores Project A's exact stop-point
    client2.post("/api/session/start", json={"goal": "Project A", "capture_mode": "pixel_plus_ax"})
    r_a_back = client2.get("/api/resumption").json()
    assert r_a_back["goal"] == "Project A"
    assert r_a_back["stop_point"] == "Project A 路由重构停点"
    assert r_a_back["capsule_id"] == cap_a_id
    hub2.store.close()


def test_privacy_purge_removes_sqlite_daily_and_slot_memory(tmp_path: Path) -> None:
    """Deleting/redacting a confirmed capsule must purge SQLite body/evidence, daily report, topics, and slot memory."""
    db_path = tmp_path / "codesk.db"
    mem_dir = tmp_path / "memory"
    settings_path = tmp_path / "settings.json"
    clock = [4000.0]

    hub = CoDeskHub(
        db_path=db_path,
        offline_capture=True,
        settings_path=settings_path,
        memory_dir=mem_dir,
        time_fn=lambda: clock[0],
    )
    client = TestClient(create_app(hub))

    secret_body = "SECRET_SYNTHETIC_BODY_9918"
    secret_next = "SECRET_SYNTHETIC_NEXT_9918"

    client.post("/api/session/start", json={"goal": "隐私彻底清除验证", "capture_mode": "pixel_plus_ax", "strategy": "work_stoppoint"})
    hub.ingest_frame(
        CapturedFrame(timestamp_ms=4000_000, active_sec=12.0, image_bytes=_fake_jpg((90, 20, 20), "SecretFrame"), width=320, height=180),
        injected_ocr=f"Private doc containing {secret_body}",
        app_hint="Google Chrome",
        window_title="Private Portal",
    )
    clock[0] = 4060.0
    end_res = client.post("/api/session/end").json()
    sid = end_res["session_id"]
    cap_id = end_res["capsules"][0]["id"]

    # Confirm the capsule so it gets persisted into SQLite, daily/*.md, topics/*.md, and stop_points/*/main.md + _slots/*.json
    r_conf = client.post(
        f"/api/capsule/{cap_id}/confirm",
        json={"action": "edit", "confirmed_stop_point": secret_body, "next_step": secret_next, "preference_note": secret_body},
    )
    assert r_conf.status_code == 200

    # Sanity check: secret_body exists in memory files before redaction
    pre_texts = [p.read_text(encoding="utf-8") for p in mem_dir.rglob("*") if p.is_file()]
    assert any(secret_body in txt for txt in pre_texts)

    # Now redact [0, 30] -> must hard-delete capsule from SQLite + purge daily, topics, and stop_points slot files
    r_red = client.post("/api/privacy/redact", json={"session_id": sid, "start_sec": 0.0, "end_sec": 30.0})
    assert r_red.status_code == 200

    assert client.post("/api/curate").is_success

    # 1. Verify SQLite has ZERO rows for cap_id and zero mentions of secret_body in capsules/traces
    conn = sqlite3.connect(str(db_path))
    cap_rows = conn.execute("SELECT payload_json FROM capsules WHERE capsule_id = ?", (cap_id,)).fetchall()
    assert cap_rows == []
    all_cap_payloads = [r[0] for r in conn.execute("SELECT payload_json FROM capsules").fetchall()]
    assert all(secret_body not in p and secret_next not in p for p in all_cap_payloads)
    trace_rows = conn.execute("SELECT kind, payload_json FROM traces").fetchall()
    assert all(secret_body not in p and secret_next not in p for _, p in trace_rows)
    assert all(cap_id not in p for k, p in trace_rows if k != "PRIVACY")
    conn.close()

    # 2. Verify NO Markdown or JSON file under memory_dir still contains secret_body or secret_next
    for p in mem_dir.rglob("*"):
        if p.is_file():
            content = p.read_text(encoding="utf-8")
            assert secret_body not in content, f"Leaked secret_body in {p}"
            assert secret_next not in content, f"Leaked secret_next in {p}"
            assert f"<!-- capsule:{cap_id} -->" not in content, f"Leaked capsule marker in {p}"

    for path in tmp_path.rglob("*"):
        if path.is_file():
            raw = path.read_bytes().lower()
            assert secret_body.lower().encode() not in raw, path
            assert secret_next.lower().encode() not in raw, path

    hub.store.close()


def test_live_pipeline_reruns_deduplicate_draft_capsules_and_health_revision(tmp_path: Path) -> None:
    """Repeated live pipeline runs in one session must update draft capsules in-place without duplicates."""
    clock = [5000.0]
    hub = CoDeskHub(
        db_path=tmp_path / "codesk.db",
        offline_capture=True,
        settings_path=tmp_path / "settings.json",
        memory_dir=tmp_path / "memory",
        time_fn=lambda: clock[0],
    )
    client = TestClient(create_app(hub))

    health = client.get("/api/health").json()
    assert health["status"] == "ok"
    assert health["api_revision"] >= 2

    st = client.post("/api/session/start", json={"goal": "去重测试", "capture_mode": "pixel_plus_ax"}).json()
    sid = st["session_id"]
    hub.ingest_frame(
        CapturedFrame(timestamp_ms=5000_000, active_sec=5.0, image_bytes=_fake_jpg((25, 50, 95), "Editor"), width=320, height=180),
        injected_ocr="def deduplicate_drafts(): pass",
        app_hint="Code",
        window_title="harness.py",
    )

    res1 = hub.harness.run_pipeline(sid, strategy="work_stoppoint", goal_title="去重测试", capture_mode="pixel_plus_ax")
    ids1 = [c.capsule_id for c in res1.capsules]
    assert len(ids1) >= 1

    # Simulate 3 subsequent 20s live-capture ticks running the pipeline again
    for _ in range(3):
        hub.harness.run_pipeline(sid, strategy="work_stoppoint", goal_title="去重测试", capture_mode="pixel_plus_ax")

    stored = hub.store.list_capsules(session_id=sid)
    assert len(stored) == len(ids1)
    assert sorted(c.capsule_id for c in stored) == sorted(ids1)
    hub.store.close()
