"""Tests for Insight 1 (WorkspaceGraphCompiler), Insight 2a (CognitiveGapFilter), and Insight 2b (SemanticDiffBuilder)."""

from __future__ import annotations

import math
import time

from codesk.core.cognitive_gap import CognitiveGapFilter, KnowledgeEntry
from codesk.core.grounding import (
    EpistemicTier,
    ThreeTierCapsule,
    sanitize_no_focus_inference,
)
from codesk.core.semantic_diff import SemanticDiffBuilder
from codesk.core.workspace_graph import FrameEvent, WorkspaceGraphCompiler


def _sample_cross_app_events() -> list[FrameEvent]:
    return [
        FrameEvent(
            event_id="e1",
            timestamp_ms=1000,
            active_sec=0.0,
            app_hint="Preview",
            window_title="Attention Is All You Need.pdf",
            ocr_text="Scaled Dot-Product Attention softmax(QK^T / sqrt(d_k))V",
            diff_score=0.45,
            is_keyframe=True,
        ),
        FrameEvent(
            event_id="e2",
            timestamp_ms=26000,
            active_sec=25.0,
            app_hint="Chrome",
            window_title="PyTorch Scaled Dot Product Docs",
            ocr_text="torch.nn.functional.scaled_dot_product_attention dropout_p is_causal",
            diff_score=0.55,
            is_keyframe=True,
        ),
        FrameEvent(
            event_id="e3",
            timestamp_ms=51000,
            active_sec=50.0,
            app_hint="VSCode",
            window_title="attention_layer.py",
            ocr_text="RuntimeError: mat1 and mat2 shapes cannot be multiplied in attention_layer.py",
            diff_score=0.70,
            is_keyframe=True,
        ),
        # Revisit Preview PDF to double-check formula
        FrameEvent(
            event_id="e4",
            timestamp_ms=86000,
            active_sec=85.0,
            app_hint="Preview",
            window_title="Attention Is All You Need.pdf",
            ocr_text="MultiHead(Q, K, V) = Concat(head_1, ..., head_h) W^O",
            diff_score=0.35,
            is_keyframe=True,
        ),
        # Brief glance at Finder (low dwell, no revisit)
        FrameEvent(
            event_id="e5",
            timestamp_ms=116000,
            active_sec=115.0,
            app_hint="Finder",
            window_title="Downloads",
            ocr_text="Downloads folder",
            diff_score=0.05,
            is_keyframe=True,
        ),
        # Static screen span -> UNKNOWN
        FrameEvent(
            event_id="e6",
            timestamp_ms=121000,
            active_sec=120.0,
            app_hint="Finder",
            window_title="Downloads",
            ocr_text="",
            diff_score=0.0,
            is_keyframe=False,
            is_static=True,
        ),
        FrameEvent(
            event_id="e7",
            timestamp_ms=261000,
            active_sec=260.0,
            app_hint="Finder",
            window_title="Downloads",
            ocr_text="",
            diff_score=0.0,
            is_keyframe=False,
            is_static=True,
        ),
    ]


def test_workspace_graph_salience_formula_and_cross_app_edges() -> None:
    compiler = WorkspaceGraphCompiler(temporal_window_sec=90.0, default_frame_step_sec=5.0)
    graph = compiler.compile("sess_01", _sample_cross_app_events())

    assert len(graph.nodes) == 4  # Preview, Chrome, VSCode, Finder
    assert len(graph.edges) >= 3
    assert len(graph.static_spans) == 1
    assert graph.static_spans[0]["tier"] == "UNKNOWN"
    assert graph.static_spans[0]["reason"] == "STATIC_SCREEN"

    # Verify exact salience formula on every node.
    for node in graph.nodes:
        expected = (
            node.dwell_sec
            * (1.0 + node.change_density)
            * (1.0 + math.log1p(node.revisit_count))
        )
        assert math.isclose(node.salience_score, expected, rel_tol=1e-6)

    # Preview PDF was revisited and dwelled on -> must outrank brief Finder glance.
    by_app = {n.app_hint: n for n in graph.nodes}
    assert by_app["Preview"].revisit_count == 1
    assert by_app["Preview"].salience_score > by_app["Finder"].salience_score

    # Cross-app causal edges exist, including revisit relation.
    relations = {e.relation for e in graph.edges}
    assert "cross_app_transfer" in relations
    assert "cross_app_revisit" in relations

    path = graph.causal_path_for(by_app["VSCode"].node_id)
    assert len(path) >= 2
    assert any("VSCode" in step for step in path)


