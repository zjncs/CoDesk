"""Tests for TieredVisualGate (L0 skip -> L1 local OCR -> L2 threshold VLM) and Harness integration."""

from __future__ import annotations

import io
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from codesk.core.harness import AgentHarness
from codesk.sensing.screen_capture import CapturedFrame
from codesk.sensing.visual_gate import TieredVisualGate
from codesk.server.app import create_app
from codesk.server.hub import CoDeskHub


def _fake_jpg(color: tuple[int, int, int], label: str) -> bytes:
    img = Image.new("RGB", (320, 180), color)
    ImageDraw.Draw(img).text((16, 16), label, fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80)
    return buf.getvalue()


def test_tiered_visual_gate_l0_l1_l2_and_cooldown() -> None:
    gate = TieredVisualGate(
        l1_diff_threshold=0.03,
        vlm_diff_threshold=0.22,
        ocr_sparse_diff_threshold=0.08,
        min_ocr_chars=28,
        cooldown_sec=20.0,
    )

    # 1. First frame with rich OCR and moderate diff -> L1_OCR
    d1 = gate.evaluate(
        diff_score=0.12,
        active_sec=0.0,
        ocr_text="def train_model(x): return x * 2 # plenty of local OCR text",
        app_name="Code",
        window_title="train.py",
        vlm_available=True,
        is_first_frame=True,
    )
    assert d1.tier == "L1_OCR"

    # 2. Negligible pixel diff -> L0_SKIP (no OCR, no VLM)
    d2 = gate.evaluate(
        diff_score=0.008,
        active_sec=5.0,
        ocr_text="",
        app_name="Code",
        window_title="train.py",
        vlm_available=True,
    )
    assert d2.tier == "L0_SKIP"
    assert d2.reason == "low_diff_skip"

    # 3. High diff + app switch -> escalates to L2_VLM
    d3 = gate.evaluate(
        diff_score=0.28,
        active_sec=10.0,
        ocr_text="FlashAttention Figure 2 tiling diagram",
        app_name="Preview",
        window_title="paper.pdf",
        vlm_available=True,
    )
    assert d3.tier == "L2_VLM"
    assert d3.reason == "high_diff_context_shift"

    # 4. Another high diff 5s later (within 20s cooldown) -> stays at L1_OCR
    d4 = gate.evaluate(
        diff_score=0.40,
        active_sec=15.0,
        ocr_text="Terminal pytest output running tests",
        app_name="Terminal",
        window_title="zsh",
        vlm_available=True,
    )
    assert d4.tier == "L1_OCR"

    # 5. After cooldown expires, OCR-sparse visual frame (diagram/formula) -> L2_VLM
    d5 = gate.evaluate(
        diff_score=0.12,
        active_sec=35.0,
        ocr_text="Fig 3",
        app_name="Figma",
        window_title="Architecture",
        vlm_available=True,
    )
    assert d5.tier == "L2_VLM"
    assert d5.reason == "ocr_sparse_visual"

    stats = gate.stats()
    assert stats["total_frames"] == 5
    assert stats["l0_skipped"] == 1
    assert stats["l1_ocr_only"] == 2
    assert stats["l2_vlm_calls"] == 2
    assert stats["vlm_save_ratio"] == 0.6


