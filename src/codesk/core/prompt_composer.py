"""Decoupled Persona Identity + Task Prompt Composer for cache-stable prefixes."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from codesk.core.daily_kb import PreferenceRule

_PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts"


@dataclass(slots=True)
class PersonaIdentity:
    """Editable companion identity decoupled from task-specific prompts."""

    name: str = "CoDesk"
    user_address: str = "你"
    tone: str = "平等、克制、像默契的桌面同桌，不居高临下、不说教"
    identity_text: str = ""

    @classmethod
    def load_default(cls) -> "PersonaIdentity":
        path = _PROMPTS_DIR / "identity.md"
        text = path.read_text(encoding="utf-8").strip() if path.is_file() else ""
        return cls(identity_text=text)


class PromptComposer:
    """Composes cache-stable static system prefixes by separating Identity, Task, and Rules."""

    def __init__(self, identity: PersonaIdentity | None = None) -> None:
        self.identity = identity or PersonaIdentity.load_default()

    @staticmethod
    def load_task_prompt(name: str) -> str:
        path = _PROMPTS_DIR / name
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
        return ""

    def build_static_prefix(
        self,
        *,
        task_prompt_file: str,
        preference_rules: Iterable[PreferenceRule] = (),
        scope_filter: str | None = None,
    ) -> str:
        parts: list[str] = []
        if self.identity.identity_text:
            parts.append(self.identity.identity_text)
        else:
            parts.append(
                f"你是桌面陪伴伙伴 {self.identity.name}，称呼用户为「{self.identity.user_address}」，风格：{self.identity.tone}。"
            )

        task_text = self.load_task_prompt(task_prompt_file)
        if task_text:
            parts.append(f"## 当前任务协议\n{task_text}")

        rules_lines: list[str] = []
        for r in preference_rules:
            if scope_filter and r.scope not in {"global", scope_filter}:
                continue
            rules_lines.append(f"- [{r.scope}] {r.rule_text}")
        if rules_lines:
            parts.append("## 用户已确认的跨会话偏好规则（必须遵守）\n" + "\n".join(rules_lines))

        return "\n\n".join(parts)
