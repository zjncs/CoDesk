"""CompanionCueStrategy: restrained pet state machine and zero-context stuck-chat builder."""

from __future__ import annotations

from enum import Enum
import time
from typing import Any

from codesk.core.grounding import ThreeTierCapsule, sanitize_no_focus_inference
from codesk.core.strategies.registry import BaseStrategy, StrategyContext, StrategyOutput
from codesk.core.workspace_graph import WorkspaceGraph


class PetState(str, Enum):
    """Six-state desktop companion state machine."""

    IDLE = "IDLE"
    COMPANION_QUIET = "COMPANION_QUIET"
    NOTING_DIFF = "NOTING_DIFF"
    UNKNOWN_REST = "UNKNOWN_REST"
    SPEAKING_CUE = "SPEAKING_CUE"
    CELEBRATE = "CELEBRATE"


class CompanionCueStrategy(BaseStrategy):
    """Governs restrained pet state transitions, low-intrusion cues, and stuck-chat context."""

    name = "companion_cue"

    def __init__(self, cue_cooldown_sec: float = 90.0) -> None:
        self.cue_cooldown_sec = float(cue_cooldown_sec)
        self._last_cue_ts: float = 0.0

    def transition_for_frame(
        self,
        *,
        session_active: bool,
        is_keyframe: bool,
        is_static: bool,
        revisit_detected: bool = False,
    ) -> PetState:
        """Compute lightweight real-time pet state on each ingested frame."""
        if not session_active:
            return PetState.IDLE
        if is_static:
            return PetState.UNKNOWN_REST
        if is_keyframe or revisit_detected:
            return PetState.NOTING_DIFF
        return PetState.COMPANION_QUIET

    def execute(self, ctx: StrategyContext) -> StrategyOutput:
        """Select a restrained pet state and optional detail cue after pipeline compilation."""
        now = time.time()
        can_speak = (now - self._last_cue_ts) >= self.cue_cooldown_sec or self._last_cue_ts == 0.0

        if not ctx.capsules and ctx.graph.static_spans:
            return StrategyOutput(
                strategy_name=self.name,
                capsules=list(ctx.capsules),
                pet_state=PetState.UNKNOWN_REST.value,
                cue_text="",
                summary="屏幕长时间静止，桌宠进入静默休息态（UNKNOWN_REST）。",
            )

        if any(c.status in {"confirmed", "edited"} for c in ctx.capsules):
            self._last_cue_ts = now
            return StrategyOutput(
                strategy_name=self.name,
                capsules=list(ctx.capsules),
                pet_state=PetState.CELEBRATE.value,
                cue_text="已稳稳记下这个停点，随时可以安心接着往下走。",
                summary="用户已确认胶囊，触发轻微庆祝反馈。",
            )

        if ctx.capsules and can_speak:
            top = ctx.capsules[0]
            concept = top.concepts[0] if top.concepts else top.title[:14]
            cue = sanitize_no_focus_inference(
                f"刚帮你记下「{concept}」的局部切片，空了点一下确认就好。"
            )
            self._last_cue_ts = now
            return StrategyOutput(
                strategy_name=self.name,
                capsules=list(ctx.capsules),
                pet_state=PetState.SPEAKING_CUE.value,
                cue_text=cue,
                summary=f"生成低打扰开口提示：{cue}",
            )

        return StrategyOutput(
            strategy_name=self.name,
            capsules=list(ctx.capsules),
            pet_state=PetState.COMPANION_QUIET.value,
            cue_text="",
            summary="保持安静陪伴（冷却窗口内不重复开口）。",
        )

    def build_stuck_chat_context(
        self,
        *,
        user_message: str,
        graph: WorkspaceGraph | None,
        capsules: list[ThreeTierCapsule],
        goal_title: str = "",
        preference_rules: list[str] | None = None,
    ) -> dict[str, Any]:
        """Assemble zero-context stuck-chat payload from current OBS/INF/CONF state."""
        obs_lines: list[str] = []
        inf_lines: list[str] = []
        conf_lines: list[str] = []
        unknown_lines: list[str] = []

        for cap in capsules[:4]:
            for item in cap.observed_facts[:2]:
                obs_lines.append(f"- {item.statement}")
            if cap.inferred_draft:
                inf_lines.append(f"- [{cap.title}] {cap.inferred_draft}")
            if cap.confirmed_stop_point:
                conf_lines.append(f"- [{cap.title}] {cap.confirmed_stop_point}")
            for sp in cap.unknown_spans[:2]:
                unknown_lines.append(f"- {sp.get('summary', '静态区间 UNKNOWN')}")

        top_nodes = (
            [
                f"{n.app_hint}: {n.label} (停留{n.dwell_sec:.0f}s, 回看{n.revisit_count}次)"
                for n in graph.top_nodes(4)
            ]
            if graph is not None
            else []
        )

        return {
            "user_message": user_message,
            "goal_title": goal_title,
            "top_nodes": top_nodes,
            "obs_facts": obs_lines,
            "inf_drafts": inf_lines,
            "conf_facts": conf_lines,
            "unknown_spans": unknown_lines,
            "preference_rules": list(preference_rules or []),
        }
