"""CoDesk CLI: run live desktop recording, synthetic 3-stage demo, or offline ablation."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from PIL import Image, ImageDraw

from codesk.adapters.llm import OpenAICompatibleVerbalizer
from codesk.core.cognitive_gap import PersonalKnowledgeStore
from codesk.core.privacy import apply_privacy_gate, hard_delete_raw_frames
from codesk.core.semantic_diff import build_semantic_diff_capsules, render_capsules_markdown
from codesk.core.workspace_graph import compile_workspace_graph, extract_key_terms
from codesk.models import BBox, OCRBlock, ScenarioMode, ScreenFrame, SensingMode
from codesk.sensing.screen_capture import CaptureConfig, DesktopScreenRecorder


def _make_demo_frame(
    path: Path,
    *,
    bg: tuple[int, int, int],
    accent: tuple[int, int, int],
    header: str,
    body: str,
    box: BBox,
) -> None:
    im = Image.new("RGB", (960, 540), bg)
    draw = ImageDraw.Draw(im)
    draw.rectangle((0, 0, 960, 52), fill=(18, 24, 38))
    draw.rectangle(box.to_tuple(), fill=accent, outline=(56, 189, 248), width=3)
    draw.text((20, 18), header, fill=(240, 244, 255))
    draw.text((box.x + 14, box.y + 18), body, fill=(255, 255, 255))
    im.save(path, format="JPEG", quality=85)


def run_demo(out_dir: Path) -> None:
    """Run a realistic end-to-end synthetic 12-minute study session showing all 3 stages + ablation."""
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_dir = out_dir / "raw_frames"
    raw_dir.mkdir(parents=True, exist_ok=True)
    slices_dir = out_dir / "slices"

    # Build a realistic multi-app study trajectory:
    # 1) Familiar baseline slide (cross_entropy) -> should be down-weighted by Stage 2
    # 2) Core struggle loop: Lecture reverse_kl formula <-> Web kl_divergence <-> train.py mode_collapse
    # 3) Brief glance noise (wechat_promo / shopping_banner, 4s single visit) -> folded by Stage 1
    # 4) Static screen for 110s -> preserved as explicit UNKNOWN
    specs = [
        # (active_sec, filename, bg, accent, header, ocr_text, diff_ratio, is_static_unknown, box)
        (0.0, "f01.jpg", (22, 26, 36), (40, 55, 80), "Slide 1: Cross Entropy Basics",
         "cross_entropy softmax baseline classification loss", 1.0, False, BBox(80, 90, 420, 180)),
        (10.0, "f02.jpg", (22, 26, 36), (40, 55, 80), "Slide 1: Cross Entropy Basics",
         "cross_entropy softmax baseline classification loss", 0.01, False, BBox(80, 90, 420, 180)),
        (25.0, "f03.jpg", (15, 23, 42), (30, 64, 110), "Lecture 14:20 Reverse KL",
         "reverse_kl divergence mode_collapse variational_inference formula", 0.42, False, BBox(120, 110, 520, 220)),
        (60.0, "f04.jpg", (15, 23, 42), (35, 72, 120), "Lecture 14:20 Reverse KL",
         "reverse_kl divergence mode_collapse variational_inference formula", 0.15, False, BBox(120, 110, 520, 220)),
        (95.0, "f05.jpg", (28, 22, 46), (68, 42, 112), "Web: KL Divergence Asymmetry",
         "kl_asymmetry reverse_kl zero_forcing forward_kl mean_seeking", 0.55, False, BBox(160, 130, 540, 210)),
        (130.0, "f06.jpg", (28, 22, 46), (72, 46, 118), "Web: KL Divergence Asymmetry",
         "kl_asymmetry reverse_kl zero_forcing forward_kl mean_seeking", 0.14, False, BBox(160, 130, 540, 210)),
        # Brief 3s glance noise (single visit)
        (134.0, "f07.jpg", (60, 20, 28), (120, 35, 45), "Shopping Promo Banner",
         "flash_sale coupon_promo shopping_banner discount_banner", 0.72, False, BBox(50, 80, 300, 120)),
        # Return to lecture & cross-reference with train.py
        (138.0, "f08.jpg", (15, 23, 42), (35, 72, 120), "Lecture 14:20 Reverse KL",
         "reverse_kl divergence mode_collapse variational_inference formula", 0.61, False, BBox(120, 110, 520, 220)),
        (180.0, "f09.jpg", (12, 34, 30), (20, 82, 68), "VSCode: train.py:82",
         "train.py kl_penalty mode_collapse reverse_kl gradient_clip", 0.58, False, BBox(100, 140, 580, 240)),
        (230.0, "f10.jpg", (12, 34, 30), (24, 90, 74), "VSCode: train.py:82",
         "train.py kl_penalty mode_collapse reverse_kl gradient_clip", 0.22, False, BBox(100, 140, 580, 240)),
        (265.0, "f11.jpg", (28, 22, 46), (72, 46, 118), "Web: KL Divergence Asymmetry",
         "kl_asymmetry reverse_kl zero_forcing forward_kl mean_seeking", 0.50, False, BBox(160, 130, 540, 210)),
        (300.0, "f12.jpg", (12, 34, 30), (24, 90, 74), "VSCode: train.py:82",
         "train.py kl_penalty mode_collapse reverse_kl gradient_clip", 0.48, False, BBox(100, 140, 580, 240)),
        # Static screen for 110s -> explicit UNKNOWN
        (310.0, "f13.jpg", (12, 34, 30), (24, 90, 74), "Static Screen", "", 0.0, True, BBox(100, 140, 580, 240)),
        (420.0, "f14.jpg", (12, 34, 30), (24, 90, 74), "Static Screen", "", 0.0, True, BBox(100, 140, 580, 240)),
    ]

    frames: list[ScreenFrame] = []
    base_wall = time.time() - 420.0
    for idx, (sec, fname, bg, acc, hdr, ocr_text, diff_r, is_unk, box) in enumerate(specs, start=1):
        img_path = raw_dir / fname
        _make_demo_frame(img_path, bg=bg, accent=acc, header=hdr, body=ocr_text or "(static)", box=box)
        blocks = [OCRBlock(text=ocr_text, bbox=box, confidence=0.95)] if ocr_text else []
        frames.append(
            ScreenFrame(
                frame_id=f"f_{idx:03d}",
                ts_wall=base_wall + sec,
                active_sec=sec,
                image_path=str(img_path),
                width=960,
                height=540,
                diff_ratio=diff_r,
                changed_boxes=[box] if diff_r > 0.03 else [],
                is_static_unknown=is_unk,
                ocr_blocks=blocks,
                ocr_text=ocr_text,
            )
        )

    goal = "搞懂 reverse_kl 导致的 mode_collapse 并在 train.py 中修正"
    ks = PersonalKnowledgeStore(out_dir / "knowledge_store.json")
    ks.set_familiar(["cross_entropy", "softmax", "baseline", "classification", "loss"], mastery=0.92)

    graph = compile_workspace_graph(frames)
    ks.score_graph_cognitive_gap(graph, goal_terms=extract_key_terms(goal))
    capsules = build_semantic_diff_capsules(
        graph, goal=goal, scenario="study_notes", slices_dir=slices_dir, max_capsules=3
    )

    md = render_capsules_markdown(capsules, goal=goal, scenario="study_notes", total_active_sec=graph.total_active_sec)
    (out_dir / "capsules.md").write_text(md, encoding="utf-8")
    (out_dir / "workspace_graph.json").write_text(json.dumps(graph.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    # Run priority offline ablation
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from eval.ablation_runner import run_priority_ablation

    ablation = run_priority_ablation(
        frames,
        goal=goal,
        target_terms=["reverse_kl", "mode_collapse", "kl_asymmetry", "zero_forcing", "kl_penalty", "variational_inference"],
        noise_terms=["flash_sale", "coupon_promo", "shopping_banner"],
        familiar_terms=["cross_entropy", "softmax", "classification"],
        scenario="study_notes",
    )
    (out_dir / "ablation.json").write_text(
        json.dumps([m.to_dict() for m in ablation], ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(md)
    print("=== Priority Ablation (S1 vs S2 vs Direct-Prompt vs CoDesk C1) ===")
    for m in ablation:
        print(
            f"- {m.condition:26s} | recall={m.target_term_recall:.2f} | "
            f"noise_leak={m.noise_leakage_rate:.2f} | familiar_leak={m.familiar_leakage_rate:.2f} | "
            f"loops={m.causal_loop_count} | compression={m.compression_ratio:.2f}"
        )


def run_live_record(args: argparse.Namespace) -> None:
    out_dir = Path(args.out)
    raw_dir = out_dir / "raw_frames"
    slices_dir = out_dir / "slices"
    cfg = CaptureConfig(
        interval_sec=args.interval,
        display_index=args.display,
        region=args.region,
        sensing_mode=args.sensing_mode,
        static_unknown_sec=args.static_unknown_sec,
    )
    recorder = DesktopScreenRecorder(raw_dir, cfg)
    recorder.start()
    print(f"[CoDesk] 开始录屏：目标=「{args.goal}」| 模式={args.scenario} | 感知={args.sensing_mode} | 时长={args.duration}s", flush=True)
    print("[CoDesk] 按 Ctrl+C 可提前结束并生成三层 Semantic Diff 胶囊。", flush=True)
    try:
        while recorder.active_seconds() < args.duration:
            t0 = time.monotonic()
            frame = recorder.capture_once()
            if frame:
                tag = "UNKNOWN" if frame.is_static_unknown else f"diff={frame.diff_ratio:.2f}"
                print(f"  [{frame.active_sec:5.1f}s] {frame.frame_id} ({tag}) ocr={len(frame.ocr_text)} chars", flush=True)
            time.sleep(max(0.2, args.interval - (time.monotonic() - t0)))
    except KeyboardInterrupt:
        print("\n[CoDesk] 提前结束录制，开始运行三阶段本地引擎...", flush=True)

    frames = apply_privacy_gate(recorder.frames)
    ks = PersonalKnowledgeStore(out_dir / "knowledge_store.json")
    graph = compile_workspace_graph(frames)
    ks.score_graph_cognitive_gap(graph, goal_terms=extract_key_terms(args.goal))
    verbalizer = OpenAICompatibleVerbalizer() if args.use_llm else None
    capsules = build_semantic_diff_capsules(
        graph,
        goal=args.goal,
        scenario=args.scenario,
        slices_dir=slices_dir,
        verbalizer=verbalizer if (verbalizer and verbalizer.is_configured) else None,
    )
    md = render_capsules_markdown(capsules, goal=args.goal, scenario=args.scenario, total_active_sec=graph.total_active_sec)
    (out_dir / "capsules.md").write_text(md, encoding="utf-8")
    (out_dir / "workspace_graph.json").write_text(json.dumps(graph.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    if args.delete_raw:
        receipt = hard_delete_raw_frames(
            out_dir.name, frames, kept_slice_paths=[c.obs_slice_path for c in capsules if c.obs_slice_path]
        )
        (out_dir / "deletion_receipt.json").write_text(json.dumps(receipt.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[CoDesk] 已硬删除 {receipt.deleted_frame_count} 张原始帧，保留 {receipt.kept_slice_count} 张局部切片。", flush=True)
    print("\n" + md)


def main() -> None:
    parser = argparse.ArgumentParser(description="CoDesk: Implicit-Salience Workspace Graph & Semantic Diff Companion")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_demo = sub.add_parser("demo", help="Run synthetic multi-app 3-stage demo & ablation")
    p_demo.add_argument("--out", default="output/demo_run", help="Output directory")

    p_rec = sub.add_parser("record", help="Record selected desktop screen and build Semantic Diff Capsules")
    p_rec.add_argument("--goal", required=True, help="Declared session goal")
    p_rec.add_argument("--duration", type=int, default=600, help="Session duration in seconds")
    p_rec.add_argument("--interval", type=float, default=2.0, help="Capture interval in seconds (default 2.0s / 0.5fps)")
    p_rec.add_argument("--display", type=int, default=1, help="macOS display index")
    p_rec.add_argument("--region", default=None, help="Optional capture region x,y,w,h")
    p_rec.add_argument("--scenario", choices=["study_notes", "work_stoppoint"], default="study_notes")
    p_rec.add_argument("--sensing-mode", choices=["pixel_only", "pixel_plus_ax"], default="pixel_only")
    p_rec.add_argument("--static-unknown-sec", type=float, default=90.0)
    p_rec.add_argument("--use-llm", action="store_true", help="Polish INF drafts with configured OpenAI-compatible LLM")
    p_rec.add_argument("--delete-raw", action="store_true", help="Hard-delete raw frames after generating local slices")
    p_rec.add_argument("--out", default="output/live_session")

    args = parser.parse_args()
    if args.cmd == "demo":
        run_demo(Path(args.out))
    elif args.cmd == "record":
        run_live_record(args)


if __name__ == "__main__":
    main()
