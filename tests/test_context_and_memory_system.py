"""Tests for CoDesk system-level ContextManager, SlotMemoryRouter, PromptComposer, and UsageLedger."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from codesk.adapters.model_router import ModelRouter
from codesk.adapters.usage_ledger import UsageLedger
from codesk.config.settings import CoDeskSettings
from codesk.core.context_manager import (
    CompressionBoundary,
    ContextAssembler,
    ContextPrefixState,
    TokenBudget,
    VisualContextReferenceTracker,
)
from codesk.core.daily_kb import PreferenceRule
from codesk.core.prompt_composer import PromptComposer
from codesk.core.slot_memory import SlotMemoryRouter
from codesk.server.app import create_app
from codesk.server.hub import CoDeskHub


def test_context_assembler_budget_prefix_cache_compression_and_visual_dedup() -> None:
    assembler = ContextAssembler(
        budget=TokenBudget(
            total_limit=2048,
            system_prefix=400,
            memory_slots=300,
            screen_context=400,
            chat_history=180,
            reserve_output=300,
        ),
        prefix_state=ContextPrefixState(),
        visual_tracker=VisualContextReferenceTracker(),
        boundary=CompressionBoundary(keep_recent_turns=2),
    )

    static_prefix = PromptComposer().build_static_prefix(
        task_prompt_file="stuck_chat.txt",
        preference_rules=[
            PreferenceRule(rule_id="r1", scope="global", rule_text="不要输出长篇鸡汤"),
        ],
    )
    assert "CoDesk" in static_prefix
    assert "不要输出长篇鸡汤" in static_prefix

    turns = [
        {"role": "user", "text": f"第 {i} 轮讨论关于注意力机制和显存优化的细节问题 " * 4}
        for i in range(10)
    ]
    slices = [
        {"slice_id": "sl_1", "image_b64": "AAA_FRAME_HASH", "ocr_excerpt": "FlashAttention Equation 4"},
        {"slice_id": "sl_2", "image_b64": "BBB_FRAME_HASH", "ocr_excerpt": "train.py ValueError"},
    ]

    sys1, usr1, u1 = assembler.assemble(
        static_prefix=static_prefix,
        memory_context="记住用户正在复现 FlashAttention",
        screen_context="当前处于 VSCode",
        visual_slices=slices,
        chat_turns=turns,
        user_query="这里为什么报 shape mismatch？",
    )
    assert u1.prefix_cache_reused is False
    assert u1.compressed_turns > 0
    assert u1.deduped_visual_refs == 0
    assert "【早期对话压缩摘要】" in usr1

    # Second call with identical static prefix & repeated visual slices should hit prefix cache + dedup visuals!
    _sys2, usr2, u2 = assembler.assemble(
        static_prefix=static_prefix,
        memory_context="记住用户正在复现 FlashAttention",
        screen_context="当前处于 VSCode",
        visual_slices=slices,
        chat_turns=turns[-2:],
        user_query="那下一步改哪行？",
    )
    assert u2.prefix_cache_reused is True
    assert u2.prefix_hash == u1.prefix_hash
    assert u2.deduped_visual_refs == 2
    assert "复用已编码切片引用" in usr2


def test_slot_memory_router_lifecycle_and_retrieval(tmp_path: Path) -> None:
    router = SlotMemoryRouter(tmp_path / "memory")
    t0 = 1_700_000_000.0

    s1, m1 = router.route_and_write(
        domain="topics",
        title="FlashAttention 推导",
        content="理解了 Online Softmax 缩放因子 exp(m_old - m_new)",
        summary="Online Softmax 与 SRAM Tiling",
        now_ts=t0,
    )
    assert m1 == "created"

    s1_b, m2 = router.route_and_write(
        domain="topics",
        title="FlashAttention 推导",
        content="修复了 PyTorch 核函数广播维度错误",
        now_ts=t0 + 600,
    )
    assert m2 == "appended"
    assert s1_b.slot_id == s1.slot_id
    assert s1_b.entry_count == 2

    # Pinned slot should never auto-downgrade
    s_pin, _ = router.route_and_write(
        domain="projects",
        title="UIST 2027 CoDesk",
        content="核心目标：桌面陪伴系统",
        pinned=True,
        now_ts=t0,
    )

    # 35 days later -> unpinned active slot transitions to paused
    tr35 = router.audit_lifecycle(now_ts=t0 + 35 * 86400)
    assert tr35["paused"] == 1
    assert tr35["archived"] == 0

    # 95 days later -> unpinned paused slot transitions to archived; pinned stays active
    tr95 = router.audit_lifecycle(now_ts=t0 + 95 * 86400)
    assert tr95["archived"] == 1

    retrieved = router.retrieve_for_context("CoDesk UIST", max_tokens=500)
    assert "UIST 2027 CoDesk" in retrieved
    assert "FlashAttention 推导" not in retrieved  # archived excluded!


def test_usage_ledger_and_system_endpoints(tmp_path: Path) -> None:
    ledger = UsageLedger(tmp_path / "usage.jsonl")
    router = ModelRouter(CoDeskSettings(), ledger=ledger)
    out = router.complete_chat(
        system_prompt="sys",
        user_prompt="hello",
        fallback_text="offline-reply",
        prefix_hash="abc123",
    )
    assert out == "offline-reply"
    summary = ledger.daily_summary()
    assert summary["calls"] == 1
    assert summary["prompt_tokens"] > 0

    hub = CoDeskHub(
        db_path=":memory:",
        offline_capture=True,
        settings_path=tmp_path / "settings.json",
        memory_dir=tmp_path / "memory",
    )
    client = TestClient(create_app(hub))
    assert client.get("/api/usage").status_code == 200
    assert client.get("/api/memory/slots").status_code == 200
    assert client.post("/api/memory/audit").status_code == 200
