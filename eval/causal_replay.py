"""Strict causal (<= t) offline replay harness with explicit no-future-leakage assertions."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import sys
from typing import Any, Sequence

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _REPO_ROOT / "src"
if _SRC_DIR.is_dir() and str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from codesk.core.harness import AgentHarness
from codesk.core.workspace_graph import FrameEvent


class CausalLeakageError(RuntimeError):
    """Raised when any frame or evidence slice with ``active_sec > cutoff_sec`` leaks into replay."""


def assert_no_future_leakage(
    events: Sequence[FrameEvent], cutoff_sec: float
) -> None:
    """Strictly assert that every event satisfies ``event.active_sec <= cutoff_sec``."""
    leaked = [ev for ev in events if ev.active_sec > cutoff_sec]
    if leaked:
        worst = max(leaked, key=lambda e: e.active_sec)
        raise CausalLeakageError(
            f"Future leakage detected at cutoff={cutoff_sec:.2f}s: "
            f"{len(leaked)} event(s) exceed cutoff (e.g. event_id={worst.event_id}, "
            f"active_sec={worst.active_sec:.2f}s)."
        )


def slice_causal_events(
    events: Sequence[FrameEvent], cutoff_sec: float
) -> list[FrameEvent]:
    """Return chronologically ordered events with ``active_sec <= cutoff_sec``."""
    sliced = sorted(
        (ev for ev in events if ev.active_sec <= cutoff_sec),
        key=lambda e: (e.active_sec, e.timestamp_ms),
    )
    assert_no_future_leakage(sliced, cutoff_sec)
    return sliced


@dataclass(slots=True)
class CausalReplayStep:
    """Evaluation snapshot at a single causal checkpoint ``t = cutoff_sec``."""

    cutoff_sec: float
    observed_event_count: int
    max_observed_sec: float
    node_count: int
    edge_count: int
    capsule_count: int
    unknown_span_count: int
    capsule_titles: list[str] = field(default_factory=list)
    strict_causal_verified: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class CausalReplayReport:
    """Multi-checkpoint strict causal replay report."""

    session_id: str
    total_events: int
    steps: list[CausalReplayStep]
    all_steps_verified: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "total_events": self.total_events,
            "all_steps_verified": self.all_steps_verified,
            "steps": [s.to_dict() for s in self.steps],
        }

    def to_markdown(self) -> str:
        lines = [
            f"# CoDesk Strict Causal Replay Report (`{self.session_id}`)",
            "",
            f"- Total session events: `{self.total_events}`",
            f"- All checkpoints strictly causal (`<= t`): `{self.all_steps_verified}`",
            "",
            "| Cutoff (s) | Observed Events | Max Observed (s) | Nodes | Edges | Capsules | UNKNOWN Spans | Verified |",
            "|---:|---:|---:|---:|---:|---:|---:|:---:|",
        ]
        for s in self.steps:
            lines.append(
                f"| {s.cutoff_sec:.1f} | {s.observed_event_count} | {s.max_observed_sec:.1f} | "
                f"{s.node_count} | {s.edge_count} | {s.capsule_count} | "
                f"{s.unknown_span_count} | {'PASS' if s.strict_causal_verified else 'FAIL'} |"
            )
        return "\n".join(lines)


class CausalReplayHarness:
    """Offline causal replay engine enforcing strict ``<= t`` boundaries on every stage."""

    def __init__(self, harness_factory: Any | None = None) -> None:
        self._harness_factory = harness_factory or AgentHarness

    def run_step(
        self,
        session_id: str,
        events: Sequence[FrameEvent],
        cutoff_sec: float,
        *,
        allow_slice: bool = True,
        strategy: str = "auto",
        goal_title: str = "",
    ) -> CausalReplayStep:
        """Execute a single causal checkpoint at ``t = cutoff_sec``.

        When ``allow_slice=False``, passing any event with ``active_sec > cutoff_sec``
        immediately raises ``CausalLeakageError`` instead of silently filtering.
        """
        if allow_slice:
            causal_events = slice_causal_events(events, cutoff_sec)
        else:
            assert_no_future_leakage(events, cutoff_sec)
            causal_events = sorted(events, key=lambda e: (e.active_sec, e.timestamp_ms))

        harness: AgentHarness = self._harness_factory()
        step_sid = f"{session_id}_t{int(cutoff_sec)}"
        result = harness.run_pipeline(
            step_sid,
            events=causal_events,
            strategy=strategy,
            goal_title=goal_title,
        )

        # Double-verify output evidence slices also contain zero future timestamps.
        for cap in result.capsules:
            for sl in cap.evidence_slices:
                if sl.active_sec > cutoff_sec:
                    raise CausalLeakageError(
                        f"Output capsule '{cap.capsule_id}' leaked future slice "
                        f"at {sl.active_sec:.2f}s > cutoff {cutoff_sec:.2f}s."
                    )

        max_obs = max((e.active_sec for e in causal_events), default=0.0)
        assert max_obs <= cutoff_sec, "Causal invariant violated!"

        return CausalReplayStep(
            cutoff_sec=float(cutoff_sec),
            observed_event_count=len(causal_events),
            max_observed_sec=round(max_obs, 3),
            node_count=len(result.graph.nodes),
            edge_count=len(result.graph.edges),
            capsule_count=len(result.capsules),
            unknown_span_count=len(result.graph.static_spans),
            capsule_titles=[c.title for c in result.capsules],
            strict_causal_verified=True,
        )

    def run_replay(
        self,
        session_id: str,
        events: Sequence[FrameEvent],
        checkpoints: Sequence[float],
        *,
        strategy: str = "auto",
        goal_title: str = "",
    ) -> CausalReplayReport:
        """Run strict causal replay across an ordered sequence of checkpoints."""
        steps: list[CausalReplayStep] = []
        for cutoff in sorted(float(c) for c in checkpoints):
            step = self.run_step(
                session_id,
                events,
                cutoff,
                allow_slice=True,
                strategy=strategy,
                goal_title=goal_title,
            )
            steps.append(step)

        return CausalReplayReport(
            session_id=session_id,
            total_events=len(events),
            steps=steps,
            all_steps_verified=all(s.strict_causal_verified for s in steps),
        )


def _build_sample_events() -> list[FrameEvent]:
    return [
        FrameEvent(
            event_id="ev_01",
            timestamp_ms=1_000,
            active_sec=10.0,
            app_hint="Preview",
            window_title="FlashAttention_2022.pdf",
            ocr_text="Online Softmax Tiling SRAM HBM IO derivation",
            diff_score=0.45,
            is_keyframe=True,
        ),
        FrameEvent(
            event_id="ev_02",
            timestamp_ms=40_000,
            active_sec=40.0,
            app_hint="VSCode",
            window_title="flash_attn_kernel.py",
            ocr_text="def online_softmax_tile(q, k, v): ValueError shape mismatch",
            diff_score=0.62,
            is_keyframe=True,
        ),
        FrameEvent(
            event_id="ev_03",
            timestamp_ms=75_000,
            active_sec=75.0,
            app_hint="Preview",
            window_title="FlashAttention_2022.pdf",
            ocr_text="Equation 4 rescaling factor exp(m_old - m_new) verification",
            diff_score=0.38,
            is_keyframe=True,
        ),
        FrameEvent(
            event_id="ev_04",
            timestamp_ms=145_000,
            active_sec=145.0,
            app_hint="Preview",
            window_title="FlashAttention_2022.pdf",
            ocr_text="",
            diff_score=0.0,
            is_keyframe=False,
            is_static=True,
        ),
        FrameEvent(
            event_id="ev_05",
            timestamp_ms=190_000,
            active_sec=190.0,
            app_hint="VSCode",
            window_title="flash_attn_kernel.py",
            ocr_text="Fixed rescaling factor; pytest passed 4/4",
            diff_score=0.51,
            is_keyframe=True,
        ),
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CoDesk strict causal (<= t) replay harness.")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Output JSON.")
    args = parser.parse_args(argv)

    events = _build_sample_events()
    replay = CausalReplayHarness()
    report = replay.run_replay(
        "demo_causal_session",
        events,
        checkpoints=[30.0, 80.0, 150.0, 200.0],
        strategy="study_notes",
        goal_title="FlashAttention Online Softmax 推导与复现",
    )
    if args.as_json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(report.to_markdown())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
