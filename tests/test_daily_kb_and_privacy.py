"""Tests for Insight 3 (DailyKnowledgeBase), PrivacyGate hard-delete receipts, and CoDeskStore SQLite round-trip."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from codesk.adapters.store import CoDeskStore
from codesk.core.cognitive_gap import KnowledgeEntry
from codesk.core.daily_kb import DailyKnowledgeBase
from codesk.core.grounding import EpistemicTier, EvidenceSlice, GroundingItem, ThreeTierCapsule
from codesk.core.privacy import PrivacyGate, RedactionRule
from codesk.core.workspace_graph import FrameEvent


def test_daily_kb_goals_preferences_and_report(tmp_path: Path) -> None:
    db_file = tmp_path / "codesk_daily.db"
    store = CoDeskStore(db_file)
    try:
        today = date.today().isoformat()
        kb = DailyKnowledgeBase(store=store)
        goal = kb.set_goal(
            "完成 UIST 2027 架构文档与测试",
            target_minutes=90,
            date_str=today,
        )
        assert goal.status == "active"
        updated = kb.record_progress(45.0, goal_id=goal.goal_id)
        assert updated is not None
        assert updated.completed_minutes == 45.0
        assert updated.status == "active"

        completed = kb.record_progress(50.0, goal_id=goal.goal_id)
        assert completed is not None
        assert completed.status == "completed"

        rule1 = kb.add_preference_rule(
            "数学推导笔记必须保留公式截图切片",
            scope="study_notes",
        )
        # Deduplication check
        rule1_dup = kb.add_preference_rule(
            "数学推导笔记必须保留公式截图切片",
            scope="study_notes",
        )
        assert rule1.rule_id == rule1_dup.rule_id

        rule_global = kb.add_preference_rule("回复保持简洁中文", scope="global")
        study_rules = kb.list_preference_rules(scope="study_notes")
        assert {r.rule_id for r in study_rules} == {rule1.rule_id, rule_global.rule_id}

        cap_conf = ThreeTierCapsule(
            capsule_id="cap_1",
            session_id="s1",
            strategy="study_notes",
            title="Scaled Dot-Product Attention",
            observed_facts=[
                GroundingItem(tier=EpistemicTier.OBS, statement="公式缩放因子 sqrt(d_k)")
            ],
            inferred_draft="草稿",
            confirmed_stop_point="已理解为何除以 sqrt(d_k) 防止 softmax 梯度消失",
            next_step="实现 MultiHeadAttention mask 单元测试",
            status="confirmed",
        )
        store.save_capsule(cap_conf)

        report = kb.generate_daily_report(date_str=today)
        assert report.date_str == today
        assert report.capsules_confirmed == 1
        assert report.total_active_min == 95.0
        assert len(report.key_learnings) == 1
        assert len(report.unfinished_stop_points) == 1
        assert "明日开场建议" in report.next_day_suggestion
        assert f"# CoDesk 一日陪伴日报 ({today})" in report.markdown
    finally:
        store.close()


def test_privacy_gate_pre_ingestion_redaction_and_hard_delete_receipt() -> None:
    gate = PrivacyGate(
        rules=[
            RedactionRule(
                rule_id="blk_wechat",
                kind="app_block",
                pattern="WeChat",
                reason="private_chat",
            ),
            RedactionRule(
                rule_id="mask_proj",
                kind="text_pattern",
                pattern="INTERNAL_CODENAME",
                reason="confidential_term",
            ),
        ]
    )

    events = [
        FrameEvent(
            event_id="e1",
            timestamp_ms=1000,
            active_sec=10.0,
            app_hint="VSCode",
            window_title="config.py",
            ocr_text="api_key=sk-1234567890abcdef123456 and INTERNAL_CODENAME",
            image_b64="AAAA",
        ),
        FrameEvent(
            event_id="e2",
            timestamp_ms=2000,
            active_sec=20.0,
            app_hint="WeChat",
            window_title="Private DM",
            ocr_text="sensitive chat message",
            image_b64="BBBBBBBB",
        ),
        FrameEvent(
            event_id="e3",
            timestamp_ms=3000,
            active_sec=35.0,
            app_hint="Terminal",
            window_title="pytest",
            ocr_text="5 passed",
            image_b64="CCCC",
        ),
    ]

    kept, receipt = gate.filter_events("sess_priv", events)
    assert len(kept) == 2
    assert receipt.session_id == "sess_priv"
    assert receipt.redacted_frames == 1
    assert receipt.deleted_bytes > 0
    assert "blk_wechat" in receipt.rule_ids

    # Dropped event was hard-deleted in place.
    assert events[1].image_b64 == ""
    assert events[1].ocr_text == ""

    # Kept event had secrets and custom text pattern masked.
    assert "sk-1234567890abcdef123456" not in kept[0].ocr_text
    assert "INTERNAL_CODENAME" not in kept[0].ocr_text
    assert "[REDACTED]" in kept[0].ocr_text

    # Time-range hard-delete removes matching frames and emits receipt.
    kept2, range_receipt = gate.redact_range("sess_priv", kept, 30.0, 40.0)
    assert len(kept2) == 1
    assert range_receipt.redacted_frames == 1
    assert range_receipt.deleted_bytes > 0
    assert len(gate.list_receipts("sess_priv")) == 2


def test_codesk_store_sqlite_roundtrip_all_tables(tmp_path: Path) -> None:
    db_path = tmp_path / "roundtrip.db"
    store = CoDeskStore(db_path)
    try:
        store.save_session(
            "s_rt",
            goal_title="测试持久化",
            capture_mode="pixel_only",
            strategy="work_stoppoint",
            status="ended",
            active_sec=120.5,
            metadata={"frames": 12},
        )
        sess = store.get_session("s_rt")
        assert sess is not None
        assert sess["goal_title"] == "测试持久化"
        assert sess["metadata"]["frames"] == 12

        cap = ThreeTierCapsule(
            capsule_id="cap_rt",
            session_id="s_rt",
            strategy="work_stoppoint",
            title="Roundtrip Capsule",
            observed_facts=[GroundingItem(tier=EpistemicTier.OBS, statement="OBS fact")],
            inferred_draft="INF draft",
            confirmed_stop_point="CONF stop",
            next_step="Next action",
            evidence_slices=[
                EvidenceSlice(
                    slice_id="sl_1",
                    timestamp_ms=1234,
                    active_sec=10.0,
                    caption="VSCode",
                    bbox=(0, 0, 100, 100),
                    ocr_excerpt="def foo(): pass",
                    image_b64="Zm9v",
                )
            ],
            concepts=["pytest", "sqlite"],
            status="confirmed",
        )
        store.save_capsule(cap)

        entry = KnowledgeEntry(concept="SQLite", familiarity=0.65, exposure_count=3, user_pinned=True)
        store.save_knowledge_entry(entry)

        store.save_trace(
            span_id="tr_1",
            session_id="s_rt",
            ts=1000.0,
            clock="01:00:00",
            kind="GRAPH",
            title="Graph",
            summary="ok",
            duration_ms=2.5,
            payload={"nodes": 2},
        )
    finally:
        store.close()

    # Reopen from disk to prove durable SQLite persistence.
    store2 = CoDeskStore(db_path)
    try:
        loaded_cap = store2.get_capsule("cap_rt")
        assert loaded_cap is not None
        assert loaded_cap.confirmed_stop_point == "CONF stop"
        assert loaded_cap.evidence_slices[0].bbox == (0, 0, 100, 100)
        assert loaded_cap.concepts == ["pytest", "sqlite"]

        entries = store2.list_knowledge_entries()
        assert len(entries) == 1
        assert entries[0].concept == "SQLite"
        assert entries[0].user_pinned is True

        traces = store2.list_traces(session_id="s_rt")
        assert len(traces) == 1
        assert traces[0]["payload"]["nodes"] == 2
    finally:
        store2.close()
