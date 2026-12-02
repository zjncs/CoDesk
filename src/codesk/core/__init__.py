"""Core CoDesk engine: grounding, 3 insights, privacy, strategies, and AgentHarness."""

from typing import Any

from codesk.core.cognitive_gap import CognitiveGapFilter, GapScore, KnowledgeEntry
from codesk.core.daily_kb import (
    DailyGoal,
    DailyKnowledgeBase,
    DailyReport,
    PreferenceRule,
)
from codesk.core.grounding import (
    EpistemicTier,
    EvidenceSlice,
    GroundingItem,
    ThreeTierCapsule,
    sanitize_no_focus_inference,
)
from codesk.core.privacy import PrivacyGate, RedactionReceipt, RedactionRule
from codesk.core.semantic_diff import SemanticDiffBuilder
from codesk.core.strategies import (
    BaseStrategy,
    CompanionCueStrategy,
    PetState,
    StrategyContext,
    StrategyOutput,
    StrategyRegistry,
    StudyNotesStrategy,
    WorkStopPointStrategy,
)
from codesk.core.workspace_graph import (
    CausalEdge,
    FrameEvent,
    GraphNode,
    WorkspaceGraph,
    WorkspaceGraphCompiler,
    extract_concepts,
)

_HARNESS_EXPORTS = frozenset(
    {"AgentHarness", "HarnessResult", "ReasoningMetadata", "TraceSpan"}
)


def __getattr__(name: str) -> Any:
    if name in _HARNESS_EXPORTS:
        from codesk.core import harness

        return getattr(harness, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    "AgentHarness",
    "BaseStrategy",
    "CausalEdge",
    "CognitiveGapFilter",
    "CompanionCueStrategy",
    "DailyGoal",
    "DailyKnowledgeBase",
    "DailyReport",
    "EpistemicTier",
    "EvidenceSlice",
    "FrameEvent",
    "GapScore",
    "GraphNode",
    "GroundingItem",
    "HarnessResult",
    "KnowledgeEntry",
    "PetState",
    "PreferenceRule",
    "PrivacyGate",
    "ReasoningMetadata",
    "RedactionReceipt",
    "RedactionRule",
    "SemanticDiffBuilder",
    "StrategyContext",
    "StrategyOutput",
    "StrategyRegistry",
    "StudyNotesStrategy",
    "ThreeTierCapsule",
    "TraceSpan",
    "WorkStopPointStrategy",
    "WorkspaceGraph",
    "WorkspaceGraphCompiler",
    "extract_concepts",
    "sanitize_no_focus_inference",
]
