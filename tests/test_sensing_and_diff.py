"""Hardware-free tests for CoDesk sensing layer: capture, frame diff, bbox crop, OCR, AX."""

from __future__ import annotations

import base64
import io

from PIL import Image, ImageDraw

from codesk.sensing.ax_tree import AXWindowSnapshot, MacAXExtractor
from codesk.sensing.frame_diff import FrameDiffDetector
from codesk.sensing.ocr import LocalOCREngine
from codesk.sensing.screen_capture import CapturedFrame, ScreenCaptureService


def _make_png_bytes(
    width: int = 320,
    height: int = 180,
    bg: tuple[int, int, int] = (240, 240, 240),
    rect: tuple[int, int, int, int] | None = None,
    rect_color: tuple[int, int, int] = (20, 40, 200),
) -> bytes:
    img = Image.new("RGB", (width, height), bg)
    if rect is not None:
        draw = ImageDraw.Draw(img)
        draw.rectangle(rect, fill=rect_color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_screen_capture_offline_injection_roundtrip() -> None:
    svc = ScreenCaptureService(offline_mode=True, source_id="display:test")
    assert svc.capture() is None

    raw = _make_png_bytes(320, 180)
    injected = svc.inject_frame(raw, active_sec=12.5, timestamp_ms=1000)
    assert injected.width == 320
    assert injected.height == 180
    assert svc.pending_injected_count() == 1

    popped = svc.capture(active_sec=12.5)
    assert popped is not None
    assert popped.timestamp_ms == 1000
    assert popped.source_id == "display:test"
    meta = popped.to_metadata_dict()
    assert meta["width"] == 320
    assert meta["byte_size"] == len(raw)
    assert svc.capture() is None


def test_frame_diff_keyframe_bbox_and_static_unknown() -> None:
    detector = FrameDiffDetector(
        keyframe_threshold=0.035,
        static_diff_threshold=0.008,
        static_threshold_sec=60.0,
    )

    base_bytes = _make_png_bytes(320, 180, bg=(245, 245, 245))
    f1 = CapturedFrame(1000, 0.0, base_bytes, 320, 180)
    r1 = detector.analyze(f1)
    assert r1.is_keyframe is True
    assert r1.is_static is False
    assert r1.changed_bbox == (0, 0, 320, 180)

    # Identical frame below static_threshold_sec -> not keyframe, not static yet.
    f2 = CapturedFrame(31000, 30.0, base_bytes, 320, 180)
    r2 = detector.analyze(f2)
    assert r2.is_keyframe is False
    assert r2.is_static is False
    assert r2.static_duration_sec == 30.0

    # Identical frame reaching static_threshold_sec -> STATIC_SCREEN -> UNKNOWN.
    f3 = CapturedFrame(66000, 65.0, base_bytes, 320, 180)
    r3 = detector.analyze(f3)
    assert r3.is_keyframe is False
    assert r3.is_static is True
    assert r3.static_duration_sec >= 60.0
    assert r3.changed_bbox is None

    # Significant localized change in lower-right quadrant -> keyframe + valid bbox.
    changed_bytes = _make_png_bytes(
        320, 180, bg=(245, 245, 245), rect=(180, 90, 300, 165), rect_color=(10, 10, 10)
    )
    f4 = CapturedFrame(71000, 70.0, changed_bytes, 320, 180)
    r4 = detector.analyze(f4)
    assert r4.is_keyframe is True
    assert r4.is_static is False
    assert r4.static_duration_sec == 0.0
    assert r4.changed_bbox is not None
    x1, y1, x2, y2 = r4.changed_bbox
    assert x1 >= 150 and y1 >= 70
    assert x2 <= 320 and y2 <= 180
    assert x2 > x1 and y2 > y1

    # Cropping evidence slice produces valid base64 JPEG smaller than full frame.
    cropped_bytes, cropped_b64 = detector.crop_evidence_slice(
        changed_bytes, r4.changed_bbox, padding_px=8, max_width=240
    )
    assert cropped_bytes
    assert base64.b64decode(cropped_b64) == cropped_bytes
    with Image.open(io.BytesIO(cropped_bytes)) as cropped_img:
        assert cropped_img.format == "JPEG"
        assert cropped_img.width <= 240
        assert cropped_img.width < 320

    # Reset clears state so next frame is treated as initial keyframe again.
    detector.reset()
    r5 = detector.analyze(f1)
    assert r5.is_keyframe is True


def test_local_ocr_engine_offline_and_injected_safety() -> None:
    ocr = LocalOCREngine(offline_mode=True)
    assert ocr.vision_available is False

    res_empty = ocr.extract(_make_png_bytes())
    assert res_empty.text == ""
    assert res_empty.blocks == []
    assert res_empty.engine == "offline_fallback"

    res_inj = ocr.extract(
        b"",
        injected_text="Transformer Attention\nScaled Dot-Product\n",
    )
    assert res_inj.engine == "injected"
    assert "Transformer Attention" in res_inj.text
    assert len(res_inj.blocks) == 2


def test_mac_ax_extractor_offline_and_toggle_safety() -> None:
    # Disabled by default (pixel_only mode) -> always returns available=False even with injected snapshot.
    ax_disabled = MacAXExtractor(enabled=False)
    sample = AXWindowSnapshot(
        app_name="VSCode",
        window_title="workspace_graph.py",
        focused_text="def compile(self):",
        tree_summary="AXWindow:workspace_graph.py",
        available=True,
    )
    snap_off = ax_disabled.capture_snapshot(injected=sample)
    assert snap_off.available is False

    # Enabled (pixel_plus_ax mode) -> returns injected snapshot cleanly without OS calls.
    ax_enabled = MacAXExtractor(enabled=True)
    snap_on = ax_enabled.capture_snapshot(injected=sample)
    assert snap_on.available is True
    assert snap_on.app_name == "VSCode"
    assert snap_on.window_title == "workspace_graph.py"
