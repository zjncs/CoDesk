"""Priority ablation harness: S1 vs S2 vs Direct Prompt Baseline vs Full CoDesk (C1)."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import sys
import time
from typing import Any, Iterable, Sequence

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _REPO_ROOT / "src"
if _SRC_DIR.is_dir() and str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from codesk.core.cognitive_gap import CognitiveGapFilter, GapScore, KnowledgeEntry
from codesk.core.grounding import ThreeTierCapsule
from codesk.core.semantic_diff import SemanticDiffBuilder
from codesk.core.workspace_graph import (
    FrameEvent,
    WorkspaceGraphCompiler,
    extract_concepts,
)


@dataclass(slots=True)
class ConditionMetrics:
    """Quantitative comparison metrics for one ablation condition."""

    condition: str
    input_frame_count: int
    capsule_count: int
    target_term_recall: float
    noise_leakage_rate: float
    familiar_leakage_rate: float
    causal_edge_count: int
    unknown_preserved: bool
    input_char_count: int
    output_char_count: int
    compression_ratio: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class AblationReport:
    """Full comparison table across S1, S2, Direct Prompt Baseline, and Full CoDesk (C1)."""

    goal_title: str
    total_session_frames: int
    conditions: list[ConditionMetrics]

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal_title": self.goal_title,
            "total_session_frames": self.total_session_frames,
            "conditions": [c.to_dict() for c in self.conditions],
        }

    def to_markdown(self) -> str:
        lines = [
            "# CoDesk Frame & Pipeline Priority Ablation Report",
            "",
            f"- Goal: `{self.goal_title}`",
            f"- Total Session Frames: `{self.total_session_frames}`",
            "",
            "| Condition | Input Frames | Capsules | Target Recall | Noise Leak | Familiar Leak | Causal Edges | UNKNOWN Preserved | Compression |",
            "|---|---:|---:|---:|---:|---:|---:|:---:|---:|",
        ]
        for c in self.conditions:
            lines.append(
                f"| {c.condition} | {c.input_frame_count} | {c.capsule_count} | "
                f"{c.target_term_recall:.3f} | {c.noise_leakage_rate:.3f} | "
                f"{c.familiar_leakage_rate:.3f} | {c.causal_edge_count} | "
                f"{'YES' if c.unknown_preserved else 'NO'} | {c.compression_ratio:.3f} |"
            )
        return "\n".join(lines)


def _extract_output_terms(capsules: Sequence[ThreeTierCapsule]) -> set[str]:
    terms: set[str] = set()
    for cap in capsules:
        for c in cap.concepts:
            terms.add(c.lower())
        text_blob = " ".join(
            [
                cap.title,
                cap.inferred_draft,
                cap.next_step,
                *(obs.statement for obs in cap.observed_facts),
            ]
        )
        for tok in extract_concepts(text_blob, limit=32):
            terms.add(tok.lower())
    return terms


def _compute_metrics(
    condition: str,
    input_events: Sequence[FrameEvent],
    capsules: Sequence[ThreeTierCapsule],
    *,
    causal_edge_count: int,
    unknown_preserved: bool,
    target_terms: set[str],
    noise_terms: set[str],
    familiar_terms: set[str],
) -> ConditionMetrics:
    out_terms = _extract_output_terms(capsules)
    recall = (
        len(out_terms & target_terms) / float(max(1, len(target_terms)))
        if target_terms
        else 1.0
    )
    noise_leak = (
        len(out_terms & noise_terms) / float(max(1, len(noise_terms)))
        if noise_terms
        else 0.0
    )
    fam_leak = (
        len(out_terms & familiar_terms) / float(max(1, len(familiar_terms)))
        if familiar_terms
        else 0.0
    )
    in_chars = sum(len(e.ocr_text or "") + len(e.window_title or "") for e in input_events)
    out_chars = sum(
        len(c.title)
        + len(c.inferred_draft)
        + sum(len(o.statement) for o in c.observed_facts)
        for c in capsules
    )
    compression = round(out_chars / float(max(1, in_chars)), 3)

    return ConditionMetrics(
        condition=condition,
        input_frame_count=len(input_events),
        capsule_count=len(capsules),
        target_term_recall=round(recall, 3),
        noise_leakage_rate=round(noise_leak, 3),
        familiar_leakage_rate=round(fam_leak, 3),
        causal_edge_count=causal_edge_count,
        unknown_preserved=unknown_preserved,
        input_char_count=in_chars,
        output_char_count=out_chars,
        compression_ratio=compression,
    )


def _run_direct_prompt_baseline(
    events: Sequence[FrameEvent],
    *,
    target_terms: set[str],
    noise_terms: set[str],
    familiar_terms: set[str],
) -> ConditionMetrics:
    """Direct Prompt Baseline: naive per-frame text concatenation with no Graph/Gap/Diff."""
    non_empty = [e for e in events if not e.is_static and (e.ocr_text or e.window_title)]
    # Naive prompt emits every frame's OCR/title directly without filtering or deduplication.
    out_terms: set[str] = set()
    out_chars = 0
    for ev in non_empty:
        blob = f"{ev.window_title} {ev.ocr_text}".strip()
        out_chars += len(blob)
        for tok in extract_concepts(blob, limit=32):
            out_terms.add(tok.lower())

    recall = len(out_terms & target_terms) / float(max(1, len(target_terms))) if target_terms else 1.0
    noise_leak = len(out_terms & noise_terms) / float(max(1, len(noise_terms))) if noise_terms else 0.0
    fam_leak = len(out_terms & familiar_terms) / float(max(1, len(familiar_terms))) if familiar_terms else 0.0
    in_chars = sum(len(e.ocr_text or "") + len(e.window_title or "") for e in events)

    return ConditionMetrics(
        condition="DirectPromptBaseline",
        input_frame_count=len(events),
        capsule_count=len(non_empty),
        target_term_recall=round(recall, 3),
        noise_leakage_rate=round(noise_leak, 3),
        familiar_leakage_rate=round(fam_leak, 3),
        causal_edge_count=0,
        unknown_preserved=False,
        input_char_count=in_chars,
        output_char_count=out_chars,
        compression_ratio=round(out_chars / float(max(1, in_chars)), 3),
    )


def _run_graph_condition(
    condition: str,
    events: Sequence[FrameEvent],
    *,
    goal_title: str,
    strategy: str,
    target_terms: set[str],
    noise_terms: set[str],
    familiar_terms: set[str],
    use_cognitive_gap: bool,
    max_capsules: int = 3,
) -> ConditionMetrics:
    compiler = WorkspaceGraphCompiler()
    graph = compiler.compile(f"ablation_{condition}", list(events))
    builder = SemanticDiffBuilder(max_capsules=max_capsules)

    if use_cognitive_gap:
        now = time.time()
        seed_entries = [
            KnowledgeEntry(
                concept=term,
                familiarity=0.94,
                exposure_count=12,
                last_seen_ts=now,
                user_pinned=False,
            )
            for term in familiar_terms
        ]
        gap_filter = CognitiveGapFilter(initial_entries=seed_entries)
        ranked_nodes = gap_filter.filter_graph(graph, min_novelty=0.25, top_k=max_capsules)
        # Exclude low-salience single-visit fleeting noise (< 10s dwell & 0 revisits) in C1
        ranked_nodes = [
            (n, g)
            for n, g in ranked_nodes
            if (n.dwell_sec >= 12.0 or n.revisit_count > 0 or g.struggle_score >= 0.45)
        ] or ranked_nodes[:1]
    else:
        ranked_nodes = [
            (
                node,
                GapScore(
                    node_id=node.node_id,
                    novelty_score=1.0,
                    struggle_score=0.0,
                    composite_score=node.salience_score,
                    matched_concepts=list(node.concepts),
                    suppressed_concepts=[],
                ),
            )
            for node in graph.nodes
        ]

    capsules = builder.build_capsules(
        session_id=f"ablation_{condition}",
        graph=graph,
        ranked_nodes=ranked_nodes,
        strategy=strategy,
        goal_title=goal_title,
    )
    unknown_preserved = bool(graph.static_spans) and any(
        bool(c.unknown_spans) for c in capsules
    )
    return _compute_metrics(
        condition,
        events,
        capsules,
        causal_edge_count=len(graph.edges),
        unknown_preserved=unknown_preserved,
        target_terms=target_terms,
        noise_terms=noise_terms,
        familiar_terms=familiar_terms,
    )


def run_ablation(
    events: Sequence[FrameEvent],
    *,
    goal_title: str,
    target_terms: Iterable[str],
    noise_terms: Iterable[str] = (),
    familiar_terms: Iterable[str] = (),
    strategy: str = "study_notes",
) -> AblationReport:
    """Compare S1, S2, DirectPromptBaseline, and Full CoDesk (C1) on the same session."""
    ordered = sorted(events, key=lambda e: (e.active_sec, e.timestamp_ms))
    t_set = {t.lower() for t in target_terms}
    n_set = {t.lower() for t in noise_terms}
    f_set = {t.lower() for t in familiar_terms}

    non_static = [e for e in ordered if not e.is_static]
    s1_events = [non_static[-1]] if non_static else ordered[-1:]
    s2_events = (
        [non_static[0], non_static[-1]]
        if len(non_static) > 1
        else list(s1_events)
    )

    s1 = _run_graph_condition(
        "S1_SingleEndFrame",
        s1_events,
        goal_title=goal_title,
        strategy=strategy,
        target_terms=t_set,
        noise_terms=n_set,
        familiar_terms=f_set,
        use_cognitive_gap=False,
        max_capsules=5,
    )
    s2 = _run_graph_condition(
        "S2_StartEndFrames",
        s2_events,
        goal_title=goal_title,
        strategy=strategy,
        target_terms=t_set,
        noise_terms=n_set,
        familiar_terms=f_set,
        use_cognitive_gap=False,
        max_capsules=5,
    )
    direct = _run_direct_prompt_baseline(
        ordered,
        target_terms=t_set,
        noise_terms=n_set,
        familiar_terms=f_set,
    )
    c1 = _run_graph_condition(
        "C1_FullCoDesk",
        ordered,
        goal_title=goal_title,
        strategy=strategy,
        target_terms=t_set,
        noise_terms=n_set,
        familiar_terms=f_set,
        use_cognitive_gap=True,
        max_capsules=3,
    )

    return AblationReport(
        goal_title=goal_title,
        total_session_frames=len(ordered),
        conditions=[s1, s2, direct, c1],
    )


def build_synthetic_benchmark() -> tuple[list[FrameEvent], dict[str, Any]]:
    """Build a deterministic synthetic desktop session for hardware-free ablation runs."""
    events = [
        # Familiar boilerplate at start (should be suppressed by CognitiveGapFilter in C1)
        FrameEvent(
            event_id="b01",
            timestamp_ms=1_000,
            active_sec=0.0,
            app_hint="VSCode",
            window_title="Python",
            ocr_text="Python Import Print Boilerplate",
            diff_score=0.10,
            is_keyframe=True,
        ),
        # Target study node 1: FlashAttention paper
        FrameEvent(
            event_id="b02",
            timestamp_ms=15_000,
            active_sec=15.0,
            app_hint="Preview",
            window_title="FlashAttention_Paper.pdf",
            ocr_text="FlashAttention OnlineSoftmax Tiling SRAM HBM derivation",
            diff_score=0.55,
            is_keyframe=True,
        ),
        # Target coding node 2: kernel implementation + error
        FrameEvent(
            event_id="b03",
            timestamp_ms=55_000,
            active_sec=55.0,
            app_hint="VSCode",
            window_title="flash_attn_kernel.py",
            ocr_text="OnlineSoftmax Rescaling ValueError broadcast mismatch",
            diff_score=0.72,
            is_keyframe=True,
        ),
        # Fleeting notification noise (3s dwell, 0 revisits)
        FrameEvent(
            event_id="b04",
            timestamp_ms=90_000,
            active_sec=90.0,
            app_hint="Slack",
            window_title="Slack_Notification",
            ocr_text="LunchMenu CalendarPopup CoffeeBreak",
            diff_score=0.25,
            is_keyframe=True,
        ),
        # Cross-app revisit back to FlashAttention paper
        FrameEvent(
            event_id="b05",
            timestamp_ms=93_000,
            active_sec=93.0,
            app_hint="Preview",
            window_title="FlashAttention_Paper.pdf",
            ocr_text="FlashAttention OnlineSoftmax Rescaling SRAM Equation4",
            diff_score=0.48,
            is_keyframe=True,
        ),
        # Return to VSCode to fix and pass tests
        FrameEvent(
            event_id="b06",
            timestamp_ms=135_000,
            active_sec=135.0,
            app_hint="VSCode",
            window_title="flash_attn_kernel.py",
            ocr_text="Fixed OnlineSoftmax Rescaling Tiling SRAM kernel passed",
            diff_score=0.64,
            is_keyframe=True,
        ),
        # Static screen period -> UNKNOWN
        FrameEvent(
            event_id="b07",
            timestamp_ms=210_000,
            active_sec=210.0,
            app_hint="VSCode",
            window_title="flash_attn_kernel.py",
            ocr_text="",
            diff_score=0.0,
            is_keyframe=False,
            is_static=True,
        ),
        # Familiar boilerplate at end (so S1 single end-frame misses the core learning!)
        FrameEvent(
            event_id="b08",
            timestamp_ms=275_000,
            active_sec=275.0,
            app_hint="VSCode",
            window_title="Python",
            ocr_text="Python Import Print Boilerplate",
            diff_score=0.12,
            is_keyframe=True,
        ),
    ]
    meta = {
        "goal_title": "FlashAttention OnlineSoftmax 原理推导与核函数实现",
        "target_terms": ["FlashAttention", "OnlineSoftmax", "Tiling", "SRAM", "Rescaling"],
        "noise_terms": ["LunchMenu", "CalendarPopup", "CoffeeBreak"],
        "familiar_terms": ["Python", "Import", "Print", "Boilerplate"],
        "strategy": "study_notes",
    }
    return events, meta


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="CoDesk priority ablation: S1 vs S2 vs DirectPromptBaseline vs Full CoDesk (C1)."
    )
    parser.add_argument("--json", dest="as_json", action="store_true", help="Output JSON.")
    parser.add_argument("--out", default=None, help="Optional file path to save output.")
    args = parser.parse_args(argv)

    events, meta = build_synthetic_benchmark()
    report = run_ablation(
        events,
        goal_title=meta["goal_title"],
        target_terms=meta["target_terms"],
        noise_terms=meta["noise_terms"],
        familiar_terms=meta["familiar_terms"],
        strategy=meta["strategy"],
    )
    rendered = (
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2)
        if args.as_json
        else report.to_markdown()
    )
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
