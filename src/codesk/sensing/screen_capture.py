"""Screen capture service with macOS live capture and offline frame injection."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import io
import platform
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Deque

from PIL import Image


@dataclass(slots=True)
class CapturedFrame:
    """A single screen frame captured from a display/window or injected offline."""

    timestamp_ms: int
    active_sec: float
    image_bytes: bytes
    width: int
    height: int
    source_id: str = "display:main"

    def to_metadata_dict(self) -> dict[str, int | float | str]:
        """Return JSON-safe metadata excluding raw pixel bytes."""
        return {
            "timestamp_ms": self.timestamp_ms,
            "active_sec": round(self.active_sec, 3),
            "width": self.width,
            "height": self.height,
            "source_id": self.source_id,
            "byte_size": len(self.image_bytes),
        }


class ScreenCaptureService:
    """Captures user-selected display/window frames or replays injected frames offline.

    When ``offline_mode`` is True (or no macOS capture binary is available), the service
    never invokes OS capture tools and serves injected frames cleanly for tests/replays.
    """

    def __init__(
        self,
        source_id: str = "display:main",
        display_index: int = 1,
        window_id: int | None = None,
        offline_mode: bool = False,
        jpeg_quality: int = 82,
    ) -> None:
        self.source_id = source_id
        self.display_index = display_index
        self.window_id = window_id
        self.offline_mode = offline_mode
        self.jpeg_quality = jpeg_quality
        self._injected: Deque[CapturedFrame] = deque()

    def inject_frame(
        self,
        image_bytes: bytes,
        *,
        active_sec: float,
        timestamp_ms: int | None = None,
        width: int | None = None,
        height: int | None = None,
        source_id: str | None = None,
    ) -> CapturedFrame:
        """Enqueue a synthetic or recorded frame for deterministic offline replay."""
        ts_ms = timestamp_ms if timestamp_ms is not None else int(time.time() * 1000)
        resolved_w, resolved_h = width, height
        if (resolved_w is None or resolved_h is None) and image_bytes:
            try:
                with Image.open(io.BytesIO(image_bytes)) as img:
                    resolved_w, resolved_h = img.size
            except Exception:
                resolved_w = resolved_w or 0
                resolved_h = resolved_h or 0
        frame = CapturedFrame(
            timestamp_ms=ts_ms,
            active_sec=float(active_sec),
            image_bytes=image_bytes,
            width=int(resolved_w or 0),
            height=int(resolved_h or 0),
            source_id=source_id or self.source_id,
        )
        self._injected.append(frame)
        return frame

    def push_frame(self, frame: CapturedFrame) -> None:
        """Push a pre-constructed ``CapturedFrame`` into the offline queue."""
        self._injected.append(frame)

    def pending_injected_count(self) -> int:
        """Return the number of queued offline frames."""
        return len(self._injected)

    def capture(self, active_sec: float = 0.0) -> CapturedFrame | None:
        """Capture one frame from the injected queue or live macOS display/window."""
        if self._injected:
            return self._injected.popleft()
        if self.offline_mode:
            return None
        if platform.system() != "Darwin":
            return None
        return self._capture_macos(active_sec=active_sec)

    def _capture_macos(self, active_sec: float) -> CapturedFrame | None:
        """Invoke macOS ``screencapture`` (preferred) or ``ffmpeg`` to grab one frame."""
        screencapture_bin = shutil.which("screencapture")
        if screencapture_bin:
            return self._capture_via_screencapture(screencapture_bin, active_sec)
        ffmpeg_bin = shutil.which("ffmpeg")
        if ffmpeg_bin:
            return self._capture_via_ffmpeg(ffmpeg_bin, active_sec)
        return None

    def _capture_via_screencapture(
        self, binary: str, active_sec: float
    ) -> CapturedFrame | None:
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            cmd = [binary, "-x", "-t", "jpg"]
            if self.window_id is not None:
                cmd.extend(["-l", str(self.window_id)])
            else:
                cmd.extend(["-D", str(self.display_index)])
            cmd.append(str(tmp_path))
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=5,
                check=False,
            )
            if proc.returncode != 0 or not tmp_path.exists():
                return None
            raw_bytes = tmp_path.read_bytes()
            if not raw_bytes:
                return None
            with Image.open(io.BytesIO(raw_bytes)) as img:
                width, height = img.size
            return CapturedFrame(
                timestamp_ms=int(time.time() * 1000),
                active_sec=float(active_sec),
                image_bytes=raw_bytes,
                width=width,
                height=height,
                source_id=(
                    f"window:{self.window_id}"
                    if self.window_id is not None
                    else self.source_id
                ),
            )
        except Exception:
            return None
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def _capture_via_ffmpeg(
        self, binary: str, active_sec: float
    ) -> CapturedFrame | None:
        try:
            cmd = [
                binary,
                "-y",
                "-f",
                "avfoundation",
                "-i",
                f"{self.display_index}:none",
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "mjpeg",
                "-",
            ]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=6,
                check=False,
            )
            if proc.returncode != 0 or not proc.stdout:
                return None
            with Image.open(io.BytesIO(proc.stdout)) as img:
                width, height = img.size
            return CapturedFrame(
                timestamp_ms=int(time.time() * 1000),
                active_sec=float(active_sec),
                image_bytes=proc.stdout,
                width=width,
                height=height,
                source_id=self.source_id,
            )
        except Exception:
            return None
