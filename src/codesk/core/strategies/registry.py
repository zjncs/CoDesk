"""StrategyEngine base abstractions and StrategyRegistry."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from codesk.core.cognitive_gap import GapScore
from codesk.core.grounding import ThreeTierCapsule
from codesk.core.workspace_graph import GraphNode, WorkspaceGraph


@dataclass(slots=True)
class StrategyContext:
    """Inputs supplied to a strategy during AgentHarness execution."""

    session_id: str
    graph: WorkspaceGraph
    ranked_nodes: list[tuple[GraphNode, GapScore]]
    capsules: list[ThreeTierCapsule]
    goal_title: str = ""
    preference_rules: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class StrategyOutput:
    """Structured result produced by a strategy."""

    strategy_name: str
    capsules: list[ThreeTierCapsule] = field(default_factory=list)
    pet_state: str = "COMPANION_QUIET"
    cue_text: str = ""
    summary: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy_name": self.strategy_name,
            "capsules": [c.to_dict() for c in self.capsules],
            "pet_state": self.pet_state,
            "cue_text": self.cue_text,
            "summary": self.summary,
            "metadata": dict(self.metadata),
        }


class BaseStrategy(ABC):
    """Abstract interface for CoDesk companion strategies."""

    name: str = "base"

    @abstractmethod
    def execute(self, ctx: StrategyContext) -> StrategyOutput:
        """Transform ``StrategyContext`` into a ``StrategyOutput``."""


class StrategyRegistry:
    """Registry and auto-router for CoDesk strategies."""

    def __init__(self) -> None:
        self._strategies: dict[str, BaseStrategy] = {}

    def register(self, strategy: BaseStrategy) -> None:
        self._strategies[strategy.name] = strategy

    def get(self, name: str) -> BaseStrategy | None:
        return self._strategies.get(name)

    def list_names(self) -> list[str]:
        return sorted(self._strategies.keys())

    def resolve_strategy_name(
        self, requested: str, graph: WorkspaceGraph, goal_title: str = ""
    ) -> str:
        """Resolve ``auto`` to ``study_notes`` or ``work_stoppoint`` based on context."""
        if requested and requested != "auto" and requested in self._strategies:
            return requested

        corpus = " ".join(
            [goal_title, *(f"{n.app_hint} {n.label} {n.text_digest}" for n in graph.nodes[:5])]
        ).lower()
        study_keywords = (
            "paper", "pdf", "lecture", "formula", "theorem", "notes", "arxiv",
            "论文", "公式", "推导", "笔记", "学习", "课程", "习题", "复习",
        )
        if any(kw in corpus for kw in study_keywords) and "study_notes" in self._strategies:
            return "study_notes"
        if "work_stoppoint" in self._strategies:
            return "work_stoppoint"
        return next(iter(self._strategies), "work_stoppoint")

    def run(self, name: str, ctx: StrategyContext) -> StrategyOutput:
        resolved = self.resolve_strategy_name(name, ctx.graph, ctx.goal_title)
        strat = self._strategies.get(resolved)
        if strat is None:
            return StrategyOutput(
                strategy_name=resolved,
                capsules=list(ctx.capsules),
                summary="未注册对应策略，返回原始胶囊。",
            )
        return strat.execute(ctx)
