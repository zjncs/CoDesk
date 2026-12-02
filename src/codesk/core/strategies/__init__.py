"""CoDesk companion strategies."""

from codesk.core.strategies.companion_cue import CompanionCueStrategy, PetState
from codesk.core.strategies.registry import (
    BaseStrategy,
    StrategyContext,
    StrategyOutput,
    StrategyRegistry,
)
from codesk.core.strategies.study_notes import StudyNotesStrategy
from codesk.core.strategies.work_stoppoint import WorkStopPointStrategy

__all__ = [
    "BaseStrategy",
    "CompanionCueStrategy",
    "PetState",
    "StrategyContext",
    "StrategyOutput",
    "StrategyRegistry",
    "StudyNotesStrategy",
    "WorkStopPointStrategy",
]
