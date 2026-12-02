"""Insight 2a: Personal CognitiveGapFilter with mastery decay and online feedback."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
import time
from typing import Any

from codesk.core.workspace_graph import GraphNode, WorkspaceGraph, extract_concepts

_STRUGGLE_MARKER_RE = re.compile(
    r"(error|exception|traceback|failed|todo|fixme|proof|theorem|lemma|公式|推导|报错|疑问|为什么|\?)",
    re.IGNORECASE,
)


@dataclass(slots=True)
class KnowledgeEntry:
    """Personal knowledge state for a single concept tracked across sessions."""

    concept: str
    familiarity: float = 0.0  # 0.0 (brand new) .. 1.0 (fully mastered)
    exposure_count: int = 1
    last_seen_ts: float = field(default_factory=time.time)
    user_pinned: bool = False

    def __post_init__(self) -> None:
        self.familiarity = max(0.0, min(1.0, float(self.familiarity)))
        self.exposure_count = max(0, int(self.exposure_count))

    def to_dict(self) -> dict[str, Any]:
        return {
            "concept": self.concept,
            "familiarity": round(self.familiarity, 4),
            "exposure_count": self.exposure_count,
            "last_seen_ts": self.last_seen_ts,
            "user_pinned": self.user_pinned,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> KnowledgeEntry:
        return cls(
            concept=str(data.get("concept", "")),
            familiarity=float(data.get("familiarity", 0.0)),
            exposure_count=int(data.get("exposure_count", 1)),
            last_seen_ts=float(data.get("last_seen_ts", time.time())),
            user_pinned=bool(data.get("user_pinned", False)),
        )


@dataclass(slots=True)
class GapScore:
    """Novelty & cognitive-gap evaluation for a WorkspaceGraph node."""

    node_id: str
    novelty_score: float
    struggle_score: float
    composite_score: float
    matched_concepts: list[str] = field(default_factory=list)
    suppressed_concepts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "novelty_score": round(self.novelty_score, 4),
            "struggle_score": round(self.struggle_score, 4),
            "composite_score": round(self.composite_score, 4),
            "matched_concepts": list(self.matched_concepts),
            "suppressed_concepts": list(self.suppressed_concepts),
        }


class CognitiveGapFilter:
    """Scores workspace nodes for cognitive novelty/gap against personal knowledge.

    - Decays mastered/repeated concepts so familiar boilerplate does not pollute notes.
    - Elevates struggled/revisited concepts and user-pinned topics.
    - Updates familiarity weights online from user confirm/edit/delete feedback.
    """

    def __init__(
        self,
        initial_entries: list[KnowledgeEntry] | None = None,
        mastery_threshold: float = 0.78,
        decay_half_life_days: float = 14.0,
    ) -> None:
        self.mastery_threshold = float(mastery_threshold)
        self.decay_half_life_days = float(decay_half_life_days)
        self._entries: dict[str, KnowledgeEntry] = {}
        for entry in initial_entries or []:
            self._entries[entry.concept.lower()] = entry

    def forget(self, concepts: set[str]) -> None:
        for concept in concepts:
            self._entries.pop(concept.lower(), None)

    def get_entry(self, concept: str) -> KnowledgeEntry | None:
        """Look up a tracked concept case-insensitively."""
        return self._entries.get(concept.strip().lower())

    def upsert_entry(self, entry: KnowledgeEntry) -> None:
        """Insert or replace a personal knowledge entry."""
        key = entry.concept.strip().lower()
        if key:
            self._entries[key] = entry

    def export_entries(self) -> list[KnowledgeEntry]:
        """Return all tracked knowledge entries sorted by last_seen_ts descending."""
        return sorted(
            self._entries.values(), key=lambda e: e.last_seen_ts, reverse=True
        )

    def score_node(
        self, node: GraphNode, *, now_ts: float | None = None
    ) -> GapScore:
        """Compute novelty, struggle, and composite salience-gap score for ``node``."""
        now = now_ts if now_ts is not None else time.time()
        concepts = list(node.concepts) or extract_concepts(
            f"{node.label} {node.text_digest}"
        )
        if not concepts:
            concepts = [node.label or node.app_hint]

        novelties: list[float] = []
        matched: list[str] = []
        suppressed: list[str] = []

        for concept in concepts:
            entry = self._entries.get(concept.lower())
            if entry is None:
                novelties.append(1.0)
                matched.append(concept)
                continue

            age_days = max(0.0, (now - entry.last_seen_ts) / 86400.0)
            # Gentle forgetting curve: old concepts regain a small amount of novelty.
            effective_fam = entry.familiarity * math.exp(
                -math.log(2.0) * age_days / max(1.0, self.decay_half_life_days)
            )
            exposure_decay = 1.0 / (1.0 + 0.25 * max(0, entry.exposure_count - 1))

            if entry.user_pinned:
                novelty = max(0.75, 1.0 - effective_fam * 0.4)
                matched.append(concept)
            elif effective_fam >= self.mastery_threshold:
                novelty = max(0.05, (1.0 - effective_fam) * exposure_decay)
                suppressed.append(concept)
            else:
                novelty = max(0.15, (1.0 - effective_fam) * (0.55 + 0.45 * exposure_decay))
                matched.append(concept)
            novelties.append(novelty)

        novelty_score = sum(novelties) / float(len(novelties)) if novelties else 0.5

        marker_hits = len(_STRUGGLE_MARKER_RE.findall(f"{node.label} {node.text_digest}"))
        revisit_boost = math.log1p(max(0, node.revisit_count)) * 0.35
        dwell_boost = min(0.45, node.dwell_sec / 240.0)
        struggle_score = min(1.0, revisit_boost + dwell_boost + min(0.35, marker_hits * 0.15))

        salience_norm = math.log1p(max(0.0, node.salience_score))
        composite = salience_norm * (0.65 * novelty_score + 0.35 * (0.3 + struggle_score))

        return GapScore(
            node_id=node.node_id,
            novelty_score=novelty_score,
            struggle_score=struggle_score,
            composite_score=composite,
            matched_concepts=matched,
            suppressed_concepts=suppressed,
        )

    def filter_graph(
        self,
        graph: WorkspaceGraph,
        *,
        min_novelty: float = 0.2,
        top_k: int = 6,
        now_ts: float | None = None,
    ) -> list[tuple[GraphNode, GapScore]]:
        """Rank and filter graph nodes by cognitive gap, keeping top-K salient gaps."""
        scored: list[tuple[GraphNode, GapScore]] = []
        for node in graph.nodes:
            gap = self.score_node(node, now_ts=now_ts)
            if gap.novelty_score >= min_novelty or gap.struggle_score >= 0.45:
                scored.append((node, gap))
        if not scored and graph.nodes:
            # Always keep at least the highest-salience node so sessions never drop everything.
            top = graph.nodes[0]
            scored.append((top, self.score_node(top, now_ts=now_ts)))
        scored.sort(key=lambda pair: pair[1].composite_score, reverse=True)
        return scored[:top_k]

    def record_feedback(
        self,
        concepts: list[str],
        *,
        action: str,
        edited_text: str | None = None,
        now_ts: float | None = None,
    ) -> list[KnowledgeEntry]:
        """Online weight update driven by user confirm / edit / delete / pin actions."""
        now = now_ts if now_ts is not None else time.time()
        all_concepts = list(concepts)
        if edited_text:
            for c in extract_concepts(edited_text, limit=6):
                if c.lower() not in {x.lower() for x in all_concepts}:
                    all_concepts.append(c)

        updated: list[KnowledgeEntry] = []
        normalized_action = action.strip().lower()

        for concept in all_concepts:
            key = concept.strip().lower()
            if not key:
                continue
            entry = self._entries.get(key)
            if entry is None:
                entry = KnowledgeEntry(
                    concept=concept.strip(),
                    familiarity=0.15,
                    exposure_count=0,
                    last_seen_ts=now,
                    user_pinned=False,
                )

            entry.exposure_count += 1
            entry.last_seen_ts = now

            if normalized_action == "confirm":
                # Confirmed learning: modest familiarity increase, still visible if revisited.
                entry.familiarity = min(0.95, entry.familiarity + 0.22)
            elif normalized_action == "edit":
                # User actively corrected/refined it: pin and keep gap open for retention.
                entry.familiarity = max(0.1, entry.familiarity - 0.1)
                entry.user_pinned = True
            elif normalized_action in {"delete", "dismiss", "known"}:
                # User dismissed as noise or already mastered: aggressively decay novelty.
                entry.familiarity = min(1.0, max(0.88, entry.familiarity + 0.45))
                entry.user_pinned = False
            elif normalized_action == "pin":
                entry.user_pinned = True

            self._entries[key] = entry
            updated.append(entry)

        return updated
