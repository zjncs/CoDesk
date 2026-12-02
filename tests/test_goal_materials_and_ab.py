"""Tests for the 8-point CoDesk spec: goal materials whitelist, candidates, timeline, personal knowledge, and A/B study conditions."""

from __future__ import annotations

import base64
import io

from fastapi.testclient import TestClient
from PIL import Image

from codesk.server.app import create_app
from codesk.server.hub import CoDeskHub


def _make_jpeg_bytes(color: tuple[int, int, int]) -> bytes:
    img = Image.new("RGB", (160, 120), color=color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80)
    return buf.getvalue()


def _make_hub(tmp_path) -> CoDeskHub:
    return CoDeskHub(
        db_path=str(tmp_path / "codesk.db"),
        settings_path=tmp_path / "settings.json",
        memory_dir=tmp_path / "memory",
        offline_capture=True,
    )


def test_goal_materials_whitelist_and_candidate_discovery(tmp_path) -> None:
    hub = _make_hub(tmp_path)
    app = create_app(hub=hub)
    client = TestClient(app)

    # Set goal and add a whitelisted web bookmark
    r_goal = client.post("/api/goal", json={"title": "上完这节统计课", "target_minutes": 45})
    assert r_goal.status_code == 200

    r_add = client.post(
        "/api/materials",
        json={"kind": "url", "url": "stats.example.edu/ch3", "label": "第3章讲义"},
    )
    assert r_add.status_code == 200
    mat = r_add.json()["material"]
    assert mat["url"] == "https://stats.example.edu/ch3"
    assert mat["status"] == "whitelisted"

    # Start session and ingest a frame from a newly opened app -> surfaces as optional candidate (not blocked)
    client.post("/api/session/start", json={"goal": "上完这节统计课"})
    b64 = base64.b64encode(_make_jpeg_bytes((30, 80, 140))).decode("ascii")
    r_frame = client.post(
        "/api/frame/ingest",
        json={"image_b64": b64, "app_hint": "Safari", "window_title": "t分布临界值表"},
    )
    assert r_frame.status_code == 200
    assert r_frame.json()["new_candidate"]["status"] == "candidate"

    mats = client.get("/api/materials").json()
    assert len(mats["whitelisted"]) == 1
    assert len(mats["candidates"]) == 1
    cand_id = mats["candidates"][0]["material_id"]

    # Accept candidate into whitelist
    r_acc = client.post(f"/api/materials/{cand_id}/decision", json={"action": "accept"})
    assert r_acc.status_code == 200
    assert len(r_acc.json()["materials"]["whitelisted"]) == 2
    assert len(r_acc.json()["materials"]["candidates"]) == 0

    # Delete a material
    r_del = client.post(f"/api/materials/{mat['material_id']}/decision", json={"action": "delete"})
    assert r_del.status_code == 200
    assert len(r_del.json()["materials"]["whitelisted"]) == 1


def test_chronological_timeline_and_original_screenshot_retrieval(tmp_path) -> None:
    hub = _make_hub(tmp_path)
    app = create_app(hub=hub)
    client = TestClient(app)

    client.post("/api/session/start", json={"goal": "统计作业"})
    img1 = base64.b64encode(_make_jpeg_bytes((20, 40, 60))).decode("ascii")
    img2 = base64.b64encode(_make_jpeg_bytes((220, 180, 40))).decode("ascii")

    client.post("/api/frame/ingest", json={"image_b64": img1, "app_hint": "Preview", "window_title": "讲义.pdf"})
    client.post("/api/frame/ingest", json={"image_b64": img2, "app_hint": "VS Code", "window_title": "hw3.py"})

    tl = client.get("/api/timeline").json()["items"]
    assert len(tl) >= 2
    assert tl[0]["app_hint"] == "Preview"
    assert tl[-1]["app_hint"] == "VS Code"
    assert tl[-1]["has_screenshot"] is True

    # Clicking timeline item opens original captured frame
    ev_id = tl[-1]["event_id"]
    shot = client.get(f"/api/timeline/{ev_id}/screenshot")
    assert shot.status_code == 200
    assert len(shot.json()["image_b64"]) > 20


