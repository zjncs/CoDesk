#!/usr/bin/env python3
"""Unified CLI entrypoint for CoDesk desktop companion server, demo replay, and daily report."""

from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import sys
import time
from typing import Any

# Ensure src/ is importable when invoked directly from the repo root.
_REPO_ROOT = Path(__file__).resolve().parent
_SRC_DIR = _REPO_ROOT / "src"
if _SRC_DIR.is_dir() and str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from PIL import Image, ImageDraw

from codesk.server.app import create_app
from codesk.server.hub import CoDeskHub


def _render_synthetic_frame(
    title: str,
    body_lines: list[str],
    accent_rgb: tuple[int, int, int],
    *,
    width: int = 960,
    height: int = 540,
) -> bytes:
    """Render a crisp synthetic desktop screenshot in memory (100% hardware-free)."""
    img = Image.new("RGB", (width, height), (246, 248, 252))
    draw = ImageDraw.Draw(img)
    # Header bar
    draw.rectangle([(0, 0), (width, 52)], fill=accent_rgb)
    draw.text((24, 18), title, fill=(255, 255, 255))
    # Content panel
    draw.rectangle([(36, 82), (width - 36, height - 36)], fill=(255, 255, 255), outline=(210, 218, 230), width=2)
    y = 110
    for line in body_lines:
        draw.text((56, y), line, fill=(30, 41, 59))
        y += 34
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def run_demo_replay(hub: CoDeskHub) -> dict[str, Any]:
    """Run a realistic synthetic multi-app desktop session into ``hub`` for instant verification."""
    hub.set_daily_goal("完成 FlashAttention 原理笔记与 PyTorch 核函数复现", target_minutes=90)
    hub.start_session(
        goal="完成 FlashAttention 原理笔记与 PyTorch 核函数复现",
        capture_mode=hub.get_state()["capture_mode"],
        strategy="study_notes",
    )

    static_img = _render_synthetic_frame(
        "PDF Reader - FlashAttention Paper (Static)",
        ["Section 3.1: Tiling & Online Softmax", "SRAM O(N^2 d^-1) HBM I/O reduction"],
        (37, 99, 235),
    )

    frames_spec: list[dict[str, Any]] = [
        {
            "active_sec": 0.0,
            "app_hint": "Preview",
            "window_title": "FlashAttention_2022.pdf",
            "ocr": "FlashAttention Online Softmax Tiling SRAM HBM IO complexity derivation",
            "img": _render_synthetic_frame(
                "Preview - FlashAttention_2022.pdf",
                [
                    "Algorithm 1: FlashAttention Forward Pass",
                    "Online Softmax rescaling: m_new = max(m_old, m_block)",
                    "SRAM Tiling avoids materializing N x N attention matrix in HBM",
                ],
                (37, 99, 235),
            ),
        },
        {
            "active_sec": 25.0,
            "app_hint": "VSCode",
            "window_title": "flash_attn_kernel.py",
            "ocr": "def online_softmax_tile(q_block, k_block, v_block): ValueError shape mismatch",
            "img": _render_synthetic_frame(
                "VSCode - flash_attn_kernel.py",
                [
                    "def online_softmax_tile(q_block, k_block, v_block):",
                    "    scores = q_block @ k_block.transpose(-1, -2)",
                    "    # Error: ValueError broadcasting mismatch on row_max",
                ],
                (15, 118, 110),
            ),
        },
        {
            "active_sec": 55.0,
            "app_hint": "Preview",
            "window_title": "FlashAttention_2022.pdf",
            "ocr": "FlashAttention Online Softmax row_max rescaling l_new formula verification",
            "img": _render_synthetic_frame(
                "Preview - FlashAttention_2022.pdf (Revisit)",
                [
                    "Re-checking Equation (4): l_new = exp(m_old - m_new) * l_old + rowsum(P)",
                    "O_new = diag(l_new)^-1 * (diag(l_old) * exp(m_old - m_new) * O_old + P * V)",
                ],
                (37, 99, 235),
            ),
        },
        {
            "active_sec": 90.0,
            "app_hint": "VSCode",
            "window_title": "flash_attn_kernel.py",
            "ocr": "Fixed Online Softmax rescaling factor exp(m_old - m_new); pytest flash_attn passed",
            "img": _render_synthetic_frame(
                "VSCode - flash_attn_kernel.py (Fixed)",
                [
                    "scale = torch.exp(m_old - m_new).unsqueeze(-1)",
                    "o_acc = o_acc * scale + p_block @ v_block",
                    "pytest tests/test_flash_attn.py -> 4 passed in 0.42s",
                ],
                (15, 118, 110),
            ),
        },
        # Static screen period (>= 60s identical pixels -> STATIC_SCREEN -> UNKNOWN)
        {
            "active_sec": 120.0,
            "app_hint": "Preview",
            "window_title": "FlashAttention_2022.pdf",
            "ocr": "FlashAttention Online Softmax Tiling SRAM",
            "img": static_img,
        },
        {
            "active_sec": 195.0,
            "app_hint": "Preview",
            "window_title": "FlashAttention_2022.pdf",
            "ocr": "FlashAttention Online Softmax Tiling SRAM",
            "img": static_img,
        },
    ]

    base_ts_ms = int(time.time() * 1000)
    for spec in frames_spec:
        hub.ingest_frame(
            image_bytes=spec["img"],
            active_sec=spec["active_sec"],
            timestamp_ms=base_ts_ms + int(spec["active_sec"] * 1000),
            app_hint=spec["app_hint"],
            window_title=spec["window_title"],
            injected_ocr=spec["ocr"],
        )

    end_res = hub.end_session()
    capsules = end_res.get("capsules", [])
    if capsules:
        first_id = capsules[0]["capsule_id"]
        hub.confirm_capsule(
            first_id,
            action="confirm",
            confirmed_stop_point="已完成 Online Softmax 分块缩放公式推导并通过核函数单测",
            next_step="补充 Backward Pass 重计算（recomputation）内存开销对比实验",
            preference_note="公式推导类笔记优先保留核心变量缩放关系与报错修复对照",
        )

    chat_res = hub.chat("刚才 Online Softmax 的分块缩放哪里最容易写错？")
    report = hub.get_daily_report()
    return {
        "session_id": end_res.get("session_id"),
        "capsule_count": len(capsules),
        "chat_reply": chat_res.get("reply", ""),
        "daily_report": report,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codesk",
        description="CoDesk — Desktop Companion Agent Server, Demo Replay & Daily Report CLI",
    )
    parser.add_argument(
        "--serve",
        "--web",
        dest="serve",
        action="store_true",
        help="Start the CoDesk FastAPI + WebSocket server (default port 8895).",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Host interface to bind when serving (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8895,
        help="Port to bind when serving (default: 8895).",
    )
    parser.add_argument(
        "--mode",
        choices=("pixel_only", "pixel_plus_ax"),
        default="pixel_plus_ax",
        help="Capture mode: pure screen pixels (pixel_only) or pixels + macOS frontmost app (pixel_plus_ax).",
    )
    parser.add_argument(
        "--strategy",
        choices=("auto", "study_notes", "work_stoppoint"),
        default="auto",
        help="Default companion strategy (default: auto).",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="SQLite database path (default: output/codesk.db; use ':memory:' for ephemeral runs).",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Writable directory for codesk.db, settings.json, and memory/ (used by packaged macOS app).",
    )
    parser.add_argument(
        "--live-capture",
        action="store_true",
        help="Enable real-time macOS desktop screen capture loop during active sessions.",
    )
    parser.add_argument(
        "--demo-replay",
        action="store_true",
        help="Run a realistic synthetic desktop session into the hub for instant verification.",
    )
    parser.add_argument(
        "--daily-report",
        action="store_true",
        help="Generate and print today's companion daily report.",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Output JSON instead of formatted Markdown for CLI commands.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir).expanduser().resolve() if args.data_dir else None
    if data_dir is not None:
        data_dir.mkdir(parents=True, exist_ok=True)

    if args.db is not None:
        db_path = args.db
    elif args.demo_replay and not args.serve:
        db_path = ":memory:"
    elif data_dir is not None:
        db_path = str(data_dir / "codesk.db")
    else:
        db_path = str(_REPO_ROOT / "output" / "codesk.db")

    hub_kwargs: dict[str, Any] = {
        "db_path": db_path,
        "capture_mode": args.mode,
        "strategy": args.strategy,
        "offline_capture": args.demo_replay or not args.live_capture,
    }
    if data_dir is not None:
        hub_kwargs["settings_path"] = data_dir / "settings.json"
        hub_kwargs["memory_dir"] = data_dir / "memory"

    hub = CoDeskHub(**hub_kwargs)

    if args.demo_replay:
        demo_out = run_demo_replay(hub)
        if not args.serve:
            if args.as_json:
                print(json.dumps(demo_out, ensure_ascii=False, indent=2))
            else:
                print(f"[CoDesk Demo Replay] session_id={demo_out['session_id']} capsules={demo_out['capsule_count']}")
                print(f"[Zero-Context Chat] {demo_out['chat_reply']}")
                print()
                print(demo_out["daily_report"]["markdown"])
            if not args.daily_report:
                return 0

    if args.daily_report and not args.serve:
        report = hub.get_daily_report()
        if args.as_json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(report["markdown"])
        return 0

    # Default to serving if --serve/--web was given or no CLI action flag was passed.
    if args.serve or (not args.demo_replay and not args.daily_report):
        import uvicorn

        app = create_app(hub)
        packaged = bool(os.environ.get("CODESK_APP_TOKEN"))
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning" if packaged else "info", access_log=not packaged)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
