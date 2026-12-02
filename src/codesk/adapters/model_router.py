"""3-tier OpenAI-compatible model router (Vision / Chat / Memory) with offline fallback."""

from __future__ import annotations

import time
from typing import Any

from codesk.adapters.llm import LLMConfig, LLMGateway
from codesk.adapters.usage_ledger import UsageLedger
from codesk.config.settings import CoDeskSettings, ModelTierConfig
from codesk.core.context_manager import estimate_tokens


class ModelRouter:
    """Routes Vision, Chat, and Memory calls to separate cost-optimized model tiers with usage logging."""

    def __init__(
        self,
        settings: CoDeskSettings | None = None,
        ledger: UsageLedger | None = None,
    ) -> None:
        self._settings = settings or CoDeskSettings()
        self.ledger = ledger

    def refresh(self, settings: CoDeskSettings) -> None:
        self._settings = settings

    def _gateway_for(self, tier: ModelTierConfig) -> LLMGateway:
        return LLMGateway(
            LLMConfig(
                provider=tier.provider,
                base_url=tier.base_url,
                model=tier.model,
                api_key=tier.resolved_api_key(),
                timeout_sec=tier.timeout_sec,
            )
        )

    def _complete_with_fallback(
        self,
        tier: ModelTierConfig,
        *,
        tier_name: str,
        system_prompt: str,
        user_prompt: str,
        fallback_text: str = "",
        prefix_hash: str = "",
        prefix_cache_reused: bool = False,
    ) -> str:
        t0 = time.perf_counter()
        gw = self._gateway_for(tier)
        res = gw.complete(system_prompt, user_prompt)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        output = res if res else fallback_text
        if self.ledger is not None:
            p_tok = estimate_tokens(system_prompt) + estimate_tokens(user_prompt)
            c_tok = estimate_tokens(output)
            cached = estimate_tokens(system_prompt) if (prefix_cache_reused and res) else 0
            self.ledger.record(
                tier=tier_name,
                model=tier.model if res else "offline",
                prompt_tokens=p_tok,
                completion_tokens=c_tok,
                cached_tokens=cached,
                latency_ms=elapsed_ms,
                prefix_hash=prefix_hash,
            )
        return output

    def complete_vision(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        fallback_text: str = "",
        prefix_hash: str = "",
        prefix_cache_reused: bool = False,
    ) -> str:
        return self._complete_with_fallback(
            self._settings.vision,
            tier_name="vision",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            fallback_text=fallback_text,
            prefix_hash=prefix_hash,
            prefix_cache_reused=prefix_cache_reused,
        )

    def analyze_vision_image(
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
        """Run L2 multimodal VLM analysis via the configured Vision tier and record usage."""
        tier = self._settings.vision
        gw = self._gateway_for(tier)
        if not gw.is_online:
            return None
        t0 = time.perf_counter()
        res = gw.analyze_screen_image(
            image_bytes,
            app_name=app_name,
            window_title=window_title,
            ocr_snippet=ocr_snippet,
            goal_title=goal_title,
            clock_str=clock_str,
            active_sec=active_sec,
            elapsed_since_prev_sec=elapsed_since_prev_sec,
            prev_visual_summary=prev_visual_summary,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if self.ledger is not None:
            self.ledger.record(
                tier="vision",
                model=tier.model if res else "offline",
                prompt_tokens=280 + estimate_tokens(ocr_snippet),
                completion_tokens=estimate_tokens(res or ""),
                cached_tokens=0,
                latency_ms=elapsed_ms,
                prefix_hash="l2_vlm",
            )
        return res

    def complete_chat(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        fallback_text: str = "",
        prefix_hash: str = "",
        prefix_cache_reused: bool = False,
    ) -> str:
        return self._complete_with_fallback(
            self._settings.chat,
            tier_name="chat",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            fallback_text=fallback_text,
            prefix_hash=prefix_hash,
            prefix_cache_reused=prefix_cache_reused,
        )

    def complete_memory(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        fallback_text: str = "",
        prefix_hash: str = "",
        prefix_cache_reused: bool = False,
    ) -> str:
        return self._complete_with_fallback(
            self._settings.memory,
            tier_name="memory",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            fallback_text=fallback_text,
            prefix_hash=prefix_hash,
            prefix_cache_reused=prefix_cache_reused,
        )

    def status_summary(self) -> dict[str, Any]:
        return {
            "vision": self._settings.vision.to_safe_dict(),
            "chat": self._settings.chat.to_safe_dict(),
            "memory": self._settings.memory.to_safe_dict(),
        }