def test_personal_knowledge_crud_and_ab_condition_isolation(tmp_path) -> None:
    hub = _make_hub(tmp_path)
    app = create_app(hub=hub)
    client = TestClient(app)

    client.post("/api/goal", json={"title": "假设检验排错"})
    client.post("/api/materials", json={"kind": "url", "url": "https://docs.scipy.org/ttest", "label": "SciPy ttest 文档"})

    # Create confirmed reusable personal knowledge
    r_kb = client.post(
        "/api/knowledge",
        json={
            "title": "何时用 t 检验而非 z 检验",
            "method_text": "总体方差未知且样本量 n<30 时使用 t 检验。",
            "condition_text": "小样本且总体标准差未知",
            "source_ref": "统计课第3章讲义 p.12",
        },
    )
    assert r_kb.status_code == 200
    kb_id = r_kb.json()["item"]["item_id"]
    assert (tmp_path / "memory" / "knowledge" / f"{kb_id}.md").exists()

    # Update personal knowledge
    r_upd = client.put(
        f"/api/knowledge/{kb_id}",
        json={
            "title": "何时用 t 检验而非 z 检验",
            "method_text": "总体方差未知时优先使用 t 检验，尤其是 n<30。",
            "condition_text": "总体方差未知",
            "source_ref": "统计课第3章讲义 p.12",
        },
    )
    assert r_upd.status_code == 200
    assert "优先使用 t 检验" in r_upd.json()["item"]["method_text"]

    # Condition A: goal_and_materials -> includes whitelisted materials & relevant personal knowledge
    client.post("/api/experiment/condition", json={"condition": "goal_and_materials"})
    r_a = client.post("/api/chat", json={"text": "样本量只有15应该用t检验还是z检验？"})
    assert r_a.status_code == 200
    data_a = r_a.json()
    assert data_a["experiment_condition"] == "goal_and_materials"
    assert len(data_a["used_materials"]) == 1
    assert len(data_a["used_knowledge"]) == 1

    # Condition B: screen_only -> strictly excludes goal, materials, and personal knowledge
    client.post("/api/experiment/condition", json={"condition": "screen_only"})
    r_b = client.post("/api/chat", json={"text": "样本量只有15应该用t检验还是z检验？"})
    assert r_b.status_code == 200
    data_b = r_b.json()
    assert data_b["experiment_condition"] == "screen_only"
    assert data_b["used_materials"] == []
    assert data_b["used_knowledge"] == []

    # R&D debug runs recorded both conditions with prompt_version
    runs = client.get("/api/debug/runs").json()["items"]
    assert len(runs) == 2
    assert {r["experiment_condition"] for r in runs} == {"goal_and_materials", "screen_only"}
    assert all(r["prompt_version"] == "v2.0-whitelist" for r in runs)

    # Clear debug runs & delete knowledge
    assert client.delete("/api/debug/runs").json()["cleared"] == 2
    assert client.get("/api/debug/runs").json()["items"] == []
    assert client.delete(f"/api/knowledge/{kb_id}").status_code == 200
    assert not (tmp_path / "memory" / "knowledge" / f"{kb_id}.md").exists()


def test_branching_trajectory_and_illustrated_markdown_notes(tmp_path) -> None:
    hub = _make_hub(tmp_path)
    app = create_app(hub=hub)
    client = TestClient(app)

    client.post("/api/session/start", json={"goal": "上统计课"})
    frames = [
        ("Keynote", "统计课第3章.key", (20, 40, 80)),
        ("Safari", "例题网页 - 95%置信区间", (200, 160, 40)),
        ("VS Code", "课后练习.py", (40, 180, 90)),
        ("Safari", "例题网页 - t分布表", (180, 60, 120)),
        ("Notion", "课堂笔记", (90, 90, 220)),
    ]
    for app_name, title, rgb in frames:
        b64 = base64.b64encode(_make_jpeg_bytes(rgb)).decode("ascii")
        r = client.post("/api/frame/ingest", json={"image_b64": b64, "app_hint": app_name, "window_title": title})
        assert r.status_code == 200

    # Branching trajectory: 看课件 -> (查例题 / 写练习) -> 整理笔记
    traj = client.get("/api/trajectory").json()
    steps = traj["steps"]
    assert len(steps) == 3
    assert steps[0]["type"] == "step" and steps[0]["stage"] == "看课件"
    assert steps[1]["type"] == "branch"
    assert {b["stage"] for b in steps[1]["branches"]} == {"查例题", "写练习"}
    assert steps[2]["type"] == "step" and steps[2]["stage"] == "整理笔记"

    # Compile portable illustrated Markdown note ("整理本节课")
    r_comp = client.post("/api/notes/compile", json={"goal_title": "上统计课"})
    assert r_comp.status_code == 200
    note = r_comp.json()["note"]
    assert note["filename"] == "上统计课.md"
    assert note["images_count"] >= 1
    assert "assets/上统计课_1.jpg" in note["content"]

    # Asset image is served cleanly
    r_img = client.get("/api/notes/assets/上统计课_1.jpg")
    assert r_img.status_code == 200
    assert r_img.headers["content-type"].startswith("image/jpeg")

    # Edit and delete note
    r_save = client.put("/api/notes/上统计课", json={"content": "# 上统计课\n\n- 手动补充要点\n"})
    assert r_save.status_code == 200
    assert "手动补充要点" in r_save.json()["note"]["content"]

    r_del = client.delete("/api/notes/上统计课")
    assert r_del.status_code == 200
    assert client.get("/api/notes").json()["items"] == []
