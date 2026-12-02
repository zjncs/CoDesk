"""Insight 3: DailyKnowledgeBase for daily goals, cross-session rules, and daily reports."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
import time
from typing import Any, Protocol
import uuid

from codesk.core.grounding import ThreeTierCapsule


class _DailyStoreProtocol(Protocol):
    def save_goal(self, goal: DailyGoal) -> None: ...
    def list_goals(self, date_str: str | None = None) -> list[DailyGoal]: ...
    def save_preference_rule(self, rule: PreferenceRule) -> None: ...
    def delete_preference_rule(self, rule_id: str) -> None: ...
    def list_preference_rules(self, scope: str | None = None) -> list[PreferenceRule]: ...
    def list_capsules(self, session_id: str | None = None) -> list[ThreeTierCapsule]: ...


@dataclass(slots=True)
class DailyGoal:
    """A daily goal contract tracked across desktop companion sessions."""

    goal_id: str
    date_str: str
    title: str
    target_minutes: int = 60
    completed_minutes: float = 0.0
    status: str = "active"  # active | completed | paused

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal_id": self.goal_id,
            "date_str": self.date_str,
            "title": self.title,
            "target_minutes": self.target_minutes,
            "completed_minutes": round(float(self.completed_minutes), 2),
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DailyGoal:
        return cls(
            goal_id=str(data.get("goal_id", "")),
            date_str=str(data.get("date_str", date.today().isoformat())),
            title=str(data.get("title", "")),
            target_minutes=int(data.get("target_minutes", 60)),
            completed_minutes=float(data.get("completed_minutes", 0.0)),
            status=str(data.get("status", "active")),
        )


@dataclass(slots=True)
class PreferenceRule:
    """Cross-session user preference rule upgraded beyond single-session prompt patches."""

    rule_id: str
    scope: str  # global | study_notes | work_stoppoint | companion_cue
    rule_text: str
    source: str = "user_explicit"  # user_explicit | capsule_edit | feedback
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "scope": self.scope,
            "rule_text": self.rule_text,
            "source": self.source,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PreferenceRule:
        return cls(
            rule_id=str(data.get("rule_id", "")),
            scope=str(data.get("scope", "global")),
            rule_text=str(data.get("rule_text", "")),
            source=str(data.get("source", "user_explicit")),
            created_at=float(data.get("created_at", time.time())),
        )


@dataclass(slots=True)
class DailyReport:
    """Structured end-of-day companion report for next-day seamless resumption."""

    date_str: str
    goals: list[DailyGoal]
    total_active_min: float
    capsules_confirmed: int
    key_learnings: list[str]
    unfinished_stop_points: list[str]
    next_day_suggestion: str
    markdown: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "date_str": self.date_str,
            "goals": [g.to_dict() for g in self.goals],
            "total_active_min": round(float(self.total_active_min), 2),
            "capsules_confirmed": self.capsules_confirmed,
            "key_learnings": list(self.key_learnings),
            "unfinished_stop_points": list(self.unfinished_stop_points),
            "next_day_suggestion": self.next_day_suggestion,
            "markdown": self.markdown,
        }


class DailyKnowledgeBase:
    """Manages daily goals, cross-session preference rules, and daily companion reports."""

    def __init__(self, store: _DailyStoreProtocol | None = None) -> None:
        self._store = store
        self._goals: dict[str, DailyGoal] = {}
        self._rules: dict[str, PreferenceRule] = {}

        if self._store is not None:
            for g in self._store.list_goals():
                self._goals[g.goal_id] = g
            for r in self._store.list_preference_rules():
                self._rules[r.rule_id] = r

    def set_goal(
        self,
        title: str,
        *,
        target_minutes: int = 60,
        date_str: str | None = None,
        goal_id: str | None = None,
    ) -> DailyGoal:
        """Create or update a daily goal contract."""
        resolved_date = date_str or date.today().isoformat()
        gid = goal_id or f"goal_{uuid.uuid4().hex[:8]}"
        existing = self._goals.get(gid)
        completed = existing.completed_minutes if existing else 0.0
        goal = DailyGoal(
            goal_id=gid,
            date_str=resolved_date,
            title=title.strip(),
            target_minutes=max(1, int(target_minutes)),
            completed_minutes=completed,
            status="active",
        )
        self._goals[gid] = goal
        if self._store is not None:
            self._store.save_goal(goal)
        return goal

    def list_goals(self, date_str: str | None = None) -> list[DailyGoal]:
        """List goals optionally filtered by YYYY-MM-DD date string."""
        goals = list(self._goals.values())
        if date_str is not None:
            goals = [g for g in goals if g.date_str == date_str]
        return goals

    def record_progress(
        self,
        minutes: float,
        *,
        goal_id: str | None = None,
        date_str: str | None = None,
    ) -> DailyGoal | None:
        """Add active minutes to the specified goal (or today's primary active goal)."""
        resolved_date = date_str or date.today().isoformat()
        target: DailyGoal | None = None
        if goal_id and goal_id in self._goals:
            target = self._goals[goal_id]
        else:
            candidates = [
                g
                for g in self._goals.values()
                if g.date_str == resolved_date and g.status == "active"
            ]
            if candidates:
                target = candidates[-1]
        if target is None:
            return None

        target.completed_minutes = round(target.completed_minutes + max(0.0, float(minutes)), 2)
        if target.completed_minutes >= target.target_minutes:
            target.status = "completed"
        if self._store is not None:
            self._store.save_goal(target)
        return target

    def add_preference_rule(
        self,
        rule_text: str,
        *,
        scope: str = "global",
        source: str = "user_explicit",
    ) -> PreferenceRule:
        """Persist a cross-session user preference rule."""
        cleaned = rule_text.strip()
        # Deduplicate identical scope + text rules.
        for existing in self._rules.values():
            if existing.scope == scope and existing.rule_text == cleaned:
                return existing
        rule = PreferenceRule(
            rule_id=f"pref_{uuid.uuid4().hex[:8]}",
            scope=scope,
            rule_text=cleaned,
            source=source,
            created_at=time.time(),
        )
        self._rules[rule.rule_id] = rule
        if self._store is not None:
            self._store.save_preference_rule(rule)
        return rule

    def list_preference_rules(self, scope: str | None = None) -> list[PreferenceRule]:
        """Return cross-session preference rules matching ``scope`` (including global)."""
        rules = sorted(self._rules.values(), key=lambda r: r.created_at)
        if scope is None:
            return rules
        return [r for r in rules if r.scope in {"global", scope}]

    def learn_from_capsule_edit(
        self, strategy: str, preference_note: str, *, capsule_id: str = ""
    ) -> PreferenceRule | None:
        """Promote a user's capsule edit note into a reusable cross-session rule."""
        cleaned = preference_note.strip()
        if not cleaned:
            return None
        return self.add_preference_rule(
            cleaned, scope=strategy or "global", source=f"capsule_edit:{capsule_id}" if capsule_id else "capsule_edit"
        )

    def forget_capsule_preferences(self, capsule_ids: list[str]) -> None:
        sources = {f"capsule_edit:{capsule_id}" for capsule_id in capsule_ids}
        for rule_id, rule in list(self._rules.items()):
            if rule.source in sources:
                if self._store is not None:
                    self._store.delete_preference_rule(rule_id)
                del self._rules[rule_id]

    def generate_daily_report(
        self,
        *,
        date_str: str | None = None,
        capsules: list[ThreeTierCapsule] | None = None,
        total_active_min: float | None = None,
    ) -> DailyReport:
        """Compile daily goals, confirmed learnings, and unfinished stop-points into a report."""
        resolved_date = date_str or date.today().isoformat()
        day_goals = self.list_goals(date_str=resolved_date)
        if capsules is not None:
            day_capsules = list(capsules)
        elif self._store is not None:
            day_capsules = [
                capsule for capsule in self._store.list_capsules()
                if datetime.fromtimestamp(capsule.created_at).date().isoformat() == resolved_date
            ]
        else:
            day_capsules = []

        active_capsules = [c for c in day_capsules if c.status != "deleted"]
        confirmed = [c for c in active_capsules if c.status in {"confirmed", "edited"}]
        drafts = [c for c in active_capsules if c.status == "draft"]

        key_learnings: list[str] = []
        for cap in confirmed:
            summary = cap.confirmed_stop_point or cap.inferred_draft or cap.title
            key_learnings.append(f"[{cap.strategy}] {cap.title}：{summary}")

        unfinished_stop_points: list[str] = []
        for cap in [*confirmed, *drafts]:
            if cap.next_step.strip():
                unfinished_stop_points.append(
                    f"{cap.title} -> 下一步：{cap.next_step.strip()}"
                )

        if total_active_min is None:
            total_active_min = sum(g.completed_minutes for g in day_goals)

        if unfinished_stop_points:
            next_day_suggestion = (
                f"明日开场建议（10秒续接）：优先从「{unfinished_stop_points[0]}」开始。"
            )
        elif day_goals:
            next_day_suggestion = (
                f"明日开场建议：继续推进目标「{day_goals[-1].title}」，先回顾今日已确认胶囊。"
            )
        else:
            next_day_suggestion = "明日开场建议：设定 1 个今日核心目标并开启桌面陪伴会话。"

        lines: list[str] = [
            f"# CoDesk 一日陪伴日报 ({resolved_date})",
            "",
            f"- 累计有效陪伴时长：{total_active_min:.1f} 分钟",
            f"- 已确认认知胶囊：{len(confirmed)} 条（待确认草稿：{len(drafts)} 条）",
            "",
            "## 今日目标进度",
        ]
        if day_goals:
            for g in day_goals:
                pct = min(100.0, (g.completed_minutes / max(1, g.target_minutes)) * 100.0)
                lines.append(
                    f"- [{g.status}] {g.title}：{g.completed_minutes:.1f}/{g.target_minutes} 分钟 ({pct:.0f}%)"
                )
        else:
            lines.append("- 暂未设定今日目标。")

        lines.extend(["", "## 已确认知识点与停点 [CONF]"])
        if key_learnings:
            lines.extend(f"- {item}" for item in key_learnings[:10])
        else:
            lines.append("- 暂无已确认胶囊。")

        lines.extend(["", "## 待续接停点与下一步"])
        if unfinished_stop_points:
            lines.extend(f"- {item}" for item in unfinished_stop_points[:10])
        else:
            lines.append("- 今日停点均已收口。")

        lines.extend(["", "## 次日续接建议", next_day_suggestion])
        markdown = "\n".join(lines)

        return DailyReport(
            date_str=resolved_date,
            goals=day_goals,
            total_active_min=round(float(total_active_min), 2),
            capsules_confirmed=len(confirmed),
            key_learnings=key_learnings,
            unfinished_stop_points=unfinished_stop_points,
            next_day_suggestion=next_day_suggestion,
            markdown=markdown,
        )
