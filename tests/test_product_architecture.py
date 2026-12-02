"""Tests for CoDesk product-grade 3-tier model router, Markdown memory vault, Curator, and settings APIs."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from codesk.adapters.model_router import ModelRouter
from codesk.config.settings import SettingsManager
from codesk.core.curator import MemoryCurator
from codesk.core.daily_kb import DailyKnowledgeBase
from codesk.core.grounding import EpistemicTier, GroundingItem, ThreeTierCapsule
from codesk.core.markdown_memory import MarkdownMemoryVault
from codesk.server.app import create_app
from codesk.server.hub import CoDeskHub


def test_settings_and_three_tier_model_router(tmp_path: Path) -> None:
    mgr = SettingsManager(path=tmp_path / "settings.json")
    updated = mgr.update(
        {
            "capture_mode": "pixel_plus_ax",
            "capture_interval_sec": 3.0,
            "vision": {"model": "qwen-vl-max"},
            "chat": {"model": "qwen-turbo"},
            "memory": {"model": "qwen-max"},
        }
    )
    assert updated.capture_mode == "pixel_plus_ax"
    assert updated.vision.model == "qwen-vl-max"
    assert updated.chat.model == "qwen-turbo"
    assert updated.memory.model == "qwen-max"

    reloaded = SettingsManager(path=tmp_path / "settings.json").settings
    assert reloaded.vision.model == "qwen-vl-max"

    router = ModelRouter(reloaded)
    out = router.complete_chat(system_prompt="sys", user_prompt="hi", fallback_text="offline-ok")
    assert isinstance(out, str) and len(out) > 0


def test_markdown_memory_vault_and_curator(tmp_path: Path) -> None:
    vault = MarkdownMemoryVault(tmp_path / "memory")
    kb = DailyKnowledgeBase()
    kb.set_goal("学习 Transformer 位置编码", target_minutes=45)
    kb.add_preference_rule(scope="study_notes", rule_text="保留数学公式切片")

    cap = ThreeTierCapsule(
        capsule_id="cap_md_1",
        session_id="sess_1",
        strategy="study_notes",
        title="RoPE 旋转位置编码推导",
        observed_facts=[GroundingItem(tier=EpistemicTier.OBS, statement="PDF 展示 RoPE 旋转矩阵")],
        inferred_draft="对比了绝对位置编码与旋转位置编码的外推性质",
        confirmed_stop_point="完成公式推导，待写 PyTorch 验证",
        next_step="运行 test_rope.py",
        concepts=["RoPE"],
        salience_score=0.9,
        status="confirmed",
    )

    curator = MemoryCurator(vault, kb)
    summary = curator.curate(capsules=[cap], goal_title="学习 Transformer 位置编码")
    assert summary.capsules_consolidated == 1
    assert Path(summary.daily_file).is_file()
    assert Path(summary.rules_file).is_file()
    assert len(summary.topic_files) == 1
    files = vault.list_files()
    assert any("RoPE" in f["content"] for f in files)


def test_settings_permissions_and_memory_endpoints(tmp_path: Path) -> None:
    hub = CoDeskHub(
        db_path=":memory:",
        offline_capture=True,
        settings_path=tmp_path / "settings.json",
        memory_dir=tmp_path / "memory",
    )
    app = create_app(hub=hub)
    client = TestClient(app)

    assert client.get("/api/settings").status_code == 200
    r_upd = client.post("/api/settings", json={"chat": {"model": "qwen-max"}})
    assert r_upd.status_code == 200
    assert r_upd.json()["chat"]["model"] == "qwen-max"

    r_perm = client.get("/api/permissions")
    assert r_perm.status_code == 200
    assert "screen_recording_ok" in r_perm.json()

    r_cur = client.post("/api/curate")
    assert r_cur.status_code == 200
    r_files = client.get("/api/memory/files")
    assert r_files.status_code == 200
    assert len(r_files.json()["files"]) >= 2
