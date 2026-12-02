"""LLMGateway supporting DashScope/Qwen, OpenAI-compatible, Ollama, and offline synthesis."""

from __future__ import annotations

from dataclasses import dataclass
import base64
import io
import json
import os
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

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

    def analyze_screen_image(
        self,
        image_bytes: bytes,
        *,
        app_name: str = "",
        window_title: str = "",
        ocr_snippet: str = "",
        goal_title: str = "",
        clock_str: str = "",
        active_sec: float | None = None,
        elapsed_since_prev_sec: float | None = None,
        prev_visual_summary: str = "",
    ) -> str | None:
        """Analyze a compressed desktop keyframe with timestamp + previous-state comparison."""
        if not self.is_online or not image_bytes:
            return None
        b64 = self._compress_image_b64(image_bytes)
        if not b64:
            return None
        system_prompt = (
            "你是 CoDesk 实时桌面陪伴多模态视觉引擎。请结合时间戳、上一次看到的画面状态和当前截图，用简洁自然的中文总结：\n"
            "1) 用户当前在这个窗口里具体在做什么；\n"
            "2) 相比上一次看图发生了什么变化（翻页/新内容/报错修复/无变化）；\n"
            "3) 对照用户目标是否仍在主线上、工作是否已完成或卡住。\n"
            "直接输出 1-2 句高信息密度的自然中文，不超过 130 字，不要照抄菜单栏和按钮文字。"
        )
        time_parts: list[str] = []
        if clock_str:
            time_parts.append(f"当前时间: {clock_str}")
        if active_sec is not None:
            mins, secs = divmod(max(0, int(active_sec)), 60)
            time_parts.append(f"本轮已进行: {mins:02d}:{secs:02d}")
        if elapsed_since_prev_sec is not None and elapsed_since_prev_sec >= 0:
            time_parts.append(f"距上次看图: {int(elapsed_since_prev_sec)}秒")
        time_line = " | ".join(time_parts) if time_parts else "实时抓帧"
        prev_line = (
            f"上一次看图状态: {prev_visual_summary[:180]}\n"
            if prev_visual_summary.strip()
            else "上一次看图状态: （本轮首次看图）\n"
        )
        user_text = (
            f"{time_line}\n"
            f"当前应用: {app_name or 'Desktop'} | 窗口: {window_title or '未知'}\n"
            f"用户当前目标: {goal_title or '自由桌面陪伴'}\n"
            f"{prev_line}"
            "请直接看图并给出清晰可读的当前状态、相对上次的增量变化与停点摘要："
        )
        try:
            if self.config.provider == "ollama":
                raw = self._call_ollama_vision(system_prompt, user_text, b64)
            else:
                raw = self._call_openai_vision(system_prompt, user_text, b64)
            return sanitize_no_focus_inference(raw.strip()) if raw else None
        except Exception:
            return None

    @staticmethod
    def _compress_image_b64(image_bytes: bytes, *, max_dim: int = 1024, quality: int = 72) -> str:
        """Resize & JPEG-compress screenshot for low-latency VLM TTFT."""
        try:
            with Image.open(io.BytesIO(image_bytes)) as img:
                rgb = img.convert("RGB")
                rgb.thumbnail((max_dim, max_dim))
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=quality)
                return base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception:
            return ""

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

        # Deterministic offline synthesis (clean, readable, non-robotic)
        concept_str = "、".join(concepts[:4]) if concepts else node_label
        path_str = " → ".join(causal_path) if causal_path else f"{app_hint} · {node_label}"
        obs_lead = ""
        if observed_texts:
            first_obs = observed_texts[0].replace("\n", " ").strip()
            if len(first_obs) > 96:
                first_obs = first_obs[:96] + "…"
            obs_lead = f"要点：{first_obs}"
        pref_hint = f"（已应用偏好：{preference_rules[0][:24]}）" if preference_rules else ""
        if strategy == "study_notes":
            return {
                "title": f"{app_hint} · {node_label[:40]}",
                "inferred_draft": sanitize_no_focus_inference(
                    f"轨迹「{path_str}」· 概念：{concept_str}" + (f" · {obs_lead}" if obs_lead else "") + pref_hint
                ),
                "next_step": f"复核并整理「{concept_str}」的关键结论或边界条件。",
            }
        return {
            "title": f"{app_hint} · {node_label[:40]}",
            "inferred_draft": sanitize_no_focus_inference(
                f"停在「{path_str}」" + (f" · {obs_lead}" if obs_lead else f" · 核心对象：{concept_str}") + pref_hint
            ),
            "next_step": f"切回 {app_hint}（{node_label[:36]}）继续处理 {concept_str}。",
        }

    def answer_stuck_chat(self, chat_context: dict[str, Any], *, prompt: tuple[str, str] | None = None) -> str:
        """Respond to a zero-context stuck-chat message grounded in OBS/INF/CONF."""
        raw = self.complete(*(prompt or (load_prompt("stuck_chat"), json.dumps(chat_context, ensure_ascii=False))))
        if raw:
            return sanitize_no_focus_inference(raw.strip())

        screen = chat_context.get("current_screen", {})
        visible = str(screen.get("text") or "").strip()
        window = screen.get("window") or screen.get("app")
        if visible:
            return sanitize_no_focus_inference(f"我看到你在「{window or '当前窗口'}」。屏幕上有：{visible[:300]}。")
        if window:
            return f"当前窗口是「{window}」，我还没读到可用的文字。"
        observations = chat_context.get("obs_facts", [])
        if observations:
            return sanitize_no_focus_inference(observations[0].lstrip("- "))
        return "刚才没有采集到可用的屏幕内容。可以先打开你想一起看的页面。"

    def _call_openai_compatible(self, system_prompt: str, user_prompt: str) -> str | None:
        url = self.config.base_url.rstrip("/") + "/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }
        body = {
            "model": self.config.model,
            "temperature": self.config.temperature,
            "max_tokens": 768,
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

    def _call_openai_vision(self, system_prompt: str, user_text: str, image_b64: str) -> str | None:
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
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_text},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{image_b64}",
                                "detail": "low",
                            },
                        },
                    ],
                },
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

    def _call_ollama_vision(self, system_prompt: str, user_text: str, image_b64: str) -> str | None:
        url = self.config.base_url.rstrip("/") + "/api/chat"
        body = {
            "model": self.config.model,
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_text, "images": [image_b64]},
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
