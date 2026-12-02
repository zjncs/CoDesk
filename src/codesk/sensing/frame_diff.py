"""Pixel/patch visual change detection, static screen UNKNOWN detection, and bbox cropping."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import io
from typing import Tuple

import numpy as np
from PIL import Image

from codesk.sensing.screen_capture import CapturedFrame

BBox = Tuple[int, int, int, int]


@dataclass(slots=True)
class VisualChangeResult:
    """Result of comparing the current frame against the previous reference frame."""

    is_keyframe: bool
    is_static: bool
    diff_score: float
    changed_bbox: BBox | None
    static_duration_sec: float = 0.0

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable representation."""
        return {
            "is_keyframe": self.is_keyframe,
            "is_static": self.is_static,
            "diff_score": round(self.diff_score, 4),
            "changed_bbox": list(self.changed_bbox) if self.changed_bbox else None,
            "static_duration_sec": round(self.static_duration_sec, 3),
        }


class FrameDiffDetector:
    """Detects visual keyframes, static-screen UNKNOWN spans, and changed bounding boxes.

    Uses Pillow + NumPy normalized grayscale patch differences so it runs fast and
    deterministically without GPU or external vision libraries.
    """

    def __init__(
        self,
        keyframe_threshold: float = 0.035,
        static_diff_threshold: float = 0.008,
        static_threshold_sec: float = 120.0,
        downscale_size: tuple[int, int] = (160, 90),
        patch_delta_threshold: float = 0.08,
    ) -> None:
        self.keyframe_threshold = float(keyframe_threshold)
        self.static_diff_threshold = float(static_diff_threshold)
        self.static_threshold_sec = float(static_threshold_sec)
        self.downscale_size = downscale_size
        self.patch_delta_threshold = float(patch_delta_threshold)

        self._prev_gray: np.ndarray | None = None
        self._ref_keyframe_gray: np.ndarray | None = None
        self._last_change_sec: float | None = None
        self._last_size: tuple[int, int] = (0, 0)

    def reset(self) -> None:
        """Reset internal reference state between sessions."""
        self._prev_gray = None
        self._ref_keyframe_gray = None
        self._last_change_sec = None
        self._last_size = (0, 0)

    def analyze(self, frame: CapturedFrame) -> VisualChangeResult:
        """Compare ``frame`` to the previous frame and classify keyframe vs static."""
        arr, orig_size = self._decode_downscaled_gray(frame.image_bytes)
        if arr is None:
            return VisualChangeResult(
                is_keyframe=False,
                is_static=False,
                diff_score=0.0,
                changed_bbox=None,
                static_duration_sec=0.0,
            )

        if self._prev_gray is None:
            self._prev_gray = arr
            self._ref_keyframe_gray = arr
            self._last_change_sec = frame.active_sec
            self._last_size = orig_size
            w, h = orig_size
            return VisualChangeResult(
                is_keyframe=True,
                is_static=False,
                diff_score=1.0,
                changed_bbox=(0, 0, w, h) if w > 0 and h > 0 else None,
                static_duration_sec=0.0,
            )

        delta_prev = np.abs(arr - self._prev_gray)
        delta_ref = np.abs(arr - self._ref_keyframe_gray) if self._ref_keyframe_gray is not None else delta_prev
        delta = np.maximum(delta_prev, delta_ref)
        mean_diff = float(np.mean(delta))
        changed_mask = delta >= self.patch_delta_threshold
        changed_ratio = float(np.mean(changed_mask))

        # 4x4 local grid peak diff catches white-background PPT flips & terminal updates
        h_g, w_g = changed_mask.shape
        tile_h, tile_w = max(1, h_g // 4), max(1, w_g // 4)
        max_tile_ratio = 0.0
        for r in range(4):
            for c in range(4):
                tile = changed_mask[r * tile_h : (r + 1) * tile_h, c * tile_w : (c + 1) * tile_w]
                if tile.size:
                    tr = float(np.mean(tile))
                    if tr > max_tile_ratio:
                        max_tile_ratio = tr

        diff_score = min(1.0, max(mean_diff, changed_ratio * 0.85, max_tile_ratio * 0.35))

        bbox = self._compute_changed_bbox(changed_mask, orig_size)
        is_keyframe = diff_score >= self.keyframe_threshold
        if is_keyframe:
            self._ref_keyframe_gray = arr

        if diff_score > self.static_diff_threshold:
            self._last_change_sec = frame.active_sec
            static_duration = 0.0
            is_static = False
        else:
            ref_sec = (
                self._last_change_sec
                if self._last_change_sec is not None
                else frame.active_sec
            )
            static_duration = max(0.0, frame.active_sec - ref_sec)
            is_static = static_duration >= self.static_threshold_sec

        self._prev_gray = arr
        self._last_size = orig_size

        return VisualChangeResult(
            is_keyframe=is_keyframe,
            is_static=is_static,
            diff_score=diff_score,
            changed_bbox=bbox if is_keyframe or diff_score > self.static_diff_threshold else None,
            static_duration_sec=static_duration,
        )

    def crop_evidence_slice(
        self,
        image_bytes: bytes,
        bbox: BBox | None,
        *,
        padding_px: int = 16,
        max_width: int = 640,
        jpeg_quality: int = 80,
    ) -> tuple[bytes, str]:
        """Crop the changed region (with padding) and return ``(jpeg_bytes, base64_str)``."""
        if not image_bytes:
            return b"", ""
        try:
            with Image.open(io.BytesIO(image_bytes)) as img:
                rgb = img.convert("RGB")
                w, h = rgb.size
                if bbox is not None:
                    x1, y1, x2, y2 = bbox
                    cx1 = max(0, x1 - padding_px)
                    cy1 = max(0, y1 - padding_px)
                    cx2 = min(w, x2 + padding_px)
                    cy2 = min(h, y2 + padding_px)
                    if cx2 > cx1 + 4 and cy2 > cy1 + 4:
                        rgb = rgb.crop((cx1, cy1, cx2, cy2))
                if rgb.width > max_width and rgb.width > 0:
                    scale = max_width / float(rgb.width)
                    new_h = max(1, int(rgb.height * scale))
                    rgb = rgb.resize((max_width, new_h), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=jpeg_quality)
                cropped_bytes = buf.getvalue()
                return cropped_bytes, base64.b64encode(cropped_bytes).decode("ascii")
        except Exception:
            return b"", ""

    def _decode_downscaled_gray(
        self, image_bytes: bytes
    ) -> tuple[np.ndarray | None, tuple[int, int]]:
        if not image_bytes:
            return None, (0, 0)
        try:
            with Image.open(io.BytesIO(image_bytes)) as img:
                orig_size = img.size
                gray = img.convert("L").resize(
                    self.downscale_size, Image.Resampling.BILINEAR
                )
                arr = np.asarray(gray, dtype=np.float32) / 255.0
                return arr, orig_size
        except Exception:
            return None, (0, 0)

    def _compute_changed_bbox(
        self, changed_mask: np.ndarray, orig_size: tuple[int, int]
    ) -> BBox | None:
        ys, xs = np.where(changed_mask)
        if ys.size == 0 or xs.size == 0:
            return None
        orig_w, orig_h = orig_size
        small_w, small_h = self.downscale_size
        if orig_w <= 0 or orig_h <= 0:
            return None
        scale_x = orig_w / float(small_w)
        scale_y = orig_h / float(small_h)
        x1 = max(0, int(np.floor(float(xs.min()) * scale_x)))
        y1 = max(0, int(np.floor(float(ys.min()) * scale_y)))
        x2 = min(orig_w, int(np.ceil(float(xs.max() + 1) * scale_x)))
        y2 = min(orig_h, int(np.ceil(float(ys.max() + 1) * scale_y)))
        if x2 <= x1 or y2 <= y1:
            return None
        return (x1, y1, x2, y2)
