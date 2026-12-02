"""Three-tier epistemic grounding data structures (OBS / INF / CONF / UNKNOWN)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import re
import time
from typing import Any


class EpistemicTier(str, Enum):
    """Strict four-state epistemic classification for desktop evidence."""

    OBS = "OBS"          # Directly observed on screen pixels / OCR / AX
    INF = "INF"          # Model-inferred tentative draft requiring confirmation
    CONF = "CONF"        # Explicitly confirmed or edited by the user
    UNKNOWN = "UNKNOWN"  # Static screen, off-screen, or insufficient evidence


FORBIDDEN_FOCUS_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(专注度|非常专注|高度专注|不够专注|分心|走神|摸鱼|开小差|注意力不集中)"),
    re.compile(r"\b(focused|distracted|inattentive|procrastinat\w*|slacking|off-task|on-task)\b", re.IGNORECASE),
)


def sanitize_no_focus_inference(text: str) -> str:
    """Enforce the zero-focus-inference invariant by neutralizing focus/distraction judgments."""
    if not text:
        return ""
    cleaned = text
    for pat in FORBIDDEN_FOCUS_PATTERNS:
        cleaned = pat.sub("[状态未知/UNKNOWN]", cleaned)
    return cleaned


@dataclass(slots=True)
class EvidenceSlice:
    """A visual/textual evidence slice cropped from a salient desktop frame."""

    slice_id: str
    timestamp_ms: int
    active_sec: float
    caption: str
    bbox: tuple[int, int, int, int] | None = None
    ocr_excerpt: str = ""
    image_b64: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "slice_id": self.slice_id,
            "timestamp_ms": self.timestamp_ms,
            "active_sec": round(self.active_sec, 3),
            "caption": self.caption,
            "bbox": list(self.bbox) if self.bbox is not None else None,
            "ocr_excerpt": self.ocr_excerpt,
            "image_b64": self.image_b64,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EvidenceSlice:
        raw_bbox = data.get("bbox")
        bbox = (
            (int(raw_bbox[0]), int(raw_bbox[1]), int(raw_bbox[2]), int(raw_bbox[3]))
            if isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) == 4
            else None
        )
        return cls(
            slice_id=str(data.get("slice_id", "")),
            timestamp_ms=int(data.get("timestamp_ms", 0)),
            active_sec=float(data.get("active_sec", 0.0)),
            caption=str(data.get("caption", "")),
            bbox=bbox,
            ocr_excerpt=str(data.get("ocr_excerpt", "")),
            image_b64=str(data.get("image_b64", "")),
        )


@dataclass(slots=True)
class GroundingItem:
    """An epistemically tagged statement linked to its supporting evidence slices."""

    tier: EpistemicTier
    statement: str
    confidence: float = 1.0
    evidence_ids: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if isinstance(self.tier, str):
            self.tier = EpistemicTier(self.tier)
        self.statement = sanitize_no_focus_inference(self.statement)
        self.confidence = max(0.0, min(1.0, float(self.confidence)))

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier.value,
            "statement": self.statement,
            "confidence": round(self.confidence, 3),
            "evidence_ids": list(self.evidence_ids),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GroundingItem:
        return cls(
            tier=EpistemicTier(str(data.get("tier", EpistemicTier.OBS.value))),
            statement=str(data.get("statement", "")),
            confidence=float(data.get("confidence", 1.0)),
            evidence_ids=[str(x) for x in data.get("evidence_ids", [])],
        )


@dataclass(slots=True)
class ThreeTierCapsule:
    """Compact semantic-diff capsule strictly separating OBS, INF, CONF, and UNKNOWN."""

    capsule_id: str
    session_id: str
    strategy: str
    title: str
    observed_facts: list[GroundingItem] = field(default_factory=list)
    inferred_draft: str = ""
    confirmed_stop_point: str = ""
    next_step: str = ""
    unknown_spans: list[dict[str, Any]] = field(default_factory=list)
    salience_score: float = 0.0
    status: str = "draft"  # draft | confirmed | edited | deleted
    created_at: float = field(default_factory=time.time)
    causal_path: list[str] = field(default_factory=list)
    evidence_slices: list[EvidenceSlice] = field(default_factory=list)
    concepts: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.title = sanitize_no_focus_inference(self.title)
        self.inferred_draft = sanitize_no_focus_inference(self.inferred_draft)
        self.confirmed_stop_point = sanitize_no_focus_inference(self.confirmed_stop_point)
        self.next_step = sanitize_no_focus_inference(self.next_step)

    def grounding_items(self) -> list[GroundingItem]:
        """Return all epistemic items across OBS, INF, CONF, and UNKNOWN tiers."""
        items = list(self.observed_facts)
        ev_ids = [s.slice_id for s in self.evidence_slices]
        if self.inferred_draft:
            items.append(
                GroundingItem(
                    tier=EpistemicTier.INF,
                    statement=self.inferred_draft,
                    confidence=0.72,
                    evidence_ids=ev_ids,
                )
            )
        if self.confirmed_stop_point:
            items.append(
                GroundingItem(
                    tier=EpistemicTier.CONF,
                    statement=self.confirmed_stop_point,
                    confidence=1.0,
                    evidence_ids=ev_ids,
                )
            )
        for span in self.unknown_spans:
            items.append(
                GroundingItem(
                    tier=EpistemicTier.UNKNOWN,
                    statement=str(
                        span.get(
                            "summary",
                            f"静态/证据不足区间 {span.get('start_sec', 0)}s-{span.get('end_sec', 0)}s (UNKNOWN)",
                        )
                    ),
                    confidence=1.0,
                    evidence_ids=[],
                )
            )
        return items

    def to_dict(self) -> dict[str, Any]:
        return {
            "capsule_id": self.capsule_id,
            "session_id": self.session_id,
            "strategy": self.strategy,
            "title": self.title,
            "observed_facts": [item.to_dict() for item in self.observed_facts],
            "inferred_draft": self.inferred_draft,
            "confirmed_stop_point": self.confirmed_stop_point,
            "next_step": self.next_step,
            "unknown_spans": list(self.unknown_spans),
            "salience_score": round(float(self.salience_score), 4),
            "status": self.status,
            "created_at": self.created_at,
            "causal_path": list(self.causal_path),
            "evidence_slices": [s.to_dict() for s in self.evidence_slices],
            "concepts": list(self.concepts),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ThreeTierCapsule:
        return cls(
            capsule_id=str(data.get("capsule_id", "")),
            session_id=str(data.get("session_id", "")),
            strategy=str(data.get("strategy", "work_stoppoint")),
            title=str(data.get("title", "")),
            observed_facts=[
                GroundingItem.from_dict(x) for x in data.get("observed_facts", [])
            ],
            inferred_draft=str(data.get("inferred_draft", "")),
            confirmed_stop_point=str(data.get("confirmed_stop_point", "")),
            next_step=str(data.get("next_step", "")),
            unknown_spans=list(data.get("unknown_spans", [])),
            salience_score=float(data.get("salience_score", 0.0)),
            status=str(data.get("status", "draft")),
            created_at=float(data.get("created_at", time.time())),
            causal_path=[str(x) for x in data.get("causal_path", [])],
            evidence_slices=[
                EvidenceSlice.from_dict(s) for s in data.get("evidence_slices", [])
            ],
            concepts=[str(c) for c in data.get("concepts", [])],
        )
