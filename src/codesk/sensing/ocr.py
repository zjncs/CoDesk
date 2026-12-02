"""Local OCR engine supporting macOS Vision framework with graceful offline fallback."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import platform
import subprocess
import tempfile
import time
from typing import Any


@dataclass(slots=True)
class OCRResult:
    """Structured OCR output for a captured desktop frame."""

    text: str
    blocks: list[dict[str, Any]] = field(default_factory=list)
    engine: str = "offline_fallback"
    latency_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """Serialize OCR output to a JSON-compatible dictionary."""
        return {
            "text": self.text,
            "blocks": list(self.blocks),
            "engine": self.engine,
            "latency_ms": round(self.latency_ms, 2),
        }


class LocalOCREngine:
    """Extracts on-screen text locally via macOS Vision or offline fallback.

    In headless/CI/non-macOS environments or when ``offline_mode=True``, returns
    structured empty text (or caller-injected text for deterministic replay tests).
    """

    def __init__(
        self,
        languages: tuple[str, ...] = ("zh-Hans", "en-US"),
        offline_mode: bool = False,
    ) -> None:
        self.languages = languages
        self.offline_mode = offline_mode
        self._vision_available = self._probe_vision()
        self._swift_ocr_bin = self._locate_swift_ocr()

    def _locate_swift_ocr(self) -> Path | None:
        if platform.system() != "Darwin":
            return None
        import os

        env_bin = os.environ.get("CODESK_OCR_BIN", "").strip()
        if env_bin and Path(env_bin).is_file():
            return Path(env_bin)
        candidate = Path(__file__).resolve().parents[3] / "bin" / "codesk-ocr"
        if candidate.is_file():
            return candidate
        return None

    @property
    def vision_available(self) -> bool:
        """Whether macOS Vision bindings or native Swift Vision helper are available."""
        return (self._vision_available or self._swift_ocr_bin is not None) and not self.offline_mode

    def _probe_vision(self) -> bool:
        if platform.system() != "Darwin":
            return False
        try:
            import Vision  # type: ignore[import-not-found]
            import Foundation  # type: ignore[import-not-found]

            return hasattr(Vision, "VNRecognizeTextRequest") and hasattr(
                Foundation, "NSData"
            )
        except Exception:
            return False

    def extract(
        self,
        image_bytes: bytes,
        *,
        injected_text: str | None = None,
        injected_blocks: list[dict[str, Any]] | None = None,
    ) -> OCRResult:
        """Run OCR on ``image_bytes`` or return injected/empty structured output."""
        started = time.perf_counter()

        if injected_text is not None:
            blocks = list(injected_blocks) if injected_blocks is not None else [
                {"text": line.strip(), "confidence": 1.0}
                for line in injected_text.splitlines()
                if line.strip()
            ]
            elapsed = (time.perf_counter() - started) * 1000.0
            return OCRResult(
                text=injected_text.strip(),
                blocks=blocks,
                engine="injected",
                latency_ms=elapsed,
            )

        if not image_bytes or self.offline_mode or not self.vision_available:
            elapsed = (time.perf_counter() - started) * 1000.0
            return OCRResult(
                text="",
                blocks=[],
                engine="offline_fallback",
                latency_ms=elapsed,
            )

        if self._vision_available:
            return self._extract_macos_vision(image_bytes, started)
        if self._swift_ocr_bin is not None:
            return self._extract_via_swift_vision(image_bytes, started)
        return OCRResult(text="", blocks=[], engine="offline_fallback", latency_ms=0.0)

    def _extract_via_swift_vision(self, image_bytes: bytes, started: float) -> OCRResult:
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
                tmp.write(image_bytes)
                tmp_path = Path(tmp.name)
            proc = subprocess.run(
                [str(self._swift_ocr_bin), str(tmp_path)],
                capture_output=True,
                text=True,
                timeout=6,
                check=False,
            )
            elapsed = (time.perf_counter() - started) * 1000.0
            if proc.returncode == 0 and proc.stdout.strip():
                data = json.loads(proc.stdout.strip())
                clean_blocks = self._filter_ocr_blocks(list(data.get("blocks", [])))
                clean_text = "\n".join(b["text"] for b in clean_blocks) if clean_blocks else str(data.get("text", ""))
                return OCRResult(
                    text=clean_text,
                    blocks=clean_blocks,
                    engine="macos_swift_vision",
                    latency_ms=elapsed,
                )
            return OCRResult(text="", blocks=[], engine="macos_swift_vision_error", latency_ms=elapsed)
        except Exception:
            elapsed = (time.perf_counter() - started) * 1000.0
            return OCRResult(text="", blocks=[], engine="macos_swift_vision_error", latency_ms=elapsed)
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass

    @staticmethod
    def _filter_ocr_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Drop macOS menu bar / Dock chrome and low-confidence icon gibberish."""
        kept: list[dict[str, Any]] = []
        for b in blocks:
            txt = str(b.get("text", "")).strip()
            if not txt:
                continue
            conf = float(b.get("confidence", 1.0))
            if conf < 0.50:
                continue
            bbox = b.get("bbox")
            if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
                top_y = float(bbox[1])
                height = float(bbox[3])
                if top_y < 0.035 and height < 0.04:
                    continue
                if top_y > 0.945 and height < 0.05:
                    continue
            kept.append(b)
        kept.sort(
            key=lambda b: (
                round(float(b["bbox"][1]) / 0.018) if isinstance(b.get("bbox"), (list, tuple)) and len(b["bbox"]) == 4 else 0,
                float(b["bbox"][0]) if isinstance(b.get("bbox"), (list, tuple)) and len(b["bbox"]) == 4 else 0.0,
            )
        )
        return kept

    def _extract_macos_vision(
        self, image_bytes: bytes, started: float
    ) -> OCRResult:
        try:
            import Foundation  # type: ignore[import-not-found]
            import Vision  # type: ignore[import-not-found]

            ns_data = Foundation.NSData.dataWithBytes_length_(
                image_bytes, len(image_bytes)
            )
            handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(
                ns_data, None
            )
            request = Vision.VNRecognizeTextRequest.alloc().init()
            request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
            request.setUsesLanguageCorrection_(True)
            request.setRecognitionLanguages_(list(self.languages))

            success, _err = handler.performRequests_error_([request], None)
            if not success:
                elapsed = (time.perf_counter() - started) * 1000.0
                return OCRResult(
                    text="",
                    blocks=[],
                    engine="macos_vision_empty",
                    latency_ms=elapsed,
                )

            blocks: list[dict[str, Any]] = []
            lines: list[str] = []
            for obs in request.results() or []:
                candidates = obs.topCandidates_(1)
                if not candidates:
                    continue
                top = candidates[0]
                snippet = str(top.string()).strip()
                if not snippet:
                    continue
                conf = float(top.confidence())
                lines.append(snippet)
                box = obs.boundingBox()
                blocks.append({
                    "text": snippet,
                    "confidence": round(conf, 3),
                    "bbox": [
                        float(box.origin.x), 1.0 - float(box.origin.y + box.size.height),
                        float(box.size.width), float(box.size.height),
                    ],
                })

            elapsed = (time.perf_counter() - started) * 1000.0
            clean_blocks = self._filter_ocr_blocks(blocks)
            clean_text = "\n".join(b["text"] for b in clean_blocks) if clean_blocks else "\n".join(lines)
            return OCRResult(
                text=clean_text,
                blocks=clean_blocks,
                engine="macos_vision",
                latency_ms=elapsed,
            )
        except Exception:
            elapsed = (time.perf_counter() - started) * 1000.0
            return OCRResult(
                text="",
                blocks=[],
                engine="offline_fallback",
                latency_ms=elapsed,
            )
