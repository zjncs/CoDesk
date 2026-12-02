"""StudyNotesStrategy: incremental structured study notes with formula/concept slices."""

from __future__ import annotations

import re

from codesk.core.grounding import EpistemicTier, GroundingItem
from codesk.core.strategies.registry import BaseStrategy, StrategyContext, StrategyOutput

_FORMULA_RE = re.compile(r"([A-Za-z_]+\s*=\s*[^,\n;]{2,40}|\\frac|\\sum|∑|∫|≈|≤|≥|∇)")


class StudyNotesStrategy(BaseStrategy):
    """Enriches capsules into incremental study notes with formula/concept tags."""

    name = "study_notes"

    def execute(self, ctx: StrategyContext) -> StrategyOutput:
        enriched = list(ctx.capsules)
        formula_count = 0
        concepts_all: list[str] = []

        for cap in enriched:
            cap.strategy = self.name
            concepts_all.extend(cap.concepts)
            # Detect visible formulas/equations from evidence OCR excerpts as OBS facts.
            formulas: list[str] = []
            for sl in cap.evidence_slices:
                for m in _FORMULA_RE.findall(sl.ocr_excerpt):
                    cleaned = m.strip()
                    if cleaned and cleaned not in formulas:
                        formulas.append(cleaned)
            if formulas:
                formula_count += len(formulas)
                cap.observed_facts.append(
                    GroundingItem(
                        tier=EpistemicTier.OBS,
                        statement=f"识别到关键公式/表达式切片：{' ; '.join(formulas[:3])}",
                        confidence=0.92,
                        evidence_ids=[s.slice_id for s in cap.evidence_slices[:2]],
                    )
                )

            if not cap.next_step:
                key_concept = cap.concepts[0] if cap.concepts else cap.title
                cap.next_step = f"复述并验证「{key_concept}」的核心直觉与适用边界。"

        unique_concepts = list(dict.fromkeys(concepts_all))[:6]
        summary = (
            f"整理 {len(enriched)} 条增量学习笔记切片"
            + (f"（含 {formula_count} 处公式/表达式）" if formula_count else "")
            + (f"，核心概念：{'、'.join(unique_concepts)}" if unique_concepts else "")
        )
        pet_state = "NOTING_DIFF" if enriched else "COMPANION_QUIET"
        if not enriched and ctx.graph.static_spans:
            pet_state = "UNKNOWN_REST"

        return StrategyOutput(
            strategy_name=self.name,
            capsules=enriched,
            pet_state=pet_state,
            summary=summary,
            metadata={
                "formula_slices": formula_count,
                "concepts": unique_concepts,
            },
        )
