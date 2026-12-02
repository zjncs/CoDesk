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

            if self.llm_gateway is not None:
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
                synth = self._deterministic_synthesis(
                    strategy=strategy,
                    node=node,
                    gap=gap,
                    causal_path=causal_path,
                    concepts=concepts,
                    goal_title=goal_title,
                )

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
                    f"在 {node.app_hint} 视图「{node.label}」累计停留 {node.dwell_sec:.0f}s，"
                    f"变化密度 {node.change_density:.2f}，跨上下文回看 {node.revisit_count} 次。"
                ),
                confidence=1.0,
                evidence_ids=ev_ids,
            )
        )
        for sl in slices[:2]:
            if sl.ocr_excerpt.strip():
                facts.append(
                    GroundingItem(
                        tier=EpistemicTier.OBS,
                        statement=f"屏幕可见文本（{sl.active_sec:.0f}s）：{sl.ocr_excerpt.strip()[:160]}",
                        confidence=0.95,
                        evidence_ids=[sl.slice_id],
                    )
                )
        return facts

    def _deterministic_synthesis(
        self,
        *,
        strategy: str,
        node: GraphNode,
        gap: GapScore,
        causal_path: list[str],
        concepts: list[str],
        goal_title: str,
    ) -> dict[str, str]:
        concept_str = "、".join(concepts[:4]) if concepts else node.label
        path_str = " -> ".join(causal_path) if causal_path else f"{node.app_hint}: {node.label}"
        goal_prefix = f"围绕今日目标「{goal_title}」，" if goal_title else ""

        if strategy == "study_notes":
            title = f"学习笔记切片：{node.label[:48]}"
            draft = (
                f"[待确认草稿] {goal_prefix}在「{path_str}」轨迹中重点接触了 {concept_str} "
                f"（新颖度 {gap.novelty_score:.2f}，回看 {node.revisit_count} 次）。"
                f"建议将此处核心定义/公式保留为今日增量笔记。"
            )
            next_step = f"复核并补充「{concept_str}」的关键推导或反例。"
        else:
            title = f"工作停点胶囊：{node.label[:48]}"
            draft = (
                f"[待确认草稿] {goal_prefix}当前跨应用链路停留在「{path_str}」，"
                f"涉及关键实体：{concept_str}。请确认此处是否为当前停点。"
            )
            next_step = f"回到 {node.app_hint} 的「{node.label[:40]}」继续处理 {concept_str}。"

        return {
            "title": title,
            "inferred_draft": draft,
            "next_step": next_step,
        }
