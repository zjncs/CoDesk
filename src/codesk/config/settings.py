"""CoDesk persistent user configuration and 3-tier model settings."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
from typing import Any


@dataclass
class ModelTierConfig:
    """Configuration for one model tier (vision, chat, or memory)."""

    provider: str = "dashscope"
    base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    model: str = "qwen-plus"
    api_key: str = ""
    timeout_sec: float = 25.0

    def resolved_api_key(self) -> str:
        if self.api_key.strip():
            return self.api_key.strip()
        for env_name in ("DASHSCOPE_API_KEY", "OPENAI_API_KEY", "CODESK_API_KEY"):
            val = os.getenv(env_name, "").strip()
            if val:
                return val
        return ""

    def to_safe_dict(self) -> dict[str, Any]:
        key = self.resolved_api_key()
        masked = f"{key[:4]}...{key[-4:]}" if len(key) > 10 else ("***" if key else "")
        return {
            "provider": self.provider,
            "base_url": self.base_url,
            "model": self.model,
            "api_key_set": bool(key),
            "api_key_masked": masked,
            "timeout_sec": self.timeout_sec,
        }


@dataclass
class CoDeskSettings:
    """Top-level persistent settings for CoDesk product runtime."""

    capture_mode: str = "pixel_only"  # pixel_only | pixel_plus_ax
    capture_interval_sec: float = 2.5
    discard_raw_frames: bool = True
    memory_dir: str = ""
    allow_cloud: bool = False
    resume_capture: bool = False
    vision: ModelTierConfig = field(
        default_factory=lambda: ModelTierConfig(model="qwen3-vl-plus")
    )
    chat: ModelTierConfig = field(
        default_factory=lambda: ModelTierConfig(model="qwen-plus")
    )
    memory: ModelTierConfig = field(
        default_factory=lambda: ModelTierConfig(model="qwen-plus")
    )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_safe_dict(self) -> dict[str, Any]:
        return {
            "capture_mode": self.capture_mode,
            "capture_interval_sec": self.capture_interval_sec,
            "discard_raw_frames": self.discard_raw_frames,
            "memory_dir": self.memory_dir,
            "allow_cloud": self.allow_cloud,
            "resume_capture": self.resume_capture,
            "vision": self.vision.to_safe_dict(),
            "chat": self.chat.to_safe_dict(),
            "memory": self.memory.to_safe_dict(),
        }


class SettingsManager:
    """Loads and saves ``CoDeskSettings`` to disk cleanly."""

    def __init__(self, path: str | Path | None = None) -> None:
        default_path = Path.home() / ".codesk" / "settings.json"
        self.path = Path(path) if path is not None else default_path
        self._settings = self._load()

    def _load(self) -> CoDeskSettings:
        if not self.path.is_file():
            return CoDeskSettings()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return CoDeskSettings()
            return CoDeskSettings(
                capture_mode=str(raw.get("capture_mode", "pixel_only")),
                capture_interval_sec=float(raw.get("capture_interval_sec", 2.5)),
                discard_raw_frames=bool(raw.get("discard_raw_frames", True)),
                memory_dir=str(raw.get("memory_dir", "")),
                allow_cloud=raw.get("allow_cloud") is True,
                resume_capture=raw.get("resume_capture") is True,
                vision=ModelTierConfig(**(raw.get("vision") or {})),
                chat=ModelTierConfig(**(raw.get("chat") or {})),
                memory=ModelTierConfig(**(raw.get("memory") or {})),
            )
        except Exception:
            return CoDeskSettings()

    @property
    def settings(self) -> CoDeskSettings:
        return self._settings

    def update(self, patch: dict[str, Any]) -> CoDeskSettings:
        s = self._settings
        if "capture_mode" in patch and patch["capture_mode"] in {"pixel_only", "pixel_plus_ax"}:
            s.capture_mode = str(patch["capture_mode"])
        if "capture_interval_sec" in patch:
            s.capture_interval_sec = max(1.0, min(60.0, float(patch["capture_interval_sec"])))
        if "discard_raw_frames" in patch:
            s.discard_raw_frames = bool(patch["discard_raw_frames"])
        for key in ("allow_cloud", "resume_capture"):
            if isinstance(patch.get(key), bool):
                setattr(s, key, patch[key])
        if "memory_dir" in patch:
            s.memory_dir = str(patch["memory_dir"])
        for tier_name in ("vision", "chat", "memory"):
            tier_patch = patch.get(tier_name)
            if isinstance(tier_patch, dict):
                tier: ModelTierConfig = getattr(s, tier_name)
                if "provider" in tier_patch and tier_patch["provider"]:
                    tier.provider = str(tier_patch["provider"])
                if "base_url" in tier_patch and tier_patch["base_url"]:
                    tier.base_url = str(tier_patch["base_url"])
                if "model" in tier_patch and tier_patch["model"]:
                    tier.model = str(tier_patch["model"])
                if "api_key" in tier_patch and str(tier_patch["api_key"]).strip():
                    tier.api_key = str(tier_patch["api_key"]).strip()
        self.save()
        return s

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(self._settings.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        self.path.chmod(0o600)
