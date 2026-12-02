"""LLMGateway supporting DashScope/Qwen, OpenAI-compatible, Ollama, and offline synthesis."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any

import httpx

from codesk.core.grounding import sanitize_no_focus_inference

_PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


def load_prompt(name: str) -> str:
    """Load a prompt template from ``src/codesk/prompts/<name>.txt``."""
    path = _PROMPTS_DIR / f"{name}.txt"
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    return ""


@dataclass(slots=True)
class LLMConfig:
    """Configuration for CoDesk LLM providers."""

    provider: str = "offline"  # offline | dashscope | openai | ollama
    model: str = "qwen-plus"
    api_key: str = ""
    base_url: str = ""
    timeout_sec: float = 25.0
    temperature: float = 0.2

    @classmethod
    def from_env(cls) -> LLMConfig:
        """Build configuration from environment variables with safe offline fallback."""
        provider = os.getenv("CODESK_LLM_PROVIDER", "").strip().lower()
        api_key = (
            os.getenv("CODESK_LLM_API_KEY", "").strip()
            or os.getenv("DASHSCOPE_API_KEY", "").strip()
            or os.getenv("OPENAI_API_KEY", "").strip()
        )
        base_url = os.getenv("CODESK_LLM_BASE_URL", "").strip()
        model = os.getenv("CODESK_LLM_MODEL", "").strip()

        if not provider:
            if os.getenv("DASHSCOPE_API_KEY"):
                provider = "dashscope"
            elif os.getenv("OPENAI_API_KEY"):
                provider = "openai"
            else:
                provider = "offline"

        if provider == "dashscope":
            base_url = base_url or "https://dashscope.aliyuncs.com/compatible-mode/v1"
            model = model or "qwen-plus"
        elif provider == "openai":
            base_url = base_url or "https://api.openai.com/v1"
            model = model or "gpt-4o-mini"
        elif provider == "ollama":
            base_url = base_url or "http://127.0.0.1:11434"
            model = model or "qwen2.5:7b"
        else:
            provider = "offline"
            model = model or "deterministic-offline"

        return cls(
            provider=provider,
            model=model,
            api_key=api_key,
            base_url=base_url,
            timeout_sec=float(os.getenv("CODESK_LLM_TIMEOUT_SEC", "25")),
            temperature=float(os.getenv("CODESK_LLM_TEMPERATURE", "0.2")),
        )


class LLMGateway:
    """Unified LLM adapter with deterministic offline fallback when unconfigured."""

    def __init__(self, config: LLMConfig | None = None) -> None:
        self.config = config or LLMConfig.from_env()

    @property
    def is_online(self) -> bool:
        """Return True if a remote/local LLM provider is configured and ready."""
        if self.config.provider == "offline":
            return False
        if self.config.provider == "ollama":
            return bool(self.config.base_url)
        return bool(self.config.api_key and self.config.base_url)

    def complete(self, system_prompt: str, user_prompt: str) -> str | None:
        """Execute a chat completion call; returns None in offline mode or on failure."""
        if not self.is_online:
            return None
        try:
            if self.config.provider == "ollama":
                return self._call_ollama(system_prompt, user_prompt)
            return self._call_openai_compatible(system_prompt, user_prompt)
        except Exception:
            return None

    def synthesize_capsule(
        self,
        *,
        strategy: str,
        node_label: str,
        app_hint: str,
        observed_texts: list[str],
        causal_path: list[str],
        concepts: list[str],
        preference_rules: list[str],
        goal_title: str,
    ) -> dict[str, str]:
        """Generate structured capsule title, inferred_draft, and next_step."""
        prompt_name = "study_notes" if strategy == "study_notes" else "work_stoppoint"
        system_prompt = load_prompt(prompt_name)
        user_payload = {
            "goal_title": goal_title,
            "app_hint": app_hint,
            "node_label": node_label,
            "causal_path": causal_path,
            "concepts": concepts,
            "observed_facts": observed_texts,
            "preference_rules": preference_rules,
            "output_format": "JSON object with keys: title, inferred_draft, next_step",
        }
        raw = self.complete(
            system_prompt,
            json.dumps(user_payload, ensure_ascii=False),
        )
        if raw:
            parsed = self._parse_json_dict(raw)
            if parsed and parsed.get("inferred_draft"):
                return {
                    "title": sanitize_no_focus_inference(str(parsed.get("title", node_label))),
                    "inferred_draft": sanitize_no_focus_inference(
                        str(parsed.get("inferred_draft", ""))
                    ),
                    "next_step": sanitize_no_focus_inference(
                        str(parsed.get("next_step", ""))
                    ),
                }

        # Deterministic offline synthesis
        concept_str = "、".join(concepts[:4]) if concepts else node_label
        path_str = " -> ".join(causal_path) if causal_path else f"{app_hint}: {node_label}"
        pref_hint = f"（已应用偏好：{preference_rules[0][:24]}）" if preference_rules else ""
        if strategy == "study_notes":
            return {
                "title": f"学习笔记切片：{node_label[:48]}",
                "inferred_draft": sanitize_no_focus_inference(
                    f"[INF 待确认草稿] 沿轨迹「{path_str}」提炼核心概念：{concept_str}。{pref_hint}"
                ),
                "next_step": f"复核并巩固「{concept_str}」的关键公式或边界条件。",
            }
        return {
            "title": f"工作停点胶囊：{node_label[:48]}",
            "inferred_draft": sanitize_no_focus_inference(
                f"[INF 待确认草稿] 当前跨应用链路停在「{path_str}」，核心对象：{concept_str}。{pref_hint}"
            ),
            "next_step": f"回到 {app_hint} 的「{node_label[:40]}」继续推进 {concept_str}。",
        }

    def answer_stuck_chat(self, chat_context: dict[str, Any]) -> str:
        """Respond to a zero-context stuck-chat message grounded in OBS/INF/CONF."""
        system_prompt = load_prompt("stuck_chat")
        raw = self.complete(
            system_prompt,
            json.dumps(chat_context, ensure_ascii=False),
        )
        if raw:
            return sanitize_no_focus_inference(raw.strip())

        user_msg = str(chat_context.get("user_message", "")).strip()
        obs = list(chat_context.get("obs_facts", []))
        infs = list(chat_context.get("inf_drafts", []))
        nodes = list(chat_context.get("top_nodes", []))
        unknowns = list(chat_context.get("unknown_spans", []))

        lines: list[str] = []
        if obs:
            lines.append(f"[OBS 屏幕可见上下文] {obs[0].lstrip('- ')}")
        elif nodes:
            lines.append(f"[OBS 当前高频工作区] {nodes[0]}")
        else:
            lines.append("[UNKNOWN] 当前会话尚未采集到足够屏幕画面，我将先基于你的提问给出排查建议。")

        if infs:
            lines.append(f"[INF 结合近期胶囊草稿] {infs[0].lstrip('- ')}")

        if unknowns:
            lines.append(f"[UNKNOWN 说明] 检测到静态区间：{unknowns[0].lstrip('- ')}，该段内容不做臆测。")

        lines.append(
            f"[建议下一步] 针对「{user_msg[:60]}」："
            "1) 先核对当前屏幕可见报错或关键公式的输入边界；"
            "2) 对比前一个跨应用参考窗口的定义；"
            "3) 验证后点击对应胶囊的「确认停点」沉淀进今日知识库。"
        )
        return sanitize_no_focus_inference("\n".join(lines))

    def _call_openai_compatible(self, system_prompt: str, user_prompt: str) -> str | None:
        url = self.config.base_url.rstrip("/") + "/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }
        body = {
            "model": self.config.model,
            "temperature": self.config.temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        with httpx.Client(timeout=self.config.timeout_sec) as client:
            resp = client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            return None
        return str(choices[0].get("message", {}).get("content", "")).strip() or None

    def _call_ollama(self, system_prompt: str, user_prompt: str) -> str | None:
        url = self.config.base_url.rstrip("/") + "/api/chat"
        body = {
            "model": self.config.model,
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        with httpx.Client(timeout=self.config.timeout_sec) as client:
            resp = client.post(url, json=body)
            resp.raise_for_status()
            data = resp.json()
        return str(data.get("message", {}).get("content", "")).strip() or None

    def _parse_json_dict(self, raw: str) -> dict[str, Any] | None:
        text = raw.strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if len(lines) >= 3:
                text = "\n".join(lines[1:-1]).strip()
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end == -1 or end <= start:
            return None
        try:
            obj = json.loads(text[start : end + 1])
            return obj if isinstance(obj, dict) else None
        except Exception:
            return None
