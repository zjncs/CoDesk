"""Core data models enforcing three-tier epistemic separation (OBS / INF / CONF + UNKNOWN)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

EpistemicTier = Literal["OBS", "INF", "CONF", "UNKNOWN"]
SensingMode = Literal["pixel_only", "pixel_plus_ax"]
ScenarioMode = Literal["study_notes", "work_stoppoint"]


@dataclass
class BBox:
    """Pixel bounding box (x, y, w, h) in source frame coordinates."""

    x: int
    y: int
    w: int
    h: int

    def to_tuple(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.x + self.w, self.y + self.h)

    def to_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h}


@dataclass
class OCRBlock:
    """Single OCR text region with bounding box and confidence."""

    text: str
    bbox: BBox
    confidence: float = 1.0


@dataclass
class ScreenFrame:
    """One captured desktop frame with aligned session timestamps (no future info)."""

    frame_id: str
    ts_wall: float
    active_sec: float
    image_path: str
    width: int
    height: int
    diff_ratio: float = 0.0
    changed_boxes: list[BBox] = field(default_factory=list)
    is_static_unknown: bool = False
    ocr_blocks: list[OCRBlock] = field(default_factory=list)
    ocr_text: str = ""
    # Opt-in AXUIElement metadata (always None in strict pixel_only mode)
    ax_app_name: str | None = None
    ax_window_title: str | None = None
    redacted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "frame_id": self.frame_id,
            "ts_wall": round(self.ts_wall, 3),
            "active_sec": round(self.active_sec, 2),
            "image_path": self.image_path,
            "width": self.width,
            "height": self.height,
            "diff_ratio": round(self.diff_ratio, 4),
            "changed_boxes": [b.to_dict() for b in self.changed_boxes],
            "is_static_unknown": self.is_static_unknown,
            "ocr_text": self.ocr_text,
            "ax_app_name": self.ax_app_name,
            "ax_window_title": self.ax_window_title,
            "redacted": self.redacted,
        }


@dataclass
class GraphNode:
    """A clustered screen/context entity in the Workspace Graph (Stage 1)."""

    node_id: str
    signature: str
    label: str
    key_terms: list[str]
    sample_text: str
    first_seen_sec: float
    last_seen_sec: float
    dwell_sec: float = 0.0
    visit_count: int = 1
    local_change_sum: float = 0.0
    salience_score: float = 0.0
    cognitive_gap_score: float = 0.0
    final_priority: float = 0.0
    is_unknown: bool = False
    best_frame_id: str = ""
    best_frame_path: str = ""
    focus_bbox: BBox | None = None
    frame_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "label": self.label,
            "key_terms": self.key_terms,
            "sample_text": self.sample_text[:280],
            "first_seen_sec": round(self.first_seen_sec, 1),
            "last_seen_sec": round(self.last_seen_sec, 1),
            "dwell_sec": round(self.dwell_sec, 1),
            "visit_count": self.visit_count,
            "local_change_sum": round(self.local_change_sum, 3),
            "salience_score": round(self.salience_score, 3),
            "cognitive_gap_score": round(self.cognitive_gap_score, 3),
            "final_priority": round(self.final_priority, 3),
            "is_unknown": self.is_unknown,
            "best_frame_id": self.best_frame_id,
            "focus_bbox": self.focus_bbox.to_dict() if self.focus_bbox else None,
        }


@dataclass
class GraphEdge:
    """Directed transition/causal edge between two Workspace Graph nodes."""

    src_id: str
    dst_id: str
    count: int = 1
    relation: str = "switch"  # switch | cross_reference | return_verify
    avg_gap_sec: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DiffCapsule:
    """Stage 3 Semantic Git Diff Capsule with strict 3-tier epistemic separation."""

    capsule_id: str
    title: str
    # Tier 1: OBS — directly observed screen evidence
    obs_timestamps: list[str]
    obs_dwell_sec: float
    obs_revisits: int
    obs_causal_path: list[str]
    obs_snippet: str
    obs_slice_path: str | None = None
    # Tier 2: INF — tentative model draft (never claimed as ground truth)
    inf_summary: str = ""
    inf_why_salient: str = ""
    is_unknown: bool = False
    # Tier 3: CONF — user-confirmed fact / editable stop-point / next step
    conf_status: Literal["pending", "confirmed", "edited", "rejected"] = "pending"
    conf_text: str | None = None
    conf_next_step: str | None = None
    key_terms: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DeletionReceipt:
    """Auditable record that raw frames were hard-deleted after confirmation/abort."""

    session_id: str
    deleted_at: float
    deleted_frame_count: int
    deleted_bytes: int
    kept_slice_count: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
