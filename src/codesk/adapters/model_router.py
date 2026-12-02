"""3-tier OpenAI-compatible model router (Vision / Chat / Memory) with offline fallback."""

from __future__ import annotations

from typing import Any

from codesk.adapters.llm import LLMConfig, LLMGateway
from codesk.config.settings import CoDeskSettings, ModelTierConfig


class ModelRouter:
    """Routes Vision, Chat, and Memory calls to separate cost-optimized model tiers."""

    def __init__(self, settings: CoDeskSettings | None = None) -> None:
        self._settings = settings or CoDeskSettings()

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
        system_prompt: str,
        user_prompt: str,
        fallback_text: str = "",
    ) -> str:
        res = self._gateway_for(tier).complete(system_prompt, user_prompt)
        return res if res else fallback_text

    def complete_vision(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        fallback_text: str = "",
    ) -> str:
        return self._complete_with_fallback(
            self._settings.vision,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            fallback_text=fallback_text,
        )

    def complete_chat(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        fallback_text: str = "",
    ) -> str:
        return self._complete_with_fallback(
            self._settings.chat,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            fallback_text=fallback_text,
        )

    def complete_memory(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        fallback_text: str = "",
    ) -> str:
        return self._complete_with_fallback(
            self._settings.memory,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            fallback_text=fallback_text,
        )

    def status_summary(self) -> dict[str, Any]:
        return {
            "vision": self._settings.vision.to_safe_dict(),
            "chat": self._settings.chat.to_safe_dict(),
            "memory": self._settings.memory.to_safe_dict(),
        }