def test_cognitive_gap_mastery_decay_and_online_feedback() -> None:
    now = time.time()
    compiler = WorkspaceGraphCompiler()
    graph = compiler.compile("sess_02", _sample_cross_app_events())

    # Mark Chrome/PyTorch concepts as already mastered (familiarity=0.96).
    mastered = KnowledgeEntry(
        concept="Downloads",
        familiarity=0.96,
        exposure_count=10,
        last_seen_ts=now,
        user_pinned=False,
    )
    mastered_folder = KnowledgeEntry(
        concept="folder",
        familiarity=0.96,
        exposure_count=10,
        last_seen_ts=now,
        user_pinned=False,
    )
    gap_filter = CognitiveGapFilter(initial_entries=[mastered, mastered_folder])

    by_app = {n.app_hint: n for n in graph.nodes}
    finder_gap = gap_filter.score_node(by_app["Finder"], now_ts=now)
    vscode_gap = gap_filter.score_node(by_app["VSCode"], now_ts=now)

    assert finder_gap.novelty_score < vscode_gap.novelty_score
    assert "Downloads" in finder_gap.suppressed_concepts
    assert vscode_gap.struggle_score > finder_gap.struggle_score  # RuntimeError + dwell

    # Online feedback: edit pins concept and keeps novelty high; delete suppresses it.
    edited = gap_filter.record_feedback(["attention_layer"], action="edit", now_ts=now)
    assert edited[0].user_pinned is True
    assert edited[0].familiarity <= 0.15

    dismissed = gap_filter.record_feedback(["boilerplate"], action="delete", now_ts=now)
    assert dismissed[0].user_pinned is False
    assert dismissed[0].familiarity >= 0.88


def test_semantic_diff_three_tier_capsule_and_zero_focus_invariant() -> None:
    compiler = WorkspaceGraphCompiler()
    graph = compiler.compile("sess_03", _sample_cross_app_events())
    gap_filter = CognitiveGapFilter()
    ranked = gap_filter.filter_graph(graph)

    builder = SemanticDiffBuilder(max_capsules=3)
    capsules = builder.build_capsules(
        session_id="sess_03",
        graph=graph,
        ranked_nodes=ranked,
        strategy="study_notes",
        goal_title="理解 Attention 推导并跑通代码",
    )

    assert 1 <= len(capsules) <= 3
    primary = capsules[0]
    assert primary.observed_facts
    assert all(f.tier == EpistemicTier.OBS for f in primary.observed_facts)
    assert primary.inferred_draft  # INF tier
    assert primary.confirmed_stop_point == ""  # CONF only populated after user confirmation
    assert primary.unknown_spans  # UNKNOWN static span attached

    items = primary.grounding_items()
    tiers = {i.tier for i in items}
    assert EpistemicTier.OBS in tiers
    assert EpistemicTier.INF in tiers
    assert EpistemicTier.UNKNOWN in tiers

    # Zero focus-inference invariant across sanitizer and capsule fields.
    dirty = "用户非常专注，没有走神，also clearly focused and not distracted or slacking."
    cleaned = sanitize_no_focus_inference(dirty)
    for forbidden in ("专注", "走神", "focused", "distracted", "slacking"):
        assert forbidden not in cleaned.lower()

    cap_check = ThreeTierCapsule(
        capsule_id="cap_test",
        session_id="sess_03",
        strategy="work_stoppoint",
        title="用户分心检测",
        inferred_draft="User appears distracted and off-task.",
        confirmed_stop_point="高专注度完成",
        next_step="避免摸鱼继续开发",
    )
    for field_val in (
        cap_check.title,
        cap_check.inferred_draft,
        cap_check.confirmed_stop_point,
        cap_check.next_step,
    ):
        assert "[状态未知/UNKNOWN]" in field_val
        for forbidden in ("分心", "distracted", "off-task", "专注度", "摸鱼"):
            assert forbidden not in field_val.lower()
