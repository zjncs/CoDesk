"""Insight 2b: SemanticDiffBuilder collapsing desktop traces into ThreeTierCapsules."""

from __future__ import annotations

import time
from typing import Any, Protocol
import uuid

from codesk.core.cognitive_gap import GapScore
from codesk.core.grounding import (
    EpistemicTier,
    EvidenceSlice,
    GroundingItem,
    ThreeTierCapsule,
    sanitize_no_focus_inference,
)
from codesk.core.screen_evidence import prioritized_lines, summarize_screen
from codesk.core.workspace_graph import GraphNode, WorkspaceGraph


class _SynthesizerProtocol(Protocol):
    def synthesize_capsule(
        self,
        *,
        strategy: str,
        node_label: str,
        app_hint: str,
        observed_texts: list[str],
        causal_path: list[str],
        concepts: list[str],
        preference_rules: list[str],
        goal_title: str,
    ) -> dict[str, str]: ...


class SemanticDiffBuilder:
    """Collapses redundant paging/revisits into compact ``ThreeTierCapsule`` artifacts.

    - Strictly separates ``OBS`` (on-screen facts), ``INF`` (tentative draft),
      ``CONF`` (user-confirmed stop-point), and ``UNKNOWN`` (static-screen intervals).
    - Attaches cropped visual evidence slices and cross-app causal paths.
    - Enforces the zero-focus-inference invariant across every output field.
    """

    def __init__(
        self,
        max_capsules: int = 4,
        llm_gateway: _SynthesizerProtocol | None = None,
    ) -> None:
        self.max_capsules = max(1, int(max_capsules))
        self.llm_gateway = llm_gateway

    def build_capsules(
        self,
        *,
        session_id: str,
        graph: WorkspaceGraph,
        ranked_nodes: list[tuple[GraphNode, GapScore]],
        strategy: str = "work_stoppoint",
        preference_rules: list[str] | None = None,
        goal_title: str = "",
    ) -> list[ThreeTierCapsule]:
        """Compile ranked graph nodes and static spans into ``ThreeTierCapsule`` list."""
        prefs = list(preference_rules or [])
        selected = ranked_nodes[: self.max_capsules]

        if not selected:
            if graph.static_spans:
                return [
                    ThreeTierCapsule(
                        capsule_id=f"cap_{uuid.uuid4().hex[:10]}",
                        session_id=session_id,
                        strategy=strategy,
                        title="静态屏幕区间记录 (UNKNOWN)",
                        observed_facts=[
                            GroundingItem(
                                tier=EpistemicTier.OBS,
                                statement="本次采集窗口内未检测到有效视觉变化。",
                                confidence=1.0,
                                evidence_ids=[],
                            )
                        ],
                        inferred_draft="屏幕持续静止，无法判断进展，保留 UNKNOWN 记录。",
                        confirmed_stop_point="",
                        next_step="恢复屏幕操作后继续自动记录。",
                        unknown_spans=list(graph.static_spans),
                        salience_score=0.0,
                        status="draft",
                        created_at=time.time(),
                        causal_path=[],
                        evidence_slices=[],
                        concepts=[],
                    )
                ]
            return []

        capsules: list[ThreeTierCapsule] = []
        for idx, (node, gap) in enumerate(selected):
            slices: list[EvidenceSlice] = list(node.evidence_slices[:3])
            ev_ids = [s.slice_id for s in slices]

            observed_facts = self._build_observed_facts(node, slices)
            causal_path = graph.causal_path_for(node.node_id)
            concepts = list(gap.matched_concepts or node.concepts)[:6]
            observed_texts = [f.statement for f in observed_facts]

            if self.llm_gateway is not None and getattr(self.llm_gateway, "is_online", True):
                synth = self.llm_gateway.synthesize_capsule(
                    strategy=strategy,
                    node_label=node.label,
                    app_hint=node.app_hint,
                    observed_texts=observed_texts,
                    causal_path=causal_path,
                    concepts=concepts,
                    preference_rules=prefs,
                    goal_title=goal_title,
                )
            else:
                synth = summarize_screen(node.app_hint, node.label, node.latest_text or node.text_digest, node.visual_summary)

            # Attach session static_spans to the primary capsule (and any overlapping ones).
            node_unknowns = list(graph.static_spans) if idx == 0 else [
                sp
                for sp in graph.static_spans
                if sp.get("start_sec", 0.0) <= node.last_seen_sec + 30.0
                and sp.get("end_sec", 0.0) >= node.first_seen_sec - 30.0
            ]

            capsule = ThreeTierCapsule(
                capsule_id=f"cap_{uuid.uuid4().hex[:10]}",
                session_id=session_id,
                strategy=strategy,
                title=sanitize_no_focus_inference(
                    synth.get("title") or f"[{node.app_hint}] {node.label}"
                ),
                observed_facts=observed_facts,
                inferred_draft=sanitize_no_focus_inference(
                    synth.get("inferred_draft", "")
                ),
                confirmed_stop_point="",
                next_step=sanitize_no_focus_inference(synth.get("next_step", "")),
                unknown_spans=node_unknowns,
                salience_score=round(
                    float(gap.composite_score or node.salience_score), 4
                ),
                status="draft",
                created_at=time.time(),
                causal_path=causal_path,
                evidence_slices=slices,
                concepts=concepts,
            )
            capsules.append(capsule)

        return capsules

    def _build_observed_facts(
        self, node: GraphNode, slices: list[EvidenceSlice]
    ) -> list[GroundingItem]:
        facts: list[GroundingItem] = []
        ev_ids = [s.slice_id for s in slices]
        facts.append(
            GroundingItem(
                tier=EpistemicTier.OBS,
                statement=(
                    f"前台窗口：{node.app_hint} · {node.label}"
                ),
                confidence=1.0,
                evidence_ids=ev_ids,
            )
        )
        for sl in slices[:2]:
            if sl.ocr_excerpt.strip():
                excerpt = "；".join(prioritized_lines(sl.ocr_excerpt)[:3])
                if not excerpt:
                    continue
                facts.append(
                    GroundingItem(
                        tier=EpistemicTier.OBS,
                        statement=f"屏幕可见（{sl.active_sec:.0f}s）：{excerpt[:300]}",
                        confidence=0.95,
                        evidence_ids=[sl.slice_id],
                    )
                )
        return facts[1:] or facts
