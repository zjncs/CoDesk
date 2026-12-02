"""Insight 1: Implicit-salience cross-app WorkspaceGraphCompiler."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import math
import re
from typing import Any

from codesk.core.grounding import EvidenceSlice

_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_+#.-]{2,}|[\u4e00-\u9fff]{2,8}")
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "into", "your",
        "have", "are", "was", "not", "but", "can", "all", "page", "file",
        "window", "screen", "view", "edit", "help", "untitled",
        "我们", "你们", "他们", "这个", "那个", "进行", "可以", "一个", "需要",
    }
)


def extract_concepts(text: str, *, limit: int = 8) -> list[str]:
    """Extract normalized key concepts/terms from OCR/title text."""
    if not text:
        return []
    seen: list[str] = []
    seen_lower: set[str] = set()
    for match in _TOKEN_RE.findall(text):
        token = match.strip("._- ")
        lower = token.lower()
        if len(lower) < 2 or lower in _STOPWORDS or lower in seen_lower:
            continue
        seen_lower.add(lower)
        seen.append(token)
        if len(seen) >= limit:
            break
    return seen


@dataclass(slots=True)
class FrameEvent:
    """Normalized multimodal desktop observation event entering the graph compiler."""

    event_id: str
    timestamp_ms: int
    active_sec: float
    app_hint: str = "Desktop"
    window_title: str = ""
    ocr_text: str = ""
    diff_score: float = 0.0
    is_keyframe: bool = True
    is_static: bool = False
    changed_bbox: tuple[int, int, int, int] | None = None
    image_b64: str = ""
    ax_summary: str = ""

    def combined_text(self) -> str:
        parts = [self.window_title.strip(), self.ocr_text.strip(), self.ax_summary.strip()]
        return "\n".join(p for p in parts if p)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "timestamp_ms": self.timestamp_ms,
            "active_sec": round(self.active_sec, 3),
            "app_hint": self.app_hint,
            "window_title": self.window_title,
            "ocr_text": self.ocr_text,
            "diff_score": round(self.diff_score, 4),
            "is_keyframe": self.is_keyframe,
            "is_static": self.is_static,
            "changed_bbox": list(self.changed_bbox) if self.changed_bbox else None,
            "has_image": bool(self.image_b64),
            "ax_summary": self.ax_summary,
        }


@dataclass(slots=True)
class GraphNode:
    """A workspace semantic node aggregated across visits, dwell, and visual changes."""

    node_id: str
    label: str
    app_hint: str
    text_digest: str
    dwell_sec: float
    change_density: float
    revisit_count: int
    salience_score: float
    evidence_slices: list[EvidenceSlice] = field(default_factory=list)
    first_seen_sec: float = 0.0
    last_seen_sec: float = 0.0
    concepts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "label": self.label,
            "app_hint": self.app_hint,
            "text_digest": self.text_digest,
            "dwell_sec": round(self.dwell_sec, 3),
            "change_density": round(self.change_density, 4),
            "revisit_count": self.revisit_count,
            "salience_score": round(self.salience_score, 4),
            "evidence_slices": [s.to_dict() for s in self.evidence_slices],
            "first_seen_sec": round(self.first_seen_sec, 3),
            "last_seen_sec": round(self.last_seen_sec, 3),
            "concepts": list(self.concepts),
        }


@dataclass(slots=True)
class CausalEdge:
    """Directed temporal-proximity edge linking cross-app or cross-context transitions."""

    source_id: str
    target_id: str
    relation: str
    weight: float
    count: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "target_id": self.target_id,
            "relation": self.relation,
            "weight": round(self.weight, 4),
            "count": self.count,
        }


@dataclass(slots=True)
class WorkspaceGraph:
    """Directed cross-app semantic graph compiled from a desktop session."""

    session_id: str
    nodes: list[GraphNode] = field(default_factory=list)
    edges: list[CausalEdge] = field(default_factory=list)
    static_spans: list[dict[str, Any]] = field(default_factory=list)
    total_active_sec: float = 0.0

    def get_node(self, node_id: str) -> GraphNode | None:
        for node in self.nodes:
            if node.node_id == node_id:
                return node
        return None

    def top_nodes(self, k: int = 5) -> list[GraphNode]:
        return sorted(self.nodes, key=lambda n: n.salience_score, reverse=True)[:k]

    def causal_path_for(self, node_id: str) -> list[str]:
        """Return a readable causal breadcrumb leading into/out of ``node_id``."""
        node_map = {n.node_id: n for n in self.nodes}
        incoming = [e for e in self.edges if e.target_id == node_id]
        outgoing = [e for e in self.edges if e.source_id == node_id]
        path: list[str] = []
        if incoming:
            best_in = max(incoming, key=lambda e: e.weight)
            src = node_map.get(best_in.source_id)
            if src:
                path.append(f"{src.app_hint}: {src.label}")
        cur = node_map.get(node_id)
        if cur:
            path.append(f"{cur.app_hint}: {cur.label}")
        if outgoing:
            best_out = max(outgoing, key=lambda e: e.weight)
            dst = node_map.get(best_out.target_id)
            if dst and f"{dst.app_hint}: {dst.label}" not in path:
                path.append(f"{dst.app_hint}: {dst.label}")
        return path

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "nodes": [n.to_dict() for n in self.nodes],
            "edges": [e.to_dict() for e in self.edges],
            "static_spans": list(self.static_spans),
            "total_active_sec": round(self.total_active_sec, 3),
        }


class WorkspaceGraphCompiler:
    """Compiles desktop frame/text events into a salience-weighted cross-app graph.

    Salience formula:
        ``dwell_sec * (1 + change_density) * (1 + log1p(revisit_count))``
    """

    def __init__(
        self,
        temporal_window_sec: float = 90.0,
        default_frame_step_sec: float = 5.0,
        max_slices_per_node: int = 4,
    ) -> None:
        self.temporal_window_sec = float(temporal_window_sec)
        self.default_frame_step_sec = float(default_frame_step_sec)
        self.max_slices_per_node = int(max_slices_per_node)

    def compile(self, session_id: str, events: list[FrameEvent]) -> WorkspaceGraph:
        """Compile chronologically ordered ``events`` into a ``WorkspaceGraph``."""
        if not events:
            return WorkspaceGraph(session_id=session_id)

        ordered = sorted(events, key=lambda e: (e.active_sec, e.timestamp_ms))
        static_spans = self._collect_static_spans(ordered)

        accumulators: dict[str, dict[str, Any]] = {}
        edge_map: dict[tuple[str, str], CausalEdge] = {}
        last_active_node_id: str | None = None
        last_active_sec: float | None = None

        for idx, ev in enumerate(ordered):
            if ev.is_static:
                continue

            next_sec = (
                ordered[idx + 1].active_sec
                if idx + 1 < len(ordered)
                else ev.active_sec + self.default_frame_step_sec
            )
            step_dwell = max(1.0, min(self.temporal_window_sec, next_sec - ev.active_sec))
            node_id, label = self._resolve_node_key(ev)

            if node_id not in accumulators:
                accumulators[node_id] = {
                    "node_id": node_id,
                    "label": label,
                    "app_hint": ev.app_hint or "Desktop",
                    "texts": [],
                    "dwell_sec": 0.0,
                    "diff_scores": [],
                    "revisit_count": 0,
                    "evidence_slices": [],
                    "first_seen_sec": ev.active_sec,
                    "last_seen_sec": ev.active_sec,
                }
            acc = accumulators[node_id]
            acc["dwell_sec"] += step_dwell
            acc["diff_scores"].append(max(0.0, float(ev.diff_score)))
            acc["last_seen_sec"] = ev.active_sec
            if ev.ocr_text.strip():
                acc["texts"].append(ev.ocr_text.strip())
            elif ev.window_title.strip():
                acc["texts"].append(ev.window_title.strip())

            if ev.is_keyframe or not acc["evidence_slices"]:
                if len(acc["evidence_slices"]) < self.max_slices_per_node:
                    excerpt = (ev.ocr_text.strip() or ev.window_title.strip())[:240]
                    acc["evidence_slices"].append(
                        EvidenceSlice(
                            slice_id=f"sl_{ev.event_id}",
                            timestamp_ms=ev.timestamp_ms,
                            active_sec=ev.active_sec,
                            caption=f"[{ev.app_hint or 'Desktop'}] {label}",
                            bbox=ev.changed_bbox,
                            ocr_excerpt=excerpt,
                            image_b64=ev.image_b64,
                        )
                    )

            if last_active_node_id is not None and last_active_node_id != node_id:
                # Returning to a previously seen node counts as a revisit.
                if len(acc["diff_scores"]) > 1:
                    acc["revisit_count"] += 1

                delta_t = max(0.0, ev.active_sec - (last_active_sec or ev.active_sec))
                if delta_t <= self.temporal_window_sec:
                    prev_app = accumulators[last_active_node_id]["app_hint"]
                    cur_app = acc["app_hint"]
                    relation = (
                        "cross_app_transfer"
                        if prev_app.lower() != cur_app.lower()
                        else "sequential_transition"
                    )
                    if acc["revisit_count"] > 0 and prev_app.lower() != cur_app.lower():
                        relation = "cross_app_revisit"
                    proximity_weight = 1.0 / (1.0 + delta_t / 30.0)
                    key = (last_active_node_id, node_id)
                    if key not in edge_map:
                        edge_map[key] = CausalEdge(
                            source_id=last_active_node_id,
                            target_id=node_id,
                            relation=relation,
                            weight=proximity_weight,
                            count=1,
                        )
                    else:
                        edge = edge_map[key]
                        edge.count += 1
                        edge.weight += proximity_weight
                        edge.relation = relation

            last_active_node_id = node_id
            last_active_sec = ev.active_sec

        nodes: list[GraphNode] = []
        for acc in accumulators.values():
            diffs: list[float] = acc["diff_scores"]
            change_density = sum(diffs) / float(len(diffs)) if diffs else 0.0
            dwell_sec = float(acc["dwell_sec"])
            revisit_count = int(acc["revisit_count"])
            salience_score = (
                dwell_sec
                * (1.0 + change_density)
                * (1.0 + math.log1p(revisit_count))
            )
            joined_text = "\n".join(dict.fromkeys(acc["texts"]))[:600]
            concepts = extract_concepts(f"{acc['label']} {joined_text}")
            nodes.append(
                GraphNode(
                    node_id=acc["node_id"],
                    label=acc["label"],
                    app_hint=acc["app_hint"],
                    text_digest=joined_text,
                    dwell_sec=dwell_sec,
                    change_density=change_density,
                    revisit_count=revisit_count,
                    salience_score=salience_score,
                    evidence_slices=acc["evidence_slices"],
                    first_seen_sec=acc["first_seen_sec"],
                    last_seen_sec=acc["last_seen_sec"],
                    concepts=concepts,
                )
            )

        nodes.sort(key=lambda n: n.salience_score, reverse=True)
        edges = sorted(edge_map.values(), key=lambda e: e.weight, reverse=True)
        total_active = max(
            0.0,
            ordered[-1].active_sec - ordered[0].active_sec + self.default_frame_step_sec,
        )

        return WorkspaceGraph(
            session_id=session_id,
            nodes=nodes,
            edges=edges,
            static_spans=static_spans,
            total_active_sec=total_active,
        )

    def _resolve_node_key(self, ev: FrameEvent) -> tuple[str, str]:
        app = (ev.app_hint or "Desktop").strip()
        if ev.window_title.strip():
            label = ev.window_title.strip()[:80]
        elif ev.ocr_text.strip():
            first_line = next(
                (ln.strip() for ln in ev.ocr_text.splitlines() if ln.strip()),
                "Screen View",
            )
            label = first_line[:80]
        else:
            label = f"{app} 视图"
        norm = re.sub(r"\s+", " ", f"{app.lower()}::{label.lower()}").strip()
        digest = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:10]
        return f"node_{digest}", label

    def _collect_static_spans(self, ordered: list[FrameEvent]) -> list[dict[str, Any]]:
        spans: list[dict[str, Any]] = []
        span_start: float | None = None
        span_end: float | None = None

        for ev in ordered:
            if ev.is_static:
                if span_start is None:
                    span_start = ev.active_sec
                span_end = ev.active_sec
            else:
                if span_start is not None and span_end is not None:
                    spans.append(
                        {
                            "start_sec": round(span_start, 2),
                            "end_sec": round(span_end, 2),
                            "tier": "UNKNOWN",
                            "reason": "STATIC_SCREEN",
                            "summary": f"屏幕静态区间 {span_start:.0f}s-{span_end:.0f}s (STATIC_SCREEN -> UNKNOWN)",
                        }
                    )
                    span_start = None
                    span_end = None

        if span_start is not None and span_end is not None:
            spans.append(
                {
                    "start_sec": round(span_start, 2),
                    "end_sec": round(span_end, 2),
                    "tier": "UNKNOWN",
                    "reason": "STATIC_SCREEN",
                    "summary": f"屏幕静态区间 {span_start:.0f}s-{span_end:.0f}s (STATIC_SCREEN -> UNKNOWN)",
                }
            )
        return spans
