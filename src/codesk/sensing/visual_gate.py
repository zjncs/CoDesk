"""Tiered Visual Sensing Gate (L0 skip -> L1 local OCR -> L2 threshold-triggered VLM)."""

from __future__ import annotations

from dataclasses import dataclass
import threading
from typing import Any


@dataclass(slots=True)
class VisualGateDecision:
    """Routing decision for a single captured desktop frame."""

    tier: str  # L0_SKIP | L1_OCR | L2_VLM
    reason: str
    diff_score: float
    ocr_chars: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier,
            "reason": self.reason,
            "diff_score": round(float(self.diff_score), 4),
            "ocr_chars": self.ocr_chars,
        }


class TieredVisualGate:
    """Two-layer visual sensing gate optimizing real-time responsiveness and effectiveness.

    - L0 (``L0_SKIP``): negligible pixel change (``diff_score < l1_diff_threshold``) -> skip OCR & VLM.
    - L1 (``L1_OCR``): normal text/code changes -> fast local Apple Vision OCR + frontmost app.
    - L2 (``L2_VLM``): high-value visual shift or OCR-sparse visual content (diagrams, formulas,
      UI/error screenshots) -> escalate a compressed keyframe to VLM under cooldown throttling.
    """

    def __init__(
        self,
        *,
        l1_diff_threshold: float = 0.03,
        vlm_diff_threshold: float = 0.22,
        vlm_force_diff_threshold: float = 0.35,
        ocr_sparse_diff_threshold: float = 0.08,
        min_ocr_chars: int = 28,
        cooldown_sec: float = 10.0,
    ) -> None:
        self.l1_diff_threshold = float(l1_diff_threshold)
        self.vlm_diff_threshold = float(vlm_diff_threshold)
        self.vlm_force_diff_threshold = float(vlm_force_diff_threshold)
        self.ocr_sparse_diff_threshold = float(ocr_sparse_diff_threshold)
        self.min_ocr_chars = int(min_ocr_chars)
        self.cooldown_sec = max(0.0, float(cooldown_sec))

        self._lock = threading.RLock()
        self._last_vlm_sec: float = -1e9
        self._last_app: str = ""
        self._last_window: str = ""
        self._total_frames: int = 0
        self._l0_skipped: int = 0
        self._l1_ocr_only: int = 0
        self._l2_vlm_calls: int = 0

    def reset(self) -> None:
        with self._lock:
            self._last_vlm_sec = -1e9
            self._last_app = ""
            self._last_window = ""

    def should_skip_l1(self, diff_score: float, *, force_vlm: bool = False) -> bool:
        """Fast pre-OCR check: skip OCR when pixel change is negligible."""
        if force_vlm:
            return False
        return float(diff_score) < self.l1_diff_threshold

    def evaluate(
        self,
        *,
        diff_score: float,
        active_sec: float,
        ocr_text: str,
        app_name: str = "",
        window_title: str = "",
        vlm_available: bool = False,
        force_vlm: bool = False,
        is_first_frame: bool = False,
    ) -> VisualGateDecision:
        """Decide whether a frame stays at L0/L1 or escalates to L2 VLM."""
        with self._lock:
            self._total_frames += 1
            d = float(diff_score)
            ocr_len = len((ocr_text or "").strip())
            app_changed = bool(app_name and self._last_app and app_name != self._last_app)
            win_changed = bool(window_title and self._last_window and window_title != self._last_window)
            if app_name:
                self._last_app = app_name
            if window_title:
                self._last_window = window_title

            if not force_vlm and not is_first_frame and d < self.l1_diff_threshold:
                self._l0_skipped += 1
                return VisualGateDecision(
                    tier="L0_SKIP",
                    reason="low_diff_skip",
                    diff_score=d,
                    ocr_chars=ocr_len,
                )

            if vlm_available:
                cooldown_ok = (float(active_sec) - self._last_vlm_sec) >= self.cooldown_sec
                if force_vlm:
                    self._last_vlm_sec = float(active_sec)
                    self._l2_vlm_calls += 1
                    return VisualGateDecision(
                        tier="L2_VLM",
                        reason="user_explicit",
                        diff_score=d,
                        ocr_chars=ocr_len,
                    )
                if cooldown_ok:
                    if d >= self.vlm_force_diff_threshold:
                        self._last_vlm_sec = float(active_sec)
                        self._l2_vlm_calls += 1
                        return VisualGateDecision(
                            tier="L2_VLM",
                            reason="major_visual_shift",
                            diff_score=d,
                            ocr_chars=ocr_len,
                        )
                    if d >= self.vlm_diff_threshold and (app_changed or win_changed or is_first_frame):
                        self._last_vlm_sec = float(active_sec)
                        self._l2_vlm_calls += 1
                        return VisualGateDecision(
                            tier="L2_VLM",
                            reason="high_diff_context_shift",
                            diff_score=d,
                            ocr_chars=ocr_len,
                        )
                    if d >= self.ocr_sparse_diff_threshold and ocr_len < self.min_ocr_chars:
                        self._last_vlm_sec = float(active_sec)
                        self._l2_vlm_calls += 1
                        return VisualGateDecision(
                            tier="L2_VLM",
                            reason="ocr_sparse_visual",
                            diff_score=d,
                            ocr_chars=ocr_len,
                        )

            self._l1_ocr_only += 1
            return VisualGateDecision(
                tier="L1_OCR",
                reason="ocr_sufficient" if vlm_available else "vlm_unconfigured",
                diff_score=d,
                ocr_chars=ocr_len,
            )

    def stats(self) -> dict[str, Any]:
        with self._lock:
            total = max(1, self._total_frames)
            return {
                "total_frames": self._total_frames,
                "l0_skipped": self._l0_skipped,
                "l1_ocr_only": self._l1_ocr_only,
                "l2_vlm_calls": self._l2_vlm_calls,
                "vlm_save_ratio": round(1.0 - (self._l2_vlm_calls / total), 4),
                "l1_diff_threshold": self.l1_diff_threshold,
                "vlm_diff_threshold": self.vlm_diff_threshold,
                "cooldown_sec": self.cooldown_sec,
            }
