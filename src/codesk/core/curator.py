"""Offline / end-of-session memory Curator consolidating capsules into Markdown vault."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from codesk.core.daily_kb import DailyKnowledgeBase
from codesk.core.grounding import ThreeTierCapsule
from codesk.core.markdown_memory import MarkdownMemoryVault


@dataclass(slots=True)
class CurationSummary:
    """Result of one Curator consolidation pass."""

    date_str: str
    daily_file: str
    rules_file: str
    topic_files: list[str]
    capsules_consolidated: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "date_str": self.date_str,
            "daily_file": self.daily_file,
            "rules_file": self.rules_file,
            "topic_files": list(self.topic_files),
            "capsules_consolidated": self.capsules_consolidated,
        }


class MemoryCurator:
    """Consolidates confirmed capsules, preference rules, and daily reports into verifiable Markdown."""

    def __init__(self, vault: MarkdownMemoryVault, daily_kb: DailyKnowledgeBase) -> None:
        self.vault = vault
        self.daily_kb = daily_kb

    def curate(
        self,
        *,
        capsules: list[ThreeTierCapsule],
        date_str: str | None = None,
        goal_title: str = "",
    ) -> CurationSummary:
        report = self.daily_kb.generate_daily_report(date_str=date_str)
        daily_path = self.vault.write_daily_report(report)
        rules_path = self.vault.write_rules(self.daily_kb.list_preference_rules())

        topic_paths: list[str] = []
        consolidated = 0
        for cap in capsules:
            if cap.status in {"confirmed", "edited"} or cap.salience_score >= 0.45:
                tpath = self.vault.append_capsule_to_topic(cap, topic_name=goal_title or None)
                s_path = str(tpath)
                if s_path not in topic_paths:
                    topic_paths.append(s_path)
                consolidated += 1

        return CurationSummary(
            date_str=report.date_str,
            daily_file=str(daily_path),
            rules_file=str(rules_path),
            topic_files=topic_paths,
            capsules_consolidated=consolidated,
        )
