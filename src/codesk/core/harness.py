"""AgentHarness: commercial-grade upstream/downstream orchestrator with structured TraceSpans."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import inspect
import threading
import json
import time
from typing import Any, Callable
import uuid

from codesk.adapters.llm import LLMGateway
from codesk.adapters.store import CoDeskStore
from codesk.core.context_manager import ContextAssembler
from codesk.core.cognitive_gap import CognitiveGapFilter, GapScore
from codesk.core.daily_kb import DailyKnowledgeBase, DailyReport
from codesk.core.grounding import ThreeTierCapsule
from codesk.core.privacy import PrivacyGate, RedactionReceipt
from codesk.core.semantic_diff import SemanticDiffBuilder
from codesk.core.strategies.companion_cue import CompanionCueStrategy, PetState
from codesk.core.strategies.registry import (
    StrategyContext,
    StrategyOutput,
    StrategyRegistry,
)
from codesk.core.strategies.study_notes import StudyNotesStrategy
from codesk.core.strategies.work_stoppoint import WorkStopPointStrategy
from codesk.core.workspace_graph import (
    FrameEvent,
    extract_concepts,
    GraphNode,
    WorkspaceGraph,
    WorkspaceGraphCompiler,
)
from codesk.sensing.ax_tree import AXWindowSnapshot, MacAXExtractor
from codesk.sensing.frame_diff import FrameDiffDetector, VisualChangeResult
from codesk.sensing.ocr import LocalOCREngine, OCRResult
from codesk.sensing.screen_capture import CapturedFrame
from codesk.sensing.visual_gate import TieredVisualGate


@dataclass(slots=True)
class TraceSpan:
    """Structured execution trace span emitted at each AgentHarness stage."""

    span_id: str
    ts: float
    clock: str
    kind: str  # SENSING | PRIVACY | GRAPH | COGNITIVE_GAP | DIFF | STRATEGY | DAILY_KB | CHAT
    title: str
    summary: str
    duration_ms: float
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "span_id": self.span_id,
            "ts": self.ts,
            "clock": self.clock,
            "kind": self.kind,
            "title": self.title,
            "summary": self.summary,
            "duration_ms": round(float(self.duration_ms), 2),
            "payload": dict(self.payload),
        }


@dataclass(slots=True)
class ReasoningMetadata:
    """Summary metadata for a completed AgentHarness pipeline execution."""

    model: str
    mode: str
    offline_fallback: bool
    latency_ms: float
    input_events: int
    output_capsules: int
    redacted_frames: int
    unknown_spans_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "mode": self.mode,
            "offline_fallback": self.offline_fallback,
            "latency_ms": round(float(self.latency_ms), 2),
            "input_events": self.input_events,
            "output_capsules": self.output_capsules,
            "redacted_frames": self.redacted_frames,
            "unknown_spans_count": self.unknown_spans_count,
        }


@dataclass(slots=True)
class HarnessResult:
    """Full structured output of one ``AgentHarness.run_pipeline`` invocation."""

    session_id: str
    graph: WorkspaceGraph
    ranked_nodes: list[tuple[GraphNode, GapScore]]
    capsules: list[ThreeTierCapsule]
    strategy_output: StrategyOutput
    cue_output: StrategyOutput
    redaction_receipt: RedactionReceipt
    metadata: ReasoningMetadata
    traces: list[TraceSpan] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "graph": self.graph.to_dict(),
            "capsules": [c.to_dict() for c in self.capsules],
            "strategy_output": self.strategy_output.to_dict(),
            "cue_output": self.cue_output.to_dict(),
            "redaction_receipt": self.redaction_receipt.to_dict(),
            "metadata": self.metadata.to_dict(),
            "traces": [t.to_dict() for t in self.traces],
        }


class AgentHarness:
    """End-to-end CoDesk orchestrator wiring sensing, privacy, 3 insights, strategies, and storage."""

    def __init__(
        self,
        *,
        store: CoDeskStore | None = None,
        llm_gateway: LLMGateway | None = None,
        frame_diff: FrameDiffDetector | None = None,
        ocr_engine: LocalOCREngine | None = None,
        ax_extractor: MacAXExtractor | None = None,
        privacy_gate: PrivacyGate | None = None,
        graph_compiler: WorkspaceGraphCompiler | None = None,
        cognitive_gap: CognitiveGapFilter | None = None,
        semantic_diff: SemanticDiffBuilder | None = None,
        strategy_registry: StrategyRegistry | None = None,
        daily_kb: DailyKnowledgeBase | None = None,
        on_trace: Callable[[TraceSpan], None] | None = None,
        visual_gate: TieredVisualGate | None = None,
        vision_analyzer: Callable[..., str | None] | None = None,
        vision_available_fn: Callable[[], bool] | None = None,
        async_vlm: bool = False,
        enable_ocr: bool = False,
    ) -> None:
        self.store = store or CoDeskStore(":memory:")
        self.llm_gateway = llm_gateway or LLMGateway()
        self.frame_diff = frame_diff or FrameDiffDetector()
        self.ocr_engine = ocr_engine or LocalOCREngine()
        self.enable_ocr = enable_ocr
        self.ax_extractor = ax_extractor or MacAXExtractor(enabled=False)
        self.privacy_gate = privacy_gate or PrivacyGate()
        self.graph_compiler = graph_compiler or WorkspaceGraphCompiler()
        self.cognitive_gap = cognitive_gap or CognitiveGapFilter(
            initial_entries=self.store.list_knowledge_entries()
        )
        self.semantic_diff = semantic_diff or SemanticDiffBuilder(
            llm_gateway=self.llm_gateway
        )
        self.daily_kb = daily_kb or DailyKnowledgeBase(store=self.store)
        self.visual_gate = visual_gate or TieredVisualGate()
        self.vision_analyzer = vision_analyzer
        self.vision_available_fn = vision_available_fn
        self.async_vlm = async_vlm
        self._vision_lock = threading.Lock()
        self._vision_busy = False
        self._vision_epoch = 0
        self._last_vlm_summary: dict[str, str] = {}
        self._last_vlm_active_sec: dict[str, float] = {}

        self.companion_cue = CompanionCueStrategy()
        if strategy_registry is not None:
            self.strategy_registry = strategy_registry
        else:
            self.strategy_registry = StrategyRegistry()
            self.strategy_registry.register(StudyNotesStrategy())
            self.strategy_registry.register(WorkStopPointStrategy())
            self.strategy_registry.register(self.companion_cue)

        self._on_trace = on_trace
        self._session_events: dict[str, list[FrameEvent]] = {}
        self._session_graphs: dict[str, WorkspaceGraph] = {}
        self._traces: list[TraceSpan] = []

    def set_trace_callback(self, callback: Callable[[TraceSpan], None] | None) -> None:
        """Attach or detach a live trace listener (e.g. WebSocket broadcaster)."""
        self._on_trace = callback

    def get_session_events(self, session_id: str) -> list[FrameEvent]:
        return list(self._session_events.get(session_id, []))

    def get_session_graph(self, session_id: str) -> WorkspaceGraph | None:
        return self._session_graphs.get(session_id)

    def get_traces(
        self, session_id: str | None = None, limit: int = 100
    ) -> list[TraceSpan]:
        if session_id is None:
            return self._traces[-limit:]
        return [
            t
            for t in self._traces
            if t.payload.get("session_id") == session_id
        ][-limit:]

    def ingest_frame(
        self,
        session_id: str,
        frame: CapturedFrame,
        *,
        app_hint: str = "",
        window_title: str = "",
        injected_ocr: str | None = None,
        injected_ax: AXWindowSnapshot | None = None,
        capture_mode: str = "pixel_only",
        force_vlm: bool = False,
        goal_title: str = "",
    ) -> tuple[FrameEvent, VisualChangeResult, PetState]:
        """Run tiered sensing (L0 diff-skip -> L1 local OCR/AX -> L2 threshold VLM) and buffer FrameEvent."""
        t0 = time.perf_counter()
        diff_res = self.frame_diff.analyze(frame)
        history = self._session_events.get(session_id, [])
        is_first_frame = not history
        self.ax_extractor.enabled = capture_mode == "pixel_plus_ax"
        ax_snap = self.ax_extractor.capture_snapshot(injected=injected_ax)
        resolved_app = app_hint or (ax_snap.app_name if ax_snap.available else "") or "Desktop"
        resolved_title = window_title or (ax_snap.window_title if ax_snap.available else "")
        window_changed = bool(history and (resolved_app, resolved_title) != (history[-1].app_hint, history[-1].window_title))

        if injected_ocr is not None:
            ocr_res = self.ocr_engine.extract(
                frame.image_bytes,
                injected_text=injected_ocr,
            )
        elif not self.enable_ocr:
            ocr_res = OCRResult(text="", blocks=[], engine="disabled_vlm_only", latency_ms=0.0)
        elif (
            not is_first_frame
            and not window_changed
            and self.visual_gate.should_skip_l1(diff_res.diff_score, force_vlm=force_vlm)
        ):
            ocr_res = OCRResult(text="", blocks=[], engine="l0_diff_skip", latency_ms=0.0)
        else:
            ocr_res = self.ocr_engine.extract(
                frame.image_bytes,
                injected_text=None,
            )

        vlm_ready = bool(
            self.vision_analyzer is not None
            and not self._vision_busy
            and (self.vision_available_fn() if self.vision_available_fn is not None else True)
        )
        gate_decision = self.visual_gate.evaluate(
            diff_score=diff_res.diff_score,
            active_sec=frame.active_sec,
            ocr_text=ocr_res.text,
            app_name=resolved_app,
            window_title=resolved_title,
            vlm_available=vlm_ready,
            force_vlm=force_vlm,
            is_first_frame=is_first_frame or window_changed,
        )

        image_b64 = ""
        if (diff_res.is_keyframe or gate_decision.tier == "L2_VLM") and frame.image_bytes:
            _, image_b64 = self.frame_diff.crop_evidence_slice(
                frame.image_bytes, diff_res.changed_bbox
            )

        event = FrameEvent(
            event_id=f"ev_{uuid.uuid4().hex[:10]}",
            timestamp_ms=frame.timestamp_ms,
            active_sec=frame.active_sec,
            app_hint=resolved_app,
            window_title=resolved_title,
            ocr_text=ocr_res.text,
            ocr_blocks=ocr_res.blocks,
            diff_score=diff_res.diff_score,
            is_keyframe=diff_res.is_keyframe or gate_decision.tier == "L2_VLM",
            is_static=diff_res.is_static,
            changed_bbox=diff_res.changed_bbox,
            image_b64=image_b64,
            ax_summary=ax_snap.tree_summary if ax_snap.available else "",
        )
        safe_events, _ = self.privacy_gate.filter_events(session_id, [event])
        self._session_events.setdefault(session_id, []).extend(safe_events)
        if len(self._session_events[session_id]) > 1800:
            del self._session_events[session_id][:-1800]

        if (
            gate_decision.tier == "L2_VLM" and self.vision_analyzer is not None and frame.image_bytes
            and safe_events and event.ocr_text == ocr_res.text
            and event.window_title == resolved_title and event.ax_summary == (ax_snap.tree_summary if ax_snap.available else "")
        ):
            img_copy = bytes(frame.image_bytes)
            ocr_copy = ocr_res.text
            analyzer = self.vision_analyzer
            clock_str = datetime.fromtimestamp(frame.timestamp_ms / 1000.0).strftime("%H:%M:%S")
            with self._vision_lock:
                epoch = self._vision_epoch
                self._vision_busy = True
                prev_summary = self._last_vlm_summary.get(session_id, "")
                prev_sec = self._last_vlm_active_sec.get(session_id)
                elapsed_prev = (frame.active_sec - prev_sec) if prev_sec is not None else None

            def _run_l2_vlm() -> None:
                vt0 = time.perf_counter()
                try:
                    call_kwargs: dict[str, Any] = {
                        "app_name": resolved_app,
                        "window_title": resolved_title,
                        "ocr_snippet": ocr_copy,
                        "goal_title": goal_title,
                    }
                    sig = inspect.signature(analyzer)
                    params = sig.parameters
                    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
                    if has_var_kw or "clock_str" in params:
                        call_kwargs["clock_str"] = clock_str
                    if has_var_kw or "active_sec" in params:
                        call_kwargs["active_sec"] = frame.active_sec
                    if has_var_kw or "elapsed_since_prev_sec" in params:
                        call_kwargs["elapsed_since_prev_sec"] = elapsed_prev
                    if has_var_kw or "prev_visual_summary" in params:
                        call_kwargs["prev_visual_summary"] = prev_summary
                    summary = analyzer(img_copy, **call_kwargs)
                except Exception:
                    summary = None
                v_ms = (time.perf_counter() - vt0) * 1000.0
                with self._vision_lock:
                    self._vision_busy = False
                    if epoch != self._vision_epoch or not any(e is event for e in self._session_events.get(session_id, ())):
                        return
                    if summary:
                        summary = self.privacy_gate.redact_text(summary)
                        event.visual_summary = summary[:700]
                        self._last_vlm_summary[session_id] = event.visual_summary
                        self._last_vlm_active_sec[session_id] = frame.active_sec
                    self._emit_trace(
                        session_id=session_id,
                        kind="SENSING",
                        title=f"L2 视觉模型看图 [{resolved_app}]",
                        summary=(
                            f"{event.visual_summary}"
                            if summary
                            else f"reason={gate_decision.reason}, diff={diff_res.diff_score:.3f} -> 无返回/已降级"
                        ),
                        duration_ms=v_ms,
                        payload={
                            "session_id": session_id,
                            "event_id": event.event_id,
                            "app_hint": resolved_app,
                            "window_title": resolved_title,
                            "tier": "L2_VLM",
                            "reason": gate_decision.reason,
                            "diff_score": round(diff_res.diff_score, 4),
                            "vlm_ok": bool(summary),
                            "visual_summary": event.visual_summary if summary else "",
                        },
                    )

            if self.async_vlm and not force_vlm:
                threading.Thread(target=_run_l2_vlm, name="codesk-l2-vlm", daemon=True).start()
            else:
                _run_l2_vlm()

        pet_state = self.companion_cue.transition_for_frame(
            session_active=True,
            is_keyframe=diff_res.is_keyframe,
            is_static=diff_res.is_static,
        )

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self._emit_trace(
            session_id=session_id,
            kind="SENSING",
            title=f"帧感知 [{resolved_app}] · {gate_decision.tier}",
            summary=(
                f"tier={gate_decision.tier}({gate_decision.reason}), diff={diff_res.diff_score:.3f}, "
                f"keyframe={diff_res.is_keyframe}, static={diff_res.is_static}, ocr={ocr_res.engine}, ax={ax_snap.available}"
            ),
            duration_ms=elapsed_ms,
            payload={
                "session_id": session_id,
                "event_id": event.event_id,
                "active_sec": round(frame.active_sec, 2),
                "capture_mode": capture_mode,
                "diff": diff_res.to_dict(),
                "visual_gate": gate_decision.to_dict(),
                "ocr_engine": ocr_res.engine,
                "ax_available": ax_snap.available,
                "pet_state": pet_state.value,
            },
        )
        return event, diff_res, pet_state

    def run_pipeline(
        self,
        session_id: str,
        events: list[FrameEvent] | None = None,
        *,
        strategy: str = "auto",
        goal_title: str = "",
        capture_mode: str = "pixel_only",
    ) -> HarnessResult:
        """Execute full Privacy -> Graph -> CognitiveGap -> SemanticDiff -> Strategy pipeline."""
        pipeline_t0 = time.perf_counter()
        raw_events = (
            list(events)
            if events is not None
            else list(self._session_events.get(session_id, []))
        )
        stage_traces: list[TraceSpan] = []

        # 1. PrivacyGate (pre-ingestion redaction before any graph/LLM call)
        t0 = time.perf_counter()
        clean_events, receipt = self.privacy_gate.filter_events(session_id, raw_events)
        self.store.save_redaction_receipt(receipt)
        stage_traces.append(
            self._emit_trace(
                session_id=session_id,
                kind="PRIVACY",
                title="隐私门控预清洗",
                summary=(
                    f"保留 {len(clean_events)}/{len(raw_events)} 帧，"
                    f"硬删除 {receipt.redacted_frames} 帧（{receipt.deleted_bytes} bytes）"
                ),
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                payload={"session_id": session_id, "receipt": receipt.to_dict()},
            )
        )

        # 2. Insight 1: WorkspaceGraphCompiler
        t0 = time.perf_counter()
        graph = self.graph_compiler.compile(session_id, clean_events)
        self._session_graphs[session_id] = graph
        stage_traces.append(
            self._emit_trace(
                session_id=session_id,
                kind="GRAPH",
                title="工作语义图编译 (Insight 1)",
                summary=(
                    f"编译 {len(graph.nodes)} 个节点、{len(graph.edges)} 条跨应用因果边、"
                    f"{len(graph.static_spans)} 段静态 UNKNOWN 区间"
                ),
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                payload={
                    "session_id": session_id,
                    "node_count": len(graph.nodes),
                    "edge_count": len(graph.edges),
                    "static_spans": len(graph.static_spans),
                    "top_nodes": [
                        {"label": n.label, "app": n.app_hint, "salience": round(n.salience_score, 2)}
                        for n in graph.top_nodes(4)
                    ],
                },
            )
        )

        # 3. Insight 2a: CognitiveGapFilter
        t0 = time.perf_counter()
        ranked_nodes = self.cognitive_gap.filter_graph(graph)
        stage_traces.append(
            self._emit_trace(
                session_id=session_id,
                kind="COGNITIVE_GAP",
                title="个人认知缺口过滤 (Insight 2a)",
                summary=f"从 {len(graph.nodes)} 个节点中筛选出 {len(ranked_nodes)} 个高认知缺口节点",
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                payload={
                    "session_id": session_id,
                    "ranked": [
                        {
                            "label": n.label,
                            "novelty": round(g.novelty_score, 3),
                            "struggle": round(g.struggle_score, 3),
                            "composite": round(g.composite_score, 3),
                            "suppressed": g.suppressed_concepts,
                        }
                        for n, g in ranked_nodes
                    ],
                },
            )
        )

        # Resolve strategy and load cross-session preference rules (Insight 3)
        resolved_strategy = self.strategy_registry.resolve_strategy_name(
            strategy, graph, goal_title
        )
        pref_rules = [
            r.rule_text
            for r in self.daily_kb.list_preference_rules(scope=resolved_strategy)
        ]

        # 4. Insight 2b: SemanticDiffBuilder
        t0 = time.perf_counter()
        capsules = self.semantic_diff.build_capsules(
            session_id=session_id,
            graph=graph,
            ranked_nodes=ranked_nodes,
            strategy=resolved_strategy,
            preference_rules=pref_rules,
            goal_title=goal_title,
        )
        stage_traces.append(
            self._emit_trace(
                session_id=session_id,
                kind="DIFF",
                title="桌面 Semantic Diff 胶囊生成 (Insight 2b)",
                summary=f"压缩生成 {len(capsules)} 条三层认知胶囊（OBS/INF/CONF + UNKNOWN）",
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                payload={
                    "session_id": session_id,
                    "strategy": resolved_strategy,
                    "capsule_ids": [c.capsule_id for c in capsules],
                },
            )
        )

        # 5. StrategyEngine + CompanionCueStrategy
        t0 = time.perf_counter()
        strat_ctx = StrategyContext(
            session_id=session_id,
            graph=graph,
            ranked_nodes=ranked_nodes,
            capsules=capsules,
            goal_title=goal_title,
            preference_rules=pref_rules,
        )
        strategy_output = self.strategy_registry.run(resolved_strategy, strat_ctx)
        cue_ctx = StrategyContext(
            session_id=session_id,
            graph=graph,
            ranked_nodes=ranked_nodes,
            capsules=strategy_output.capsules,
            goal_title=goal_title,
            preference_rules=pref_rules,
        )
        cue_output = self.companion_cue.execute(cue_ctx)

        existing_drafts = {
            (c.strategy, c.title.strip().lower()): c.capsule_id
            for c in self.store.list_capsules(session_id=session_id)
            if c.status == "draft"
        }
        for cap in strategy_output.capsules:
            if cap.status == "draft":
                dedup_key = (cap.strategy, cap.title.strip().lower())
                if dedup_key in existing_drafts:
                    cap.capsule_id = existing_drafts[dedup_key]
                else:
                    existing_drafts[dedup_key] = cap.capsule_id
            self.store.save_capsule(cap)

        stage_traces.append(
            self._emit_trace(
                session_id=session_id,
                kind="STRATEGY",
                title=f"策略执行 [{resolved_strategy}]",
                summary=f"{strategy_output.summary} | 桌宠状态={cue_output.pet_state}",
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                payload={
                    "session_id": session_id,
                    "strategy": resolved_strategy,
                    "pet_state": cue_output.pet_state,
                    "cue_text": cue_output.cue_text,
                    "metadata": strategy_output.metadata,
                },
            )
        )

        total_ms = (time.perf_counter() - pipeline_t0) * 1000.0
        metadata = ReasoningMetadata(
            model=self.llm_gateway.config.model,
            mode=capture_mode,
            offline_fallback=not self.llm_gateway.is_online,
            latency_ms=total_ms,
            input_events=len(raw_events),
            output_capsules=len(strategy_output.capsules),
            redacted_frames=receipt.redacted_frames,
            unknown_spans_count=len(graph.static_spans),
        )
        return HarnessResult(
            session_id=session_id,
            graph=graph,
            ranked_nodes=ranked_nodes,
            capsules=strategy_output.capsules,
            strategy_output=strategy_output,
            cue_output=cue_output,
            redaction_receipt=receipt,
            metadata=metadata,
            traces=stage_traces,
        )

    def confirm_capsule(
        self,
        capsule_id: str,
        *,
        action: str = "confirm",
        confirmed_stop_point: str | None = None,
        next_step: str | None = None,
        edited_title: str | None = None,
        preference_note: str | None = None,
    ) -> ThreeTierCapsule | None:
        """Apply user confirm/edit/delete feedback to a capsule and update online weights."""
        t0 = time.perf_counter()
        cap = self.store.get_capsule(capsule_id)
        if cap is None:
            return None

        norm_action = action.strip().lower()
        if edited_title:
            cap.title = edited_title.strip()
        if confirmed_stop_point is not None:
            cap.confirmed_stop_point = confirmed_stop_point.strip()
        elif norm_action == "confirm" and not cap.confirmed_stop_point:
            cap.confirmed_stop_point = cap.inferred_draft or cap.title
        if next_step is not None:
            cap.next_step = next_step.strip()

        if norm_action == "delete":
            self._forget_capsule_learning(cap)
            cap.status = "deleted"
            cap.observed_facts = []
            cap.evidence_slices = []
            cap.inferred_draft = ""
            cap.confirmed_stop_point = ""
            cap.next_step = ""
            self.store.delete_capsule(cap.capsule_id)
            self.store.delete_traces_for_capsules([cap.capsule_id])
        elif norm_action == "edit":
            cap.status = "edited"
            self.store.save_capsule(cap)
        else:
            cap.status = "confirmed"
            self.store.save_capsule(cap)

        updated_entries = [] if norm_action == "delete" else self.cognitive_gap.record_feedback(
            cap.concepts,
            action=norm_action,
            edited_text=f"{cap.confirmed_stop_point} {cap.next_step}",
        )
        for entry in updated_entries:
            self.store.save_knowledge_entry(entry, capsule_id=cap.capsule_id)

        created_rule = None
        if norm_action != "delete" and preference_note and preference_note.strip():
            created_rule = self.daily_kb.learn_from_capsule_edit(
                "global", preference_note, capsule_id=cap.capsule_id
            )

        self._emit_trace(
            session_id=cap.session_id,
            kind="DAILY_KB",
            title=f"胶囊反馈 [{norm_action}]",
            summary=(
                f"更新胶囊 {cap.capsule_id} -> {cap.status}，"
                f"在线更新 {len(updated_entries)} 条认知权重"
                + ("，新增跨天偏好规则" if created_rule else "")
            ),
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            payload={
                "session_id": cap.session_id,
                "capsule_id": cap.capsule_id,
                "action": norm_action,
                "updated_concepts": [e.concept for e in updated_entries],
                "preference_rule": created_rule.to_dict() if created_rule else None,
            },
        )
        return cap

    def _forget_capsule_learning(self, capsule: ThreeTierCapsule) -> None:
        concepts = set(capsule.concepts)
        concepts.update(extract_concepts(f"{capsule.confirmed_stop_point} {capsule.next_step}", limit=6))
        self.cognitive_gap.forget(self.store.forget_concepts(concepts, [capsule.capsule_id]))

    def redact_session_segment(
        self,
        session_id: str,
        start_sec: float,
        end_sec: float,
        *,
        reason: str = "user_requested_range_delete",
        invalidate_derived: bool = False,
    ) -> RedactionReceipt:
        """Hard-delete buffered events in ``[start_sec, end_sec]`` and persist a receipt."""
        t0 = time.perf_counter()
        with self._vision_lock:
            self._vision_epoch += 1
        events = self._session_events.get(session_id, [])
        kept, receipt = self.privacy_gate.redact_range(
            session_id, events, start_sec, end_sec, reason=reason
        )
        self._session_events[session_id] = kept
        self.store.save_redaction_receipt(receipt)

        # Hard-delete any already-generated capsules whose evidence slices fall in [start_sec, end_sec]
        purged_capsule_ids: list[str] = []
        for cap in self.store.list_capsules(session_id=session_id):
            # Notes may summarize OCR beyond the retained evidence slices.
            # For a partially retained session, conservatively discard derived notes.
            in_range = invalidate_derived or bool(receipt.redacted_frames) or any(
                start_sec <= sl.active_sec <= end_sec for sl in cap.evidence_slices
            ) or not cap.evidence_slices
            if in_range:
                self._forget_capsule_learning(cap)
                self.store.delete_capsule(cap.capsule_id)
                purged_capsule_ids.append(cap.capsule_id)
        self.frame_diff.reset()
        self.visual_gate.reset()
        self.store.delete_session_traces(session_id)
        self._traces = [trace for trace in self._traces if trace.payload.get("session_id") != session_id]
        # Drop cached in-memory graph so redacted frames/nodes cannot leak into chat/resumption
        self._session_graphs.pop(session_id, None)

        self._emit_trace(
            session_id=session_id,
            kind="PRIVACY",
            title="隐私片段硬删除",
            summary=(
                f"删除区间 [{start_sec:.0f}s, {end_sec:.0f}s]："
                f"{receipt.redacted_frames} 帧，{len(purged_capsule_ids)} 条关联胶囊，{receipt.deleted_bytes} bytes"
            ),
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            payload={
                "session_id": session_id,
                "receipt": receipt.to_dict(),
                "purged_capsule_ids": purged_capsule_ids,
            },
        )
        return receipt

    def chat(
        self,
        session_id: str,
        user_message: str,
        *,
        goal_title: str = "",
        context_assembler: ContextAssembler | None = None,
        static_prefix: str = "",
        chat_turns: list[dict] | None = None,
        memory_context: str = "",
        experiment_condition: str = "goal_and_materials",
        whitelisted_materials: list[dict[str, Any]] | None = None,
        timeline_evidence: list[dict[str, Any]] | None = None,
        personal_knowledge: list[dict[str, Any]] | None = None,
        prompt_version: str = "v2.0-whitelist",
    ) -> dict[str, Any]:
        """Grounded companion chat supporting A/B conditions ('goal_and_materials' vs 'screen_only')."""
        t0 = time.perf_counter()
        safe_message = self.privacy_gate.redact_text(user_message)
        cond = (experiment_condition or "goal_and_materials").strip().lower()
        if cond not in {"goal_and_materials", "screen_only"}:
            cond = "goal_and_materials"

        current_events = self._session_events.get(session_id, [])
        selected_frames: list[dict[str, Any]] = []
        current_screen: dict[str, Any] = {}
        if current_events:
            latest = current_events[-1]
            visible_text = latest.readable_text()
            for candidate in reversed(current_events[-12:]):
                if (candidate.app_hint, candidate.window_title) != (latest.app_hint, latest.window_title):
                    break
                if candidate.ocr_text:
                    visible_text = candidate.readable_text()
                    break
            current_screen = {
                "app": latest.app_hint,
                "window": latest.window_title,
                "is_static": latest.is_static,
                "text": visible_text[:1200],
            }
            selected_frames.append({
                "event_id": latest.event_id,
                "clock": datetime.fromtimestamp(latest.timestamp_ms / 1000.0).strftime("%H:%M:%S"),
                "app": latest.app_hint,
                "diff_score": round(latest.diff_score, 4),
                "reason": "latest_screen",
            })

        used_materials: list[dict[str, Any]] = []
        used_knowledge: list[dict[str, Any]] = []
        capsules: list[ThreeTierCapsule] = []

        if cond == "screen_only":
            # Baseline condition: current screen + recent Q&A only (no goal, no whitelist, no saved knowledge)
            ctx: dict[str, Any] = {
                "user_message": safe_message,
                "experiment_condition": "screen_only",
                "current_screen": current_screen,
                "instruction": "仅根据当前可见屏幕信息回答用户问题，给出下一步可执行建议；不要推断静止画面下的思维状态。",
            }
            effective_memory = ""
        else:
            graph = (
                self.graph_compiler.compile(session_id, current_events[-12:])
                if current_events
                else self._session_graphs.get(session_id)
            )
            capsules = [
                c
                for c in self.store.list_capsules(session_id=session_id)
                if c.status != "deleted"
            ]
            prefs = [r.rule_text for r in self.daily_kb.list_preference_rules()]
            ctx = self.companion_cue.build_stuck_chat_context(
                user_message=safe_message,
                graph=graph,
                capsules=capsules,
                goal_title=goal_title,
                preference_rules=prefs,
            )
            ctx["experiment_condition"] = "goal_and_materials"
            if current_screen:
                ctx["current_screen"] = current_screen
            if whitelisted_materials:
                used_materials = [
                    {
                        "label": m.get("label", ""),
                        "kind": m.get("kind", ""),
                        "url": m.get("url", ""),
                        "app_name": m.get("app_name", ""),
                    }
                    for m in whitelisted_materials[:12]
                ]
                ctx["whitelisted_materials"] = used_materials
            if timeline_evidence:
                ctx["recent_timeline"] = timeline_evidence[-8:]
                for ev in timeline_evidence[-5:]:
                    selected_frames.append({
                        "event_id": ev.get("event_id", ""),
                        "clock": ev.get("clock", ""),
                        "app": ev.get("app_hint", ""),
                        "diff_score": ev.get("diff_score", 0.0),
                        "reason": ev.get("selection_reason", "keyframe"),
                    })
            if personal_knowledge:
                used_knowledge = [
                    {
                        "title": k.get("title", ""),
                        "method": k.get("method_text", ""),
                        "condition": k.get("condition_text", ""),
                        "source": k.get("source_ref", ""),
                    }
                    for k in personal_knowledge[:4]
                ]
                ctx["personal_knowledge"] = used_knowledge
            effective_memory = memory_context

        usage = None
        if context_assembler is not None:
            screen = {key: value for key, value in ctx.items() if key != "user_message"}
            system, user, usage = context_assembler.assemble(
                static_prefix=static_prefix,
                screen_context=json.dumps(screen, ensure_ascii=False),
                chat_turns=chat_turns,
                memory_context=effective_memory,
                user_query=context_assembler.budget.trim_text(safe_message, 900),
            )
            reply = self.llm_gateway.answer_stuck_chat(ctx, prompt=(system, user))
        else:
            reply = self.llm_gateway.answer_stuck_chat(ctx)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        self._emit_trace(
            session_id=session_id,
            kind="CHAT",
            title=f"陪伴对话 [{cond}]",
            summary=f"条件={cond} | 材料={len(used_materials)} | 知识={len(used_knowledge)} | 画面={len(selected_frames)}",
            duration_ms=elapsed_ms,
            payload={
                "session_id": session_id,
                "experiment_condition": cond,
                "prompt_version": prompt_version,
                "capsule_context_count": len(capsules),
                "materials_count": len(used_materials),
                "knowledge_count": len(used_knowledge),
                "context_usage": usage.to_dict() if usage else {},
                "offline_fallback": not self.llm_gateway.is_online,
            },
        )
        return {
            "session_id": session_id,
            "user_message": safe_message,
            "reply": reply,
            "experiment_condition": cond,
            "prompt_version": prompt_version,
            "context_capsules": [c.capsule_id for c in capsules[:4]],
            "used_materials": used_materials,
            "used_knowledge": used_knowledge,
            "selected_frames": selected_frames,
            "latency_ms": round(elapsed_ms, 2),
        }

    def build_daily_report(
        self,
        *,
        date_str: str | None = None,
        total_active_min: float | None = None,
    ) -> DailyReport:
        """Generate the daily companion report and emit a DAILY_KB trace."""
        t0 = time.perf_counter()
        report = self.daily_kb.generate_daily_report(
            date_str=date_str,
            total_active_min=total_active_min,
        )
        self._emit_trace(
            session_id="daily",
            kind="DAILY_KB",
            title=f"生成一日陪伴日报 ({report.date_str})",
            summary=(
                f"有效时长 {report.total_active_min:.1f} 分钟，"
                f"已确认胶囊 {report.capsules_confirmed} 条"
            ),
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            payload={
                "session_id": "daily",
                "date_str": report.date_str,
                "goals_count": len(report.goals),
                "capsules_confirmed": report.capsules_confirmed,
            },
        )
        return report

    def _emit_trace(
        self,
        *,
        session_id: str,
        kind: str,
        title: str,
        summary: str,
        duration_ms: float,
        payload: dict[str, Any],
    ) -> TraceSpan:
        now = time.time()
        clock = datetime.fromtimestamp(now).strftime("%H:%M:%S")
        span = TraceSpan(
            span_id=f"tr_{uuid.uuid4().hex[:10]}",
            ts=now,
            clock=clock,
            kind=kind,
            title=title,
            summary=summary,
            duration_ms=duration_ms,
            payload=payload,
        )
        self._traces.append(span)
        if len(self._traces) > 500:
            self._traces = self._traces[-500:]
        self.store.save_trace(
            span_id=span.span_id,
            session_id=session_id,
            ts=span.ts,
            clock=span.clock,
            kind=span.kind,
            title=span.title,
            summary=span.summary,
            duration_ms=span.duration_ms,
            payload=span.payload,
        )
        if self._on_trace is not None:
            try:
                self._on_trace(span)
            except Exception:
                pass
        return span