def test_harness_l2_vlm_enriches_event_and_state_exposes_visual_gate(tmp_path: Path) -> None:
    vlm_calls: list[tuple[str, str]] = []

    def fake_vlm(image_bytes: bytes, *, app_name: str = "", window_title: str = "", ocr_snippet: str = "", goal_title: str = "") -> str:
        vlm_calls.append((app_name, window_title))
        return "检测到红色报错弹窗与架构流程图节点 A->B"

    harness = AgentHarness(
        vision_analyzer=fake_vlm,
        vision_available_fn=lambda: True,
        visual_gate=TieredVisualGate(cooldown_sec=20.0),
        async_vlm=False,
    )
    hub = CoDeskHub(
        db_path=":memory:",
        offline_capture=True,
        harness=harness,
        settings_path=tmp_path / "settings.json",
        memory_dir=tmp_path / "memory",
    )
    client = TestClient(create_app(hub))
    client.post("/api/session/start", json={"goal": "分层视觉联调", "capture_mode": "pixel_plus_ax"})

    # Frame 1: big initial frame with sparse OCR -> triggers L2 VLM
    img1 = _fake_jpg((10, 20, 60), "Diagram")
    ev1, _, _ = harness.ingest_frame(
        hub.get_state()["session_id"],
        CapturedFrame(timestamp_ms=1000_000, active_sec=2.0, image_bytes=img1, width=320, height=180),
        app_hint="Preview",
        window_title="arch.pdf",
        injected_ocr="Fig 1",
    )
    assert len(vlm_calls) == 1
    assert ev1.ocr_text == "Fig 1"
    assert ev1.visual_summary == "检测到红色报错弹窗与架构流程图节点 A->B"

    # Frame 2: identical pixels -> L0_SKIP, no second VLM call
    harness.ingest_frame(
        hub.get_state()["session_id"],
        CapturedFrame(timestamp_ms=1004_000, active_sec=6.0, image_bytes=img1, width=320, height=180),
        app_hint="Preview",
        window_title="arch.pdf",
    )
    assert len(vlm_calls) == 1

    st = client.get("/api/state").json()
    assert st["visual_gate"]["l2_vlm_calls"] == 1
    assert st["visual_gate"]["l0_skipped"] == 1


def test_grid_peak_diff_catches_white_ppt_slide_flip_and_passes_timestamp_and_prev_state() -> None:
    from codesk.sensing.frame_diff import FrameDiffDetector

    # 1. White-background PPT slide where only one local block changes (~3% of full screen)
    def _slide(box_color: tuple[int, int, int]) -> bytes:
        img = Image.new("RGB", (320, 180), (255, 255, 255))
        ImageDraw.Draw(img).rectangle([(20, 20), (85, 55)], fill=box_color)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=90)
        return buf.getvalue()

    det = FrameDiffDetector()
    f1 = CapturedFrame(timestamp_ms=1000_000, active_sec=0.0, image_bytes=_slide((255, 255, 255)), width=320, height=180)
    f2 = CapturedFrame(timestamp_ms=1005_000, active_sec=5.0, image_bytes=_slide((20, 20, 20)), width=320, height=180)
    det.analyze(f1)
    r2 = det.analyze(f2)
    assert r2.is_keyframe is True
    assert r2.diff_score >= 0.08

    # 2. Verify Harness passes clock_str, active_sec, elapsed_since_prev_sec, and prev_visual_summary
    seen_calls: list[dict] = []

    def tracking_vlm(image_bytes: bytes, **kwargs) -> str:
        seen_calls.append(kwargs)
        return f"第{len(seen_calls)}次看图：{kwargs.get('window_title')}"

    harness = AgentHarness(
        vision_analyzer=tracking_vlm,
        vision_available_fn=lambda: True,
        visual_gate=TieredVisualGate(cooldown_sec=5.0),
        async_vlm=False,
    )
    harness.ingest_frame("s_ts", f1, app_hint="Keynote", window_title="Slide 1")
    harness.ingest_frame(
        "s_ts",
        CapturedFrame(timestamp_ms=1012_000, active_sec=12.0, image_bytes=_slide((20, 20, 20)), width=320, height=180),
        app_hint="Keynote",
        window_title="Slide 2",
    )
    assert len(seen_calls) == 2
    assert seen_calls[0]["prev_visual_summary"] == ""
    assert seen_calls[0]["clock_str"]
    assert seen_calls[1]["prev_visual_summary"] == "第1次看图：Slide 1"
    assert seen_calls[1]["elapsed_since_prev_sec"] == 12.0
