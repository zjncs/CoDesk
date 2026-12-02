"""Tests for strict causal (<= t) replay enforcement and S1/S2/Direct/C1 priority ablation."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from codesk.core.workspace_graph import FrameEvent
from eval.ablation_frames import build_synthetic_benchmark, run_ablation
from eval.causal_replay import (
    CausalLeakageError,
    CausalReplayHarness,
    assert_no_future_leakage,
    slice_causal_events,
)


def _sample_timeline() -> list[FrameEvent]:
    return [
        FrameEvent(
            event_id="c1",
            timestamp_ms=1000,
            active_sec=10.0,
            app_hint="Preview",
            window_title="Paper.pdf",
            ocr_text="OnlineSoftmax Tiling",
            diff_score=0.5,
            is_keyframe=True,
        ),
        FrameEvent(
            event_id="c2",
            timestamp_ms=45000,
            active_sec=45.0,
            app_hint="VSCode",
            window_title="kernel.py",
            ocr_text="def online_softmax(): ValueError",
            diff_score=0.6,
            is_keyframe=True,
        ),
        FrameEvent(
            event_id="c3",
            timestamp_ms=95000,
            active_sec=95.0,
            app_hint="VSCode",
            window_title="kernel.py",
            ocr_text="Fixed rescaling factor passed",
            diff_score=0.4,
            is_keyframe=True,
        ),
    ]


def test_causal_replay_enforces_strict_le_t_and_blocks_future_leakage() -> None:
    events = _sample_timeline()

    # Direct leakage assertion MUST raise CausalLeakageError when any event > cutoff_sec.
    with pytest.raises(CausalLeakageError):
        assert_no_future_leakage(events, cutoff_sec=50.0)

    # CausalReplayHarness with allow_slice=False MUST reject future events.
    harness = CausalReplayHarness()
    with pytest.raises(CausalLeakageError):
        harness.run_step("s_leak", events, cutoff_sec=50.0, allow_slice=False)

    # Slicing strictly keeps only active_sec <= cutoff_sec.
    sliced = slice_causal_events(events, cutoff_sec=50.0)
    assert [e.event_id for e in sliced] == ["c1", "c2"]
    assert all(e.active_sec <= 50.0 for e in sliced)

    # Multi-checkpoint replay verifies every step strictly <= t.
    report = harness.run_replay("s_causal", events, checkpoints=[20.0, 50.0, 100.0])
    assert report.all_steps_verified is True
    assert len(report.steps) == 3
    assert report.steps[0].observed_event_count == 1
    assert report.steps[0].max_observed_sec <= 20.0
    assert report.steps[1].observed_event_count == 2
    assert report.steps[1].max_observed_sec <= 50.0
    assert report.steps[2].observed_event_count == 3
    assert report.steps[2].max_observed_sec <= 100.0
    assert "| Cutoff (s) |" in report.to_markdown()


def test_ablation_frames_produces_valid_s1_s2_direct_c1_comparison() -> None:
    events, meta = build_synthetic_benchmark()
    report = run_ablation(
        events,
        goal_title=meta["goal_title"],
        target_terms=meta["target_terms"],
        noise_terms=meta["noise_terms"],
        familiar_terms=meta["familiar_terms"],
        strategy=meta["strategy"],
    )

    by_cond = {c.condition: c for c in report.conditions}
    assert {
        "S1_SingleEndFrame",
        "S2_StartEndFrames",
        "DirectPromptBaseline",
        "C1_FullCoDesk",
    } == set(by_cond.keys())

    s1 = by_cond["S1_SingleEndFrame"]
    s2 = by_cond["S2_StartEndFrames"]
    direct = by_cond["DirectPromptBaseline"]
    c1 = by_cond["C1_FullCoDesk"]

    # Full CoDesk (C1) must outperform S1/S2 on target recall, preserve UNKNOWN,
    # capture cross-app causal edges, and suppress fleeting noise + mastered boilerplate.
    assert c1.target_term_recall > s1.target_term_recall
    assert c1.target_term_recall > s2.target_term_recall
    assert c1.causal_edge_count > 0
    assert c1.unknown_preserved is True
    assert c1.noise_leakage_rate < direct.noise_leakage_rate
    assert c1.familiar_leakage_rate < direct.familiar_leakage_rate

    md = report.to_markdown()
    assert "S1_SingleEndFrame" in md
    assert "S2_StartEndFrames" in md
    assert "C1_FullCoDesk" in md
