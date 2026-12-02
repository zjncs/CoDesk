"""CoDeskHub: thread-safe session & daily-companion coordinator with WS broadcasting."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import base64
from datetime import date, datetime
from pathlib import Path
import platform
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable
import uuid

from codesk.adapters.llm import LLMConfig, LLMGateway
from codesk.adapters.model_router import ModelRouter
from codesk.adapters.store import CoDeskStore
from codesk.adapters.usage_ledger import UsageLedger
from codesk.config.settings import SettingsManager
from codesk.core.context_manager import ContextAssembler
from codesk.core.curator import MemoryCurator
from codesk.core.daily_kb import DailyGoal, DailyKnowledgeBase, DailyReport
from codesk.core.grounding import ThreeTierCapsule
from codesk.core.harness import AgentHarness, HarnessResult, TraceSpan
from codesk.core.markdown_memory import MarkdownMemoryVault
from codesk.core.privacy import PrivacyGate, RedactionReceipt, RedactionRule
from codesk.core.prompt_composer import PromptComposer
from codesk.core.slot_memory import SlotMemoryRouter
from codesk.core.strategies.companion_cue import PetState
from codesk.core.workspace_graph import FrameEvent
from codesk.core.task_tracking import TaskTracker, executed_evidence
from codesk.core.semantic_diff import SemanticDiffBuilder
from codesk.sensing.ax_tree import AXWindowSnapshot
from codesk.sensing.screen_capture import CapturedFrame, ScreenCaptureService


@dataclass(slots=True)
class SessionClock:
    """Dual-clock tracker strictly excluding paused intervals from ``active_sec``."""

    started_at: float | None = None
    ended_at: float | None = None
    paused_at: float | None = None
    accumulated_paused_sec: float = 0.0
    status: str = "idle"  # idle | active | paused | ended

    def start(self, now: float | None = None) -> None:
        t = time.time() if now is None else float(now)
        self.started_at = t
        self.ended_at = None
        self.paused_at = None
        self.accumulated_paused_sec = 0.0
        self.status = "active"

    def pause(self, now: float | None = None) -> None:
        if self.status != "active":
            return
        self.paused_at = time.time() if now is None else float(now)
        self.status = "paused"

    def resume(self, now: float | None = None) -> None:
        if self.status != "paused":
            return
        t = time.time() if now is None else float(now)
        if self.paused_at is not None:
            self.accumulated_paused_sec += max(0.0, t - self.paused_at)
        self.paused_at = None
        self.status = "active"

    def end(self, now: float | None = None) -> float:
        t = time.time() if now is None else float(now)
        if self.status == "paused" and self.paused_at is not None:
            self.accumulated_paused_sec += max(0.0, t - self.paused_at)
            self.paused_at = None
        self.ended_at = t
        self.status = "ended"
        return self.active_sec(now=t)

    def wall_sec(self, now: float | None = None) -> float:
        if self.started_at is None:
            return 0.0
        ref = self.ended_at if self.ended_at is not None else (
            time.time() if now is None else float(now)
        )
        return max(0.0, ref - self.started_at)

    def paused_sec(self, now: float | None = None) -> float:
        extra = 0.0
        if self.status == "paused" and self.paused_at is not None:
            ref = time.time() if now is None else float(now)
            extra = max(0.0, ref - self.paused_at)
        return max(0.0, self.accumulated_paused_sec + extra)

    def active_sec(self, now: float | None = None) -> float:
        if self.started_at is None:
            return 0.0
        return max(0.0, self.wall_sec(now=now) - self.paused_sec(now=now))


class _Broadcaster:
    """Thread-safe fan-out broadcaster for async WebSocket subscribers."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = []

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        with self._lock:
            self._subscribers.append((loop, queue))
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subscribers = [
                (loop, q) for (loop, q) in self._subscribers if q is not queue
            ]

    def publish(self, event_type: str, data: Any) -> None:
        message = {"type": event_type, "data": data, "ts": time.time()}
        with self._lock:
            targets = list(self._subscribers)
        for loop, queue in targets:
            if loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(self._enqueue_nowait, queue, message)
            except RuntimeError:
                pass

    @staticmethod
    def _enqueue_nowait(
        queue: asyncio.Queue[dict[str, Any]], message: dict[str, Any]
    ) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(message)
        except asyncio.QueueFull:
            pass


def serialize_capsule_for_api(capsule: ThreeTierCapsule) -> dict[str, Any]:
    """Return canonical ``ThreeTierCapsule.to_dict()`` plus UI convenience aliases."""
    payload = capsule.to_dict()
    obs_snippet = "；".join(
        item.statement for item in capsule.observed_facts if item.statement
    )
    first_slice_b64 = ""
    for sl in capsule.evidence_slices:
        if sl.image_b64:
            first_slice_b64 = (
                sl.image_b64
                if sl.image_b64.startswith("data:image/")
                else f"data:image/jpeg;base64,{sl.image_b64}"
            )
            break
    is_unknown = bool(
        capsule.unknown_spans
        and not capsule.observed_facts
        and not capsule.inferred_draft
    )
    payload.update(
        {
            "id": capsule.capsule_id,
            "is_unknown": is_unknown,
            "conf_status": "pending" if capsule.status == "draft" else capsule.status,
            "obs_snippet": obs_snippet,
            "inf_summary": capsule.inferred_draft,
            "conf_text": capsule.confirmed_stop_point,
            "conf_next_step": capsule.next_step,
            "evidence_slice_b64": first_slice_b64 or None,
            "key_terms": list(capsule.concepts),
        }
    )
    return payload


class CoDeskHub:
    """Thread-safe coordinator wrapping AgentHarness, Store, DailyKB, PrivacyGate, and Capture."""

    def __init__(
        self,
        *,
        db_path: str = ":memory:",
        store: CoDeskStore | None = None,
        llm_config: LLMConfig | None = None,
        llm_gateway: LLMGateway | None = None,
        privacy_gate: PrivacyGate | None = None,
        daily_kb: DailyKnowledgeBase | None = None,
        capture_service: ScreenCaptureService | None = None,
        harness: AgentHarness | None = None,
        capture_mode: str = "pixel_only",
        strategy: str = "auto",
        offline_capture: bool = True,
        capture_interval_sec: float = 2.0,
        settings_path: str | Path | None = None,
        memory_dir: str | Path | None = None,
        time_fn: Callable[[], float] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._time_fn = time_fn or time.time
        self._offline_capture = offline_capture
        self._capture_interval_sec = max(0.5, float(capture_interval_sec))
        self._capture_stop = threading.Event()
        self._capture_thread: threading.Thread | None = None

        self.settings_manager = SettingsManager(path=settings_path)
        default_mem_dir = (
            Path(memory_dir)
            if memory_dir is not None
            else (
                Path(self.settings_manager.settings.memory_dir)
                if self.settings_manager.settings.memory_dir
                else Path(__file__).resolve().parents[3] / "output" / "memory"
            )
        )
        self.usage_ledger = UsageLedger(default_mem_dir.parent / "usage.jsonl")
        self.model_router = ModelRouter(self.settings_manager.settings, ledger=self.usage_ledger)
        self.context_assembler = ContextAssembler()
        self.prompt_composer = PromptComposer()
        self.store = store or CoDeskStore(db_path)
        self.llm_gateway = llm_gateway or (LLMGateway(llm_config) if llm_config else self._configured_chat())
        self.privacy_gate = privacy_gate or PrivacyGate()
        self.daily_kb = daily_kb or DailyKnowledgeBase(store=self.store)
        self.memory_vault = MarkdownMemoryVault(default_mem_dir)
        self.slot_router = SlotMemoryRouter(default_mem_dir)
        self.curator = MemoryCurator(self.memory_vault, self.daily_kb, slot_router=self.slot_router)
        self.capture_service = capture_service or ScreenCaptureService(
            offline_mode=offline_capture
        )
        self.harness = harness or AgentHarness(
            store=self.store,
            llm_gateway=self.llm_gateway,
            privacy_gate=self.privacy_gate,
            daily_kb=self.daily_kb,
            vision_analyzer=self.model_router.analyze_vision_image,
            vision_available_fn=lambda: self.settings_manager.settings.allow_cloud
            and self.model_router._gateway_for(self.settings_manager.settings.vision).is_online,
            semantic_diff=SemanticDiffBuilder(llm_gateway=LLMGateway(LLMConfig(provider="offline"))),
            async_vlm=True,
        )

        self.broadcaster = _Broadcaster()
        self.harness.set_trace_callback(self._on_trace_span)

        self._clock = SessionClock()
        self._session_id: str | None = None
        self._capture_mode: str = self._normalize_capture_mode(capture_mode)
        self._strategy: str = self._normalize_strategy(strategy)
        self._pet_state: PetState = PetState.IDLE
        self._cue_text: str = ""
        self._goal_title: str = self._load_latest_goal_title()
        self._chat_history: list[dict[str, Any]] = []
        self._last_result: HarnessResult | None = None
        self._task_tracker = TaskTracker()
        self._target_minutes = 60
        self._experiment_condition: str = "goal_and_materials"
        self.prompt_version: str = "v2.0-whitelist"

    # -- Normalization helpers --

    @staticmethod
    def _normalize_capture_mode(mode: str | None) -> str:
        val = (mode or "pixel_only").strip().lower()
        return val if val in {"pixel_only", "pixel_plus_ax"} else "pixel_only"

    @staticmethod
    def _normalize_strategy(strategy: str | None) -> str:
        val = (strategy or "auto").strip().lower()
        return val if val in {"study_notes", "work_stoppoint", "auto"} else "auto"

    def _configured_chat(self) -> LLMGateway:
        settings = self.settings_manager.settings
        if not settings.allow_cloud:
            return LLMGateway(LLMConfig(provider="offline"))
        tier = settings.chat
        return LLMGateway(LLMConfig(
            provider=tier.provider, base_url=tier.base_url, model=tier.model,
            api_key=tier.resolved_api_key(), timeout_sec=tier.timeout_sec,
        ))

    def _load_latest_goal_title(self) -> str:
        today_goals = self.daily_kb.list_goals(date_str=date.today().isoformat())
        if today_goals:
            return today_goals[-1].title
        all_goals = self.daily_kb.list_goals()
        return all_goals[-1].title if all_goals else ""

    def _on_trace_span(self, span: TraceSpan) -> None:
        if os.environ.get("CODESK_DEBUG") == "1":
            self.broadcaster.publish("trace", span.to_dict())

    # -- Session Lifecycle (Dual-Clock) --

    def start_session(
        self,
        *,
        goal: str | None = None,
        capture_mode: str | None = None,
        strategy: str | None = None,
        target_minutes: int = 60,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Start a new time-bounded companion session with dual-clock tracking."""
        with self._lock:
            now = self._time_fn()
            if self._clock.status in {"active", "paused"}:
                return self.get_state()
            if capture_mode is not None:
                self._capture_mode = self._normalize_capture_mode(capture_mode)
            if strategy is not None:
                self._strategy = self._normalize_strategy(strategy)
            if goal and goal.strip():
                clean_goal = goal.strip()
                today_goals = self.daily_kb.list_goals(date_str=date.today().isoformat())
                previous = next((g for g in reversed(today_goals) if g.title == clean_goal), None)
                self.daily_kb.set_goal(
                    clean_goal, target_minutes=target_minutes, goal_id=previous.goal_id if previous else None,
                )
                self._goal_title = clean_goal

            self._task_tracker = TaskTracker()
            self._chat_history.clear()
            self._target_minutes = target_minutes
            self._last_result = None
            self._session_id = session_id or f"sess_{uuid.uuid4().hex[:10]}"
            self._clock.start(now=now)
            self.harness.frame_diff.reset()
            self.harness.visual_gate.reset()
            self._pet_state = PetState.COMPANION_QUIET
            self._cue_text = "安静陪伴中 · 仅在显著变化时记录"

            self.store.save_session(
                self._session_id,
                goal_title=self._goal_title,
                capture_mode=self._capture_mode,
                strategy=self._strategy,
                status="active",
                started_at=now,
                active_sec=0.0,
            )
            snapshot = self.get_state()

        self.broadcaster.publish(
            "pet_state",
            {"pet_state": self._pet_state.value, "cue": self._cue_text},
        )
        self.broadcaster.publish("state", snapshot)
        if not self._offline_capture:
            self._start_live_capture_thread()
        return snapshot

    def _start_live_capture_thread(self) -> None:
        self._stop_live_capture_thread()
        self._capture_stop.clear()
        self._capture_thread = threading.Thread(
            target=self._live_capture_loop,
            name="codesk-live-capture",
            daemon=True,
        )
        self._capture_thread.start()

    def _stop_live_capture_thread(self) -> None:
        self._capture_stop.set()
        t = self._capture_thread
        self._capture_thread = None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)

    @staticmethod
    def _read_macos_frontmost_app() -> tuple[str, str]:
        """Lightweight macOS frontmost app & window title probe (zero external deps)."""
        if platform.system() != "Darwin":
            return "", ""
        script = (
            'tell application "System Events"\n'
            '  set frontApp to first application process whose frontmost is true\n'
            '  set appName to name of frontApp\n'
            '  set winTitle to ""\n'
            '  try\n'
            '    set winTitle to name of front window of frontApp\n'
            '  end try\n'
            '  return appName & "|||" & winTitle\n'
            'end tell'
        )
        try:
            proc = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if proc.returncode == 0 and "|||" in proc.stdout:
                app_name, win_title = proc.stdout.strip().split("|||", 1)
                return app_name.strip(), win_title.strip()
        except Exception:
            pass
        return "", ""

    def _live_capture_loop(self) -> None:
        tick = 0
        while not self._capture_stop.is_set():
            t0 = time.monotonic()
            with self._lock:
                sid = self._session_id
                status = self._clock.status
                active_sec = self._clock.active_sec(now=self._time_fn())
                cap_mode = self._capture_mode
            if sid is None or status == "ended":
                break
            if status == "active":
                try:
                    frame = self.capture_service.capture(active_sec=active_sec)
                    if frame is not None:
                        app_hint = ""
                        win_title = ""
                        if cap_mode == "pixel_plus_ax":
                            app_hint, win_title = self._read_macos_frontmost_app()
                        self.ingest_frame(
                            frame,
                            app_hint=app_hint or None,
                            window_title=win_title or None,
                        )
                        tick += 1
                        if tick % 10 == 0:
                            serialized: list[dict[str, Any]] = []
                            with self._lock:
                                if self._session_id == sid and self._clock.status == "active":
                                    live_res = self.harness.run_pipeline(
                                        sid,
                                        strategy=self._strategy,
                                        goal_title=self._goal_title,
                                        capture_mode=self._capture_mode,
                                    )
                                    self._last_result = live_res
                                    serialized = [
                                        serialize_capsule_for_api(c)
                                        for c in live_res.capsules
                                    ]
                            for cap_dict in serialized:
                                self.broadcaster.publish("capsule", cap_dict)
                except Exception:
                    pass
            wait_sec = max(0.2, self._capture_interval_sec - (time.monotonic() - t0))
            self._capture_stop.wait(wait_sec)

    def pause_session(self) -> dict[str, Any]:
        """Pause the active session so paused intervals are excluded from ``active_sec``."""
        with self._lock:
            if self._session_id is None or self._clock.status != "active":
                return self.get_state()
            now = self._time_fn()
            self._clock.pause(now=now)
            self._pet_state = PetState.UNKNOWN_REST
            self._cue_text = "已暂停陪伴 · 暂停时段不计入活跃时长"
            self.store.save_session(
                self._session_id,
                goal_title=self._goal_title,
                capture_mode=self._capture_mode,
                strategy=self._strategy,
                status="paused",
                started_at=self._clock.started_at,
                active_sec=self._clock.active_sec(now=now),
            )
            snapshot = self.get_state()

        self.broadcaster.publish(
            "pet_state",
            {"pet_state": self._pet_state.value, "cue": self._cue_text},
        )
        self.broadcaster.publish("state", snapshot)
        return snapshot

    def resume_session(self) -> dict[str, Any]:
        """Resume a paused session and continue dual-clock active time accumulation."""
        with self._lock:
            if self._session_id is None or self._clock.status != "paused":
                return self.get_state()
            now = self._time_fn()
            self._clock.resume(now=now)
            self._pet_state = PetState.COMPANION_QUIET
            self._cue_text = "已恢复陪伴会话"
            self.store.save_session(
                self._session_id,
                goal_title=self._goal_title,
                capture_mode=self._capture_mode,
                strategy=self._strategy,
                status="active",
                started_at=self._clock.started_at,
                active_sec=self._clock.active_sec(now=now),
            )
            snapshot = self.get_state()

        self.broadcaster.publish(
            "pet_state",
            {"pet_state": self._pet_state.value, "cue": self._cue_text},
        )
        self.broadcaster.publish("state", snapshot)
        return snapshot

    def end_session(self) -> dict[str, Any]:
        """End the session, run the full AgentHarness pipeline, and persist progress."""
        self._stop_live_capture_thread()
        with self._lock:
            now = self._time_fn()
            if self._session_id is None or self._clock.status == "ended":
                return {"state": self.get_state(), "capsules": [], "session_id": None}

            sid = self._session_id
            active_sec = self._clock.end(now=now)
            result = self.harness.run_pipeline(
                sid,
                strategy=self._strategy,
                goal_title=self._goal_title,
                capture_mode=self._capture_mode,
            )
            self._last_result = result

            # Update daily goal progress with active minutes.
            if active_sec > 0:
                day = datetime.fromtimestamp(self._clock.started_at or now).date().isoformat()
                goal = next((g for g in reversed(self.daily_kb.list_goals(day)) if g.title == self._goal_title), None)
                if goal:
                    self.daily_kb.record_progress(active_sec / 60.0, goal_id=goal.goal_id)
            try:
                self.curator.curate(capsules=[], goal_title=self._goal_title)
            except Exception:
                pass

            try:
                self._pet_state = PetState(result.cue_output.pet_state)
            except ValueError:
                self._pet_state = PetState.IDLE
            self._cue_text = result.cue_output.cue_text or "会话已结束并生成认知沉淀"

            self.store.save_session(
                sid,
                goal_title=self._goal_title,
                capture_mode=self._capture_mode,
                strategy=self._strategy,
                status="ended",
                started_at=self._clock.started_at,
                ended_at=now,
                active_sec=active_sec,
                metadata=result.metadata.to_dict(),
            )

            serialized_capsules = [
                serialize_capsule_for_api(c) for c in result.capsules
            ]
            snapshot = self.get_state()

        for cap_dict in serialized_capsules:
            self.broadcaster.publish("capsule", cap_dict)
        if self._cue_text:
            self.broadcaster.publish(
                "cue",
                {"text": self._cue_text, "pet_state": self._pet_state.value},
            )
        self.broadcaster.publish(
            "pet_state",
            {"pet_state": self._pet_state.value, "cue": self._cue_text},
        )
        self.broadcaster.publish("state", snapshot)

        return {
            "session_id": sid,
            "active_sec": round(active_sec, 3),
            "wall_sec": round(self._clock.wall_sec(now=now), 3),
            "paused_sec": round(self._clock.paused_sec(now=now), 3),
            "capsules": serialized_capsules,
            "metadata": result.metadata.to_dict(),
            "cue": self._cue_text,
            "pet_state": self._pet_state.value,
            "state": snapshot,
        }

    # -- Frame Ingestion (Live or Simulated) --

    def ingest_frame(
        self,
        frame: CapturedFrame | None = None,
        *,
        image_bytes: bytes | None = None,
        active_sec: float | None = None,
        timestamp_ms: int | None = None,
        app_hint: str = "",
        window_title: str = "",
        injected_ocr: str | None = None,
        injected_ax: AXWindowSnapshot | None = None,
        auto_start: bool = True,
        idle_seconds: float = 0,
        expected_session_id: str | None = None,
    ) -> dict[str, Any]:
        """Ingest a live or simulated frame into the active session."""
        with self._lock:
            if expected_session_id and self._session_id != expected_session_id:
                return {"skipped": True, "reason": "session_changed"}
            if self._session_id is None or self._clock.status == "ended":
                if not auto_start:
                    raise RuntimeError("No active CoDesk session; call start_session() first.")
                self.start_session()

            if self._clock.status == "paused":
                return {
                    "skipped": True,
                    "reason": "session_paused",
                    "session_id": self._session_id,
                }

            sid = self._session_id or "sess_default"
            resolved_active = (
                float(active_sec)
                if active_sec is not None
                else self._clock.active_sec(now=self._time_fn())
            )
            if frame is None:
                if image_bytes is not None:
                    frame = self.capture_service.inject_frame(
                        image_bytes,
                        active_sec=resolved_active,
                        timestamp_ms=timestamp_ms,
                    )
                    frame = self.capture_service.capture(active_sec=resolved_active)
                else:
                    frame = self.capture_service.capture(active_sec=resolved_active)
                    if frame is None:
                        frame = CapturedFrame(
                            timestamp_ms=(
                                timestamp_ms
                                if timestamp_ms is not None
                                else int(self._time_fn() * 1000)
                            ),
                            active_sec=resolved_active,
                            image_bytes=b"",
                            width=0,
                            height=0,
                        )

            event, diff_res, pet_state = self.harness.ingest_frame(
                sid,
                frame,
                app_hint=app_hint,
                window_title=window_title,
                injected_ocr=injected_ocr,
                injected_ax=injected_ax,
                capture_mode=self._capture_mode,
                goal_title=self._goal_title,
            )
            self._pet_state = pet_state
            safe_events, _ = self.privacy_gate.filter_events(sid, [event])
            cue = self._task_tracker.observe(
                event, self._goal_title, self._target_minutes, idle_seconds=idle_seconds
            ) if safe_events else ""
            task_state = dict(self._task_tracker.state)
            new_candidate = (
                self._maybe_register_candidate_material(event)
                if safe_events
                else None
            )

        self.broadcaster.publish("task", task_state)
        if new_candidate is not None:
            self.broadcaster.publish("material_candidate", new_candidate)
        if cue:
            self.broadcaster.publish("task_cue", {"text": cue})
        self.broadcaster.publish(
            "pet_state",
            {"pet_state": pet_state.value},
        )
        return {
            "session_id": sid,
            "event": event.to_dict(),
            "diff": diff_res.to_dict(),
            "pet_state": pet_state.value,
            "new_candidate": new_candidate,
        }

    # -- Daily Goal, Capsule Feedback, Privacy Redaction, Chat, Daily Report --

    def set_daily_goal(
        self,
        title: str,
        *,
        target_minutes: int = 60,
        date_str: str | None = None,
    ) -> DailyGoal:
        """Set or update today's goal contract and broadcast updated state."""
        with self._lock:
            if self._session_id and self._clock.status in {"active", "paused"} and title.strip() != self._goal_title:
                self.end_session()
            goal = self.daily_kb.set_goal(
                title, target_minutes=target_minutes, date_str=date_str
            )
            self._goal_title = goal.title
            if self._session_id and self._clock.status in {"active", "paused"}:
                self.store.set_session_goal(self._session_id, goal.title)
            self._target_minutes = target_minutes
            self._task_tracker = TaskTracker()
            snapshot = self.get_state()
        self.broadcaster.publish("state", snapshot)
        return goal

    def _purge_capsule_memory(self, capsule_ids: list[str]) -> None:
        """Purge deleted/redacted capsules from topics, stop-point slots, and regenerate daily report."""
        for cid in capsule_ids:
            self.memory_vault.remove_capsule_from_topics(cid)
            self.memory_vault.remove_skill(cid)
            self.slot_router.remove_capsule(cid)
        if capsule_ids:
            self.daily_kb.forget_capsule_preferences(capsule_ids)
            self.memory_vault.write_rules(self.daily_kb.list_preference_rules())
            self.memory_vault.rebuild_reports(self.daily_kb)

    def confirm_capsule(
        self,
        capsule_id: str,
        *,
        action: str = "confirm",
        confirmed_stop_point: str | None = None,
        next_step: str | None = None,
        edited_title: str | None = None,
        preference_note: str | None = None,
    ) -> dict[str, Any] | None:
        """Confirm/edit/delete a capsule, updating CognitiveGapFilter and DailyKB."""
        norm_action = (action or "confirm").strip().lower()
        if norm_action in {"reject", "rejected", "dismiss"}:
            norm_action = "delete"

        with self._lock:
            cap = self.harness.confirm_capsule(
                capsule_id,
                action=norm_action,
                confirmed_stop_point=confirmed_stop_point,
                next_step=next_step,
                edited_title=edited_title,
                preference_note=preference_note,
            )
            if cap is None:
                return None
            if norm_action in {"confirm", "edit"}:
                self._pet_state = PetState.CELEBRATE
                self._cue_text = "沉淀已确认 · 已写入今日个人知识库"
                try:
                    session = self.store.get_session(cap.session_id)
                    self.curator.curate(capsules=[cap], goal_title=session["goal_title"] if session else "")
                    trajectory = self._task_tracker.trajectory
                    if cap.session_id == self._session_id and trajectory and trajectory["outcome"] == "check_passed" and executed_evidence(cap, trajectory):
                        self.memory_vault.write_skill(cap, trajectory)
                except Exception:
                    pass
            elif norm_action == "delete":
                self._pet_state = PetState.COMPANION_QUIET
                self._cue_text = "已删去该条卡片并同步清理记忆"
                self._purge_capsule_memory([cap.capsule_id])
                self.store.checkpoint_privacy()
            cap_dict = serialize_capsule_for_api(cap)
            snapshot = self.get_state()

        self.broadcaster.publish("capsule", cap_dict)
        self.broadcaster.publish(
            "pet_state",
            {"pet_state": self._pet_state.value, "cue": self._cue_text},
        )
        self.broadcaster.publish("state", snapshot)
        return cap_dict

    def redact_privacy_segment(
        self,
        *,
        session_id: str | None = None,
        start_sec: float | None = None,
        end_sec: float | None = None,
        window_minutes: float | None = None,
        keywords: list[str] | None = None,
        reason: str = "user_requested_range_delete",
    ) -> RedactionReceipt:
        """Hard-delete a privacy segment and optionally register keyword redaction rules."""
        with self._lock:
            previous = self.store.list_sessions(limit=1) if not (session_id or self._session_id) else []
            sid = session_id or self._session_id or (previous[0]["session_id"] if previous else "")
            if not sid:
                raise ValueError("没有可删除的会话记录。")
            for kw in keywords or []:
                clean_kw = kw.strip()
                if clean_kw:
                    self.privacy_gate.add_rule(
                        RedactionRule(
                            rule_id=f"kw_{uuid.uuid4().hex[:8]}",
                            kind="text_pattern",
                            pattern=clean_kw,
                            reason=reason,
                        )
                    )

            cur_active = self._clock.active_sec(now=self._time_fn())
            events = self.harness.get_session_events(sid)
            stored = self.store.get_session(sid)
            max_ev_sec = max((e.active_sec for e in events), default=0.0)
            ref_end = max(cur_active if sid == self._session_id else 0.0, max_ev_sec, stored["active_sec"] if stored else 0.0)

            if start_sec is not None and end_sec is not None:
                s_sec, e_sec = float(start_sec), float(end_sec)
                if not (0 <= s_sec <= e_sec):
                    raise ValueError("删除时间范围无效。")
            elif window_minutes is not None:
                win_sec = max(0.0, float(window_minutes) * 60.0)
                s_sec = max(0.0, ref_end - win_sec)
                e_sec = ref_end + 1.0
            else:
                s_sec = 0.0
                e_sec = ref_end + 1.0

            before_ids = {c.capsule_id for c in self.store.list_capsules(session_id=sid)}
            receipt = self.harness.redact_session_segment(
                sid, s_sec, e_sec, reason=reason, invalidate_derived=bool(stored and s_sec <= ref_end and e_sec >= 0)
            )
            after_ids = {c.capsule_id for c in self.store.list_capsules(session_id=sid)}
            purged_ids = sorted(before_ids - after_ids)
            # Clean purged capsules out of Markdown topics, stop-point slots, and daily report
            self._last_result = None
            self._chat_history.clear()
            self.context_assembler = ContextAssembler()
            self._task_tracker = TaskTracker()
            self._purge_capsule_memory(purged_ids)
            self.store.clear_debug_runs(sid)
            self.store.checkpoint_privacy()
            snapshot = self.get_state()

        self.broadcaster.publish("state", snapshot)
        return receipt

    def set_experiment_condition(self, condition: str) -> str:
        """Switch between 'goal_and_materials' and 'screen_only' A/B study conditions."""
        norm = (condition or "goal_and_materials").strip().lower()
        if norm not in {"goal_and_materials", "screen_only"}:
            raise ValueError("实验条件必须是 'goal_and_materials' 或 'screen_only'。")
        with self._lock:
            self._experiment_condition = norm
            snapshot = self.get_state()
        self.broadcaster.publish("state", snapshot)
        return norm

    # -- Goal Materials & Whitelist (Reference Scope, Not Blocker) --

    def _active_goal_key(self, goal_title: str | None = None) -> str:
        resolved = (goal_title if goal_title is not None else self._goal_title).strip()
        return resolved or "默认目标"

    def list_materials(self, goal_title: str | None = None) -> dict[str, Any]:
        with self._lock:
            resolved = self._active_goal_key(goal_title)
            items = self.store.list_materials(resolved, include_screenshot=False)
            return {
                "goal_title": resolved,
                "whitelisted": [m for m in items if m["status"] == "whitelisted"],
                "candidates": [m for m in items if m["status"] == "candidate"],
                "dismissed": [m for m in items if m["status"] == "dismissed"],
            }

    def add_material(
        self,
        *,
        kind: str = "url",
        label: str = "",
        url: str = "",
        app_name: str = "",
        window_title: str = "",
        screenshot_b64: str = "",
        status: str = "whitelisted",
        goal_title: str | None = None,
    ) -> dict[str, Any]:
        norm_kind = (kind or "url").strip().lower()
        if norm_kind not in {"url", "app", "snapshot"}:
            norm_kind = "url"
        norm_status = (status or "whitelisted").strip().lower()
        if norm_status not in {"whitelisted", "candidate", "dismissed"}:
            norm_status = "whitelisted"
        clean_url = url.strip()
        if norm_kind == "url" and clean_url and not clean_url.startswith(("http://", "https://")):
            if "." in clean_url and " " not in clean_url:
                clean_url = f"https://{clean_url}"
        clean_label = (label or clean_url or window_title or app_name or "未命名材料").strip()
        with self._lock:
            resolved_goal = self._active_goal_key(goal_title)
            mat = self.store.save_material(
                material_id=f"mat_{uuid.uuid4().hex[:10]}",
                goal_title=resolved_goal,
                kind=norm_kind,
                label=clean_label,
                url=clean_url,
                app_name=app_name.strip(),
                window_title=window_title.strip(),
                screenshot_b64=screenshot_b64,
                status=norm_status,
                created_at=self._time_fn(),
            )
            materials_view = self.list_materials(resolved_goal)
        self.broadcaster.publish("materials", materials_view)
        return {k: v for k, v in mat.items() if k != "screenshot_b64"}

    def decide_material(self, material_id: str, action: str) -> dict[str, Any] | None:
        norm_action = (action or "").strip().lower()
        with self._lock:
            existing = self.store.get_material(material_id)
            if existing is None:
                return None
            goal_title = existing["goal_title"]
            if norm_action == "delete":
                self.store.delete_material(material_id)
                result: dict[str, Any] = {"material_id": material_id, "status": "deleted"}
            elif norm_action in {"accept", "whitelist"}:
                updated = self.store.update_material_status(material_id, "whitelisted")
                result = {k: v for k, v in (updated or {}).items() if k != "screenshot_b64"}
            elif norm_action in {"dismiss", "ignore"}:
                updated = self.store.update_material_status(material_id, "dismissed")
                result = {k: v for k, v in (updated or {}).items() if k != "screenshot_b64"}
            else:
                raise ValueError("不支持的材料操作，请使用 accept、dismiss 或 delete。")
            materials_view = self.list_materials(goal_title)
        self.broadcaster.publish("materials", materials_view)
        return result

    def get_material_screenshot(self, material_id: str) -> dict[str, Any] | None:
        with self._lock:
            mat = self.store.get_material(material_id)
            if mat is None or not mat.get("screenshot_b64"):
                return None
            return {
                "material_id": mat["material_id"],
                "label": mat["label"],
                "app_name": mat["app_name"],
                "window_title": mat["window_title"],
                "image_b64": mat["screenshot_b64"],
            }

    def _maybe_register_candidate_material(self, event: Any) -> dict[str, Any] | None:
        """Surface newly opened apps/windows as optional candidates—never block or judge as distracted."""
        app = (getattr(event, "app_hint", "") or "").strip()
        win = (getattr(event, "window_title", "") or "").strip()
        if not app or app.lower() in {"desktop", "codesk", "electron", "finder"}:
            return None
        resolved_goal = self._active_goal_key()
        existing = self.store.list_materials(resolved_goal, include_screenshot=False)
        app_l = app.lower()
        win_l = win.lower()[:80]
        for m in existing:
            m_app = (m.get("app_name") or "").strip().lower()
            m_win = (m.get("window_title") or "").strip().lower()[:80]
            if m_app == app_l and (not win_l or m_win == win_l or not m_win):
                return None
        label = f"{app} · {win[:48]}" if win else app
        mat = self.store.save_material(
            material_id=f"mat_{uuid.uuid4().hex[:10]}",
            goal_title=resolved_goal,
            kind="app",
            label=label,
            app_name=app,
            window_title=win,
            screenshot_b64=getattr(event, "image_b64", "") or "",
            status="candidate",
            created_at=self._time_fn(),
        )
        return {k: v for k, v in mat.items() if k != "screenshot_b64"}

    # -- Chronological Verifiable Timeline & Original Screenshots --

    def get_timeline(self, *, session_id: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        """Return compact chronological verifiable events; every item links back to its original frame."""
        with self._lock:
            sid = session_id or self._session_id
            if not sid and self.harness._session_events:
                sid = next(reversed(self.harness._session_events.keys()))
            if not sid:
                return []
            events = self.harness.get_session_events(sid)
            out: list[dict[str, Any]] = []
            prev_app_win: tuple[str, str] | None = None
            for idx, ev in enumerate(events):
                app_win = (ev.app_hint, ev.window_title)
                switched = prev_app_win is not None and app_win != prev_app_win
                prev_app_win = app_win
                has_summary = bool((ev.ocr_text or "").strip())
                keep = idx == 0 or ev.is_keyframe or switched or has_summary
                if not keep:
                    continue
                if ev.is_static and not has_summary:
                    summary = "画面静止（不推断思维）"
                    reason = "static_snapshot"
                elif has_summary:
                    summary = ev.readable_text()[:240]
                    reason = "vlm_or_text_change"
                elif switched:
                    summary = f"切换到 {ev.app_hint}" + (f" · {ev.window_title[:60]}" if ev.window_title else "")
                    reason = "window_switch"
                else:
                    summary = f"画面变化（Δ={ev.diff_score:.2f}）"
                    reason = "pixel_diff_keyframe"
                out.append({
                    "event_id": ev.event_id,
                    "session_id": sid,
                    "clock": datetime.fromtimestamp(ev.timestamp_ms / 1000.0).strftime("%H:%M:%S"),
                    "active_sec": round(ev.active_sec, 1),
                    "app_hint": ev.app_hint,
                    "window_title": ev.window_title,
                    "diff_score": round(ev.diff_score, 4),
                    "is_static": ev.is_static,
                    "is_keyframe": ev.is_keyframe,
                    "selection_reason": reason,
                    "summary": summary,
                    "has_screenshot": bool(ev.image_b64),
                })
            return out[-limit:]

    def get_event_screenshot(self, event_id: str, session_id: str | None = None) -> dict[str, Any] | None:
        """Retrieve the original captured frame for a chronological timeline item."""
        with self._lock:
            search_sids = (
                [session_id]
                if session_id
                else list(reversed(list(self.harness._session_events.keys())))
            )
            for sid in search_sids:
                for ev in self.harness.get_session_events(sid):
                    if ev.event_id == event_id:
                        return {
                            "event_id": ev.event_id,
                            "session_id": sid,
                            "clock": datetime.fromtimestamp(ev.timestamp_ms / 1000.0).strftime("%H:%M:%S"),
                            "app_hint": ev.app_hint,
                            "window_title": ev.window_title,
                            "summary": ev.readable_text()[:240] if ev.ocr_text else ("画面静止（不推断思维）" if ev.is_static else f"画面变化（Δ={ev.diff_score:.2f}）"),
                            "image_b64": ev.image_b64,
                        }
            return None

    # -- Reusable Personal Knowledge (Confirmed, Source-Anchored Only) --

    def list_personal_knowledge(self) -> list[dict[str, Any]]:
        with self._lock:
            return self.store.list_personal_knowledge()

    def save_personal_knowledge(
        self,
        *,
        title: str,
        method_text: str,
        condition_text: str = "",
        source_ref: str = "",
        item_id: str | None = None,
        goal_title: str | None = None,
    ) -> dict[str, Any]:
        clean_title = title.strip()
        clean_method = method_text.strip()
        if not clean_title or not clean_method:
            raise ValueError("标题与可复用方法/排错步骤不能为空。")
        kid = (item_id or f"pk_{uuid.uuid4().hex[:10]}").strip()
        with self._lock:
            resolved_goal = (goal_title if goal_title is not None else self._goal_title).strip()
            item = self.store.save_personal_knowledge(
                item_id=kid,
                title=clean_title,
                method_text=clean_method,
                condition_text=condition_text.strip(),
                source_ref=source_ref.strip(),
                goal_title=resolved_goal,
                created_at=self._time_fn(),
            )
            kb_dir = self.memory_vault.root / "knowledge"
            kb_dir.mkdir(parents=True, exist_ok=True)
            md_body = (
                f"# {item['title']}\n\n"
                f"- **来源目标**: {item['goal_title'] or '通用'}\n"
                f"- **适用条件**: {item['condition_text'] or '待补充'}\n"
                f"- **可核对来源**: {item['source_ref'] or '用户手动确认'}\n\n"
                f"## 判断方法 / 排错步骤\n\n{item['method_text']}\n"
            )
            (kb_dir / f"{kid}.md").write_text(md_body, encoding="utf-8")
            all_items = self.store.list_personal_knowledge()
        self.broadcaster.publish("knowledge", {"items": all_items})
        return item

    def delete_personal_knowledge(self, item_id: str) -> bool:
        with self._lock:
            deleted = self.store.delete_personal_knowledge(item_id)
            md_path = self.memory_vault.root / "knowledge" / f"{item_id}.md"
            if md_path.exists():
                md_path.unlink()
            all_items = self.store.list_personal_knowledge()
        if deleted:
            self.broadcaster.publish("knowledge", {"items": all_items})
        return deleted

    def _select_relevant_knowledge(
        self, query: str, goal_title: str, *, limit: int = 4
    ) -> list[dict[str, Any]]:
        """Cross-session retrieval: only bring back saved personal knowledge when relevant."""
        items = self.store.list_personal_knowledge()
        if not items:
            return []
        q_lower = (query or "").lower()
        g_lower = (goal_title or "").strip().lower()
        tokens = {t for t in q_lower.replace("，", " ").replace("。", " ").split() if len(t) >= 2}
        scored: list[tuple[int, dict[str, Any]]] = []
        for item in items:
            haystack = " ".join([
                item.get("title", ""),
                item.get("method_text", ""),
                item.get("condition_text", ""),
                item.get("goal_title", ""),
            ]).lower()
            score = 0
            if g_lower and item.get("goal_title", "").strip().lower() == g_lower:
                score += 2
            for tok in tokens:
                if tok in haystack:
                    score += 3
            if any(ch in haystack for ch in q_lower if "\u4e00" <= ch <= "\u9fff"):
                overlap = sum(1 for ch in set(q_lower) if "\u4e00" <= ch <= "\u9fff" and ch in haystack)
                if overlap >= 2:
                    score += overlap
            if score > 0:
                scored.append((score, item))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in scored[:limit]]

    # -- Branching Today Trajectory & Illustrated Portable Markdown Notes --

    @staticmethod
    def _classify_activity_stage(app_hint: str, window_title: str) -> str:
        low = f"{app_hint} {window_title}".lower()
        if any(k in low for k in ("keynote", "powerpoint", "slides", "preview", "pdf", "讲义", "课件", "ppt")):
            return "看课件"
        if any(k in low for k in ("safari", "chrome", "arc", "firefox", "edge", "例题", "公式", "wiki", "arxiv")):
            return "查例题"
        if any(k in low for k in ("code", "cursor", "pycharm", "terminal", "iterm", "xcode", "jupyter", "rstudio", "练习", "作业")):
            return "写练习"
        if any(k in low for k in ("notion", "obsidian", "notes", "typora", "word", "pages", "笔记", "markdown")):
            return "整理笔记"
        return (app_hint or "桌面窗口").strip()

    def get_trajectory(self, *, session_id: str | None = None) -> dict[str, Any]:
        """Build a compact branching trajectory ('看课件 → 查例题 / 写练习 → 整理笔记') with clickable frame nodes."""
        timeline = self.get_timeline(session_id=session_id, limit=60)
        if not timeline:
            return {"goal_title": self._goal_title, "steps": [], "total_events": 0}

        # Collapse consecutive events in the same stage into runs
        runs: list[dict[str, Any]] = []
        for ev in timeline:
            stage = self._classify_activity_stage(ev.get("app_hint", ""), ev.get("window_title", ""))
            node = {
                "event_id": ev["event_id"],
                "clock": ev["clock"],
                "app_hint": ev.get("app_hint", ""),
                "window_title": ev.get("window_title", ""),
                "summary": ev.get("summary", ""),
                "has_screenshot": ev.get("has_screenshot", False),
            }
            if runs and runs[-1]["stage"] == stage:
                runs[-1]["nodes"].append(node)
                runs[-1]["end_clock"] = ev["clock"]
            else:
                runs.append({
                    "stage": stage,
                    "start_clock": ev["clock"],
                    "end_clock": ev["clock"],
                    "nodes": [node],
                })

        # Merge alternating pairs (A -> B -> A) into a parallel branch step (A / B)
        steps: list[dict[str, Any]] = []
        i = 0
        while i < len(runs):
            if (
                i + 2 < len(runs)
                and runs[i]["stage"] == runs[i + 2]["stage"]
                and runs[i]["stage"] != runs[i + 1]["stage"]
            ):
                stage_a = runs[i]["stage"]
                stage_b = runs[i + 1]["stage"]
                nodes_a = list(runs[i]["nodes"]) + list(runs[i + 2]["nodes"])
                nodes_b = list(runs[i + 1]["nodes"])
                j = i + 3
                while j < len(runs) and runs[j]["stage"] in {stage_a, stage_b}:
                    if runs[j]["stage"] == stage_a:
                        nodes_a.extend(runs[j]["nodes"])
                    else:
                        nodes_b.extend(runs[j]["nodes"])
                    j += 1
                steps.append({
                    "type": "branch",
                    "branches": [
                        {"stage": stage_a, "nodes": nodes_a[-4:]},
                        {"stage": stage_b, "nodes": nodes_b[-4:]},
                    ],
                })
                i = j
            else:
                steps.append({
                    "type": "step",
                    "stage": runs[i]["stage"],
                    "nodes": runs[i]["nodes"][-4:],
                })
                i += 1

        return {
            "goal_title": self._goal_title,
            "steps": steps,
            "total_events": len(timeline),
        }

    def _notes_dir(self) -> Path:
        notes_dir = self.memory_vault.root / "notes"
        notes_dir.mkdir(parents=True, exist_ok=True)
        (notes_dir / "assets").mkdir(parents=True, exist_ok=True)
        return notes_dir

    @staticmethod
    def _safe_note_slug(name: str) -> str:
        clean = re.sub(r"[^\w\u4e00-\u9fff\-]+", "_", (name or "").strip()).strip("_")
        return (clean[:48] or f"note_{date.today().isoformat()}")

    def list_notes(self) -> list[dict[str, Any]]:
        with self._lock:
            notes_dir = self._notes_dir()
            items: list[dict[str, Any]] = []
            for p in sorted(notes_dir.glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True):
                content = p.read_text(encoding="utf-8")
                first_line = next((ln.lstrip("# ").strip() for ln in content.splitlines() if ln.strip()), p.stem)
                items.append({
                    "slug": p.stem,
                    "title": first_line or p.stem,
                    "filename": p.name,
                    "updated_at": round(p.stat().st_mtime, 1),
                    "content": content,
                    "path": str(p),
                })
            return items

    def compile_session_note(
        self,
        *,
        goal_title: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Pick useful captured frames from the session and build a portable illustrated Markdown note."""
        with self._lock:
            title = (goal_title or self._goal_title or f"课堂笔记_{date.today().isoformat()}").strip()
            slug = self._safe_note_slug(title)
            notes_dir = self._notes_dir()
            assets_dir = notes_dir / "assets"

            sid = session_id or self._session_id
            if not sid and self.harness._session_events:
                sid = next(reversed(self.harness._session_events.keys()))
            events = self.harness.get_session_events(sid) if sid else []

            # Pick up to 6 informative non-static frames that have image_b64
            candidates = [ev for ev in events if ev.image_b64 and (not ev.is_static or ev.ocr_text)]
            if not candidates:
                candidates = [ev for ev in events if ev.image_b64]
            if len(candidates) > 6:
                ranked_ids = {
                    ev.event_id
                    for ev in sorted(
                        candidates,
                        key=lambda e: (1 if e.ocr_text else 0, e.diff_score),
                        reverse=True,
                    )[:6]
                }
                selected = [ev for ev in candidates if ev.event_id in ranked_ids][:6]
            else:
                selected = candidates

            lines: list[str] = [
                f"# {title}",
                "",
                f"- **日期**：{date.today().isoformat()}",
                f"- **来源**：CoDesk 本轮采集整理（共摘录 {len(selected)} 张关键画面）",
                "",
            ]

            materials = self.list_materials(title)["whitelisted"]
            if materials:
                lines.append("## 相关材料")
                for m in materials:
                    if m.get("url"):
                        lines.append(f"- [{m['label']}]({m['url']})")
                    else:
                        lines.append(f"- {m['label']}")
                lines.append("")

            lines.append("## 关键画面与要点")
            if not selected:
                lines.append("- 本轮暂无可摘录的屏幕关键画面，你可以直接在这里补充笔记要点。")
                lines.append("")
            else:
                for idx, ev in enumerate(selected, start=1):
                    clock = datetime.fromtimestamp(ev.timestamp_ms / 1000.0).strftime("%H:%M:%S")
                    img_name = f"{slug}_{idx}.jpg"
                    try:
                        raw_img = base64.b64decode(ev.image_b64)
                        (assets_dir / img_name).write_bytes(raw_img)
                    except Exception:
                        img_name = ""
                    header = f"{clock} · {ev.app_hint}" + (f"（{ev.window_title[:40]}）" if ev.window_title else "")
                    lines.append(f"### {idx}. {header}")
                    if img_name:
                        lines.append(f"![{header}](assets/{img_name})")
                    summary = ev.readable_text()[:260] if ev.ocr_text else f"画面变化关键帧（Δ={ev.diff_score:.2f}）"
                    lines.append(f"- **要点**：{summary}")
                    lines.append(f"- **来源时间**：{clock}")
                    lines.append("")

            kb_items = [
                k for k in self.store.list_personal_knowledge()
                if not k.get("goal_title") or k["goal_title"].strip().lower() == title.lower()
            ][:5]
            if kb_items:
                lines.append("## 确认保留的方法与结论")
                for k in kb_items:
                    lines.append(f"- **{k['title']}**：{k['method_text']}")
                    if k.get("condition_text"):
                        lines.append(f"  - 适用条件：{k['condition_text']}")
                lines.append("")

            note_path = notes_dir / f"{slug}.md"
            content = "\n".join(lines)
            note_path.write_text(content, encoding="utf-8")
            note_obj = {
                "slug": slug,
                "title": title,
                "filename": note_path.name,
                "updated_at": round(note_path.stat().st_mtime, 1),
                "content": content,
                "path": str(note_path),
                "images_count": len(selected),
            }
            all_notes = self.list_notes()
        self.broadcaster.publish("notes", {"items": all_notes})
        return note_obj

    def save_note(self, slug: str, content: str) -> dict[str, Any]:
        safe = self._safe_note_slug(slug)
        with self._lock:
            note_path = self._notes_dir() / f"{safe}.md"
            note_path.write_text(content, encoding="utf-8")
            first_line = next((ln.lstrip("# ").strip() for ln in content.splitlines() if ln.strip()), safe)
            note_obj = {
                "slug": safe,
                "title": first_line or safe,
                "filename": note_path.name,
                "updated_at": round(note_path.stat().st_mtime, 1),
                "content": content,
                "path": str(note_path),
            }
            all_notes = self.list_notes()
        self.broadcaster.publish("notes", {"items": all_notes})
        return note_obj

    def delete_note(self, slug: str) -> bool:
        safe = self._safe_note_slug(slug)
        with self._lock:
            notes_dir = self._notes_dir()
            note_path = notes_dir / f"{safe}.md"
            if not note_path.exists():
                return False
            note_path.unlink()
            for img in (notes_dir / "assets").glob(f"{safe}_*.jpg"):
                try:
                    img.unlink()
                except Exception:
                    pass
            all_notes = self.list_notes()
        self.broadcaster.publish("notes", {"items": all_notes})
        return True

    def get_note_asset_path(self, filename: str) -> Path | None:
        clean = Path(filename).name
        if not clean or clean != filename or ".." in clean:
            return None
        path = self._notes_dir() / "assets" / clean
        return path if path.exists() and path.is_file() else None

    # -- R&D Debug Audit Runs --

    def list_debug_runs(self, limit: int = 40) -> list[dict[str, Any]]:
        with self._lock:
            return self.store.list_debug_runs(limit=limit)

    def clear_debug_runs(self, session_id: str | None = None) -> int:
        with self._lock:
            return self.store.clear_debug_runs(session_id=session_id)

    def chat(
        self,
        text: str,
        *,
        session_id: str | None = None,
        condition: str | None = None,
    ) -> dict[str, Any]:
        """Companion chat supporting A/B conditions ('goal_and_materials' vs 'screen_only') + R&D debug audit."""
        with self._lock:
            sid = session_id or self._session_id or "daily"
            cond = (condition or self._experiment_condition).strip().lower()
            if cond not in {"goal_and_materials", "screen_only"}:
                cond = self._experiment_condition

            rules = self.daily_kb.list_preference_rules() if cond == "goal_and_materials" else []
            prefix = self.prompt_composer.build_static_prefix(
                task_prompt_file="stuck_chat.txt",
                preference_rules=rules,
                scope_filter=(self._goal_title or "global") if cond == "goal_and_materials" else "global",
            )
            chat_turns = list(self._chat_history)
            if cond == "goal_and_materials":
                memory = self.slot_router.retrieve_for_context(text, project=self._goal_title)
                whitelisted = self.list_materials()["whitelisted"]
                timeline = self.get_timeline(session_id=sid, limit=12)
                knowledge = self._select_relevant_knowledge(text, self._goal_title, limit=4)
            else:
                memory = ""
                whitelisted = []
                timeline = []
                knowledge = []

            res = self.harness.chat(
                sid,
                text,
                goal_title=self._goal_title if cond == "goal_and_materials" else "",
                context_assembler=self.context_assembler,
                static_prefix=prefix,
                chat_turns=chat_turns,
                memory_context=memory,
                experiment_condition=cond,
                whitelisted_materials=whitelisted,
                timeline_evidence=timeline,
                personal_knowledge=knowledge,
                prompt_version=self.prompt_version,
            )
            now = self._time_fn()
            self.store.save_debug_run(
                run_id=f"dbg_{uuid.uuid4().hex[:10]}",
                session_id=sid,
                ts=now,
                clock=datetime.fromtimestamp(now).strftime("%H:%M:%S"),
                kind="chat",
                experiment_condition=cond,
                prompt_version=self.prompt_version,
                user_question=res["user_message"],
                model_output=res["reply"],
                payload={
                    "goal_title": self._goal_title if cond == "goal_and_materials" else "",
                    "selected_frames": res.get("selected_frames", []),
                    "used_materials": res.get("used_materials", []),
                    "used_knowledge": res.get("used_knowledge", []),
                    "latency_ms": res.get("latency_ms", 0.0),
                },
            )
            self._chat_history.append(
                {"role": "user", "text": res["user_message"], "content": res["user_message"], "ts": now}
            )
            self._chat_history.append(
                {
                    "role": "assistant",
                    "text": res["reply"],
                    "content": res["reply"],
                    "ts": now,
                    "experiment_condition": cond,
                    "goal_title": self._goal_title,
                    "selected_frames": res.get("selected_frames", [])[:3],
                    "used_materials": res.get("used_materials", [])[:4],
                }
            )
            if len(self._chat_history) > 100:
                self._chat_history = self._chat_history[-100:]

        self.broadcaster.publish(
            "chat",
            {
                "role": "assistant",
                "content": res["reply"],
                "session_id": res["session_id"],
                "experiment_condition": cond,
            },
        )
        return res

    def get_daily_report(self, *, date_str: str | None = None) -> dict[str, Any]:
        """Generate the daily companion report with both canonical and UI-friendly keys."""
        with self._lock:
            report_date = date_str or date.today().isoformat()
            sessions = [
                session for session in self.store.list_sessions(limit=200)
                if datetime.fromtimestamp(session["started_at"]).date().isoformat() == report_date
            ]
            total_stored_min = sum(float(s.get("active_sec", 0.0)) for s in sessions) / 60.0
            live_min = (
                self._clock.active_sec(now=self._time_fn()) / 60.0
                if self._clock.status in {"active", "paused"} and report_date == date.today().isoformat()
                else 0.0
            )
            total_active_min = round(total_stored_min + live_min, 2)
            report: DailyReport = self.harness.build_daily_report(
                date_str=date_str,
                total_active_min=total_active_min,
            )
            data = report.to_dict()

            # Compute goal progress percentage
            total_target = sum(g.target_minutes for g in report.goals)
            total_done = sum(g.completed_minutes for g in report.goals)
            if total_target > 0:
                progress_pct = round(min(100.0, (total_done / total_target) * 100.0), 1)
            else:
                progress_pct = 0.0

            primary_goal = (
                report.goals[-1].title if report.goals else self._goal_title
            )
            data.update(
                {
                    "date": report.date_str,
                    "daily_goal": primary_goal,
                    "goal_progress_pct": progress_pct,
                    "session_count": len(sessions),
                    "total_active_minutes": report.total_active_min,
                    "confirmed_learnings": list(report.key_learnings),
                    "unfinished_stoppoints": list(report.unfinished_stop_points),
                    "next_day_resumption": report.next_day_suggestion,
                }
            )
            return data

    # -- Full State Snapshot --

    def get_state(self, *, include_diagnostics: bool = True, include_capsules: bool = True) -> dict[str, Any]:
        """Return a thread-safe JSON-serializable snapshot of the hub state."""
        with self._lock:
            now = self._time_fn()
            capsules = [
                serialize_capsule_for_api(c)
                for c in self.store.list_capsules()
                if c.status != "deleted"
            ] if include_capsules else []
            traces = [t.to_dict() for t in self.harness.get_traces(limit=100)] if include_diagnostics else []
            goals = [g.to_dict() for g in self.daily_kb.list_goals()]
            rules = [r.to_dict() for r in self.daily_kb.list_preference_rules()]
            return {
                "session_id": self._session_id,
                "session_status": self._clock.status,
                "status": self._clock.status,
                "active_sec": round(self._clock.active_sec(now=now), 3),
                "wall_sec": round(self._clock.wall_sec(now=now), 3),
                "paused_sec": round(self._clock.paused_sec(now=now), 3),
                "capture_mode": self._capture_mode,
                "strategy": self._strategy,
                "pet_state": self._pet_state.value,
                "cue_text": self._cue_text,
                "daily_goal": self._goal_title,
                "goals": goals,
                "capsules": capsules,
                "traces": traces,
                "chat_history": list(self._chat_history),
                "task": dict(self._task_tracker.state),
                "target_minutes": self._target_minutes,
                "preference_rules": rules,
                "visual_gate": self.harness.visual_gate.stats(),
                "experiment_condition": self._experiment_condition,
                "prompt_version": self.prompt_version,
                "materials": self.list_materials(),
                "personal_knowledge_count": len(self.store.list_personal_knowledge()),
            }

    def dismiss_task_cue(self) -> None:
        with self._lock:
            self._task_tracker.dismiss(self._clock.active_sec(now=self._time_fn()))

    def get_health_snapshot(self) -> dict[str, str]:
        with self._lock:
            return {"capture_mode": self._capture_mode, "session_status": self._clock.status, "session_id": self._session_id or ""}

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            return self.settings_manager.settings.to_safe_dict()

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            updated = self.settings_manager.update(patch)
            self.model_router.refresh(updated)
            live_gw = self._configured_chat()
            self.llm_gateway = live_gw
            self.harness.llm_gateway = live_gw
            self._capture_mode = self._normalize_capture_mode(updated.capture_mode)
            self._capture_interval_sec = max(1.0, float(updated.capture_interval_sec))
            return updated.to_safe_dict()

    def check_permissions(self) -> dict[str, Any]:
        ocr_ready = self.harness.ocr_engine.vision_available
        if self._offline_capture or platform.system() != "Darwin":
            return {
                "platform": platform.system(),
                "screen_recording_ok": False if platform.system() == "Darwin" else True,
                "ocr_ready": ocr_ready,
                "detail": "offline_or_non_darwin",
            }
        sc_bin = shutil.which("screencapture")
        if not sc_bin:
            return {
                "platform": "Darwin",
                "screen_recording_ok": False,
                "ocr_ready": ocr_ready,
                "detail": "screencapture_missing",
            }
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            proc = subprocess.run(
                [sc_bin, "-x", "-t", "jpg", "-D", "1", str(tmp_path)],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            ok = proc.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 0
            return {
                "platform": "Darwin",
                "screen_recording_ok": ok,
                "ocr_ready": ocr_ready,
                "detail": "ok" if ok else (proc.stderr.strip() or "permission_denied"),
            }
        except Exception as exc:
            return {
                "platform": "Darwin",
                "screen_recording_ok": False,
                "ocr_ready": ocr_ready,
                "detail": str(exc),
            }
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass

    def get_library(self) -> dict[str, list[str]]:
        with self._lock:
            skills = []
            for path in sorted((self.memory_vault.root / "skills").glob("*/SKILL.md")):
                capsule = self.store.get_capsule(path.parent.name)
                if capsule is not None and capsule.status in {"confirmed", "edited"}:
                    skills.append(capsule.confirmed_stop_point or capsule.title)
            return {"skills": skills}

    def list_memory_files(self) -> dict[str, Any]:
        with self._lock:
            return {
                "root_dir": str(self.memory_vault.root),
                "files": self.memory_vault.list_files(),
            }

    def run_curator(self, date_str: str | None = None) -> dict[str, Any]:
        with self._lock:
            caps = [
                cap for cap in self.store.list_capsules(self._session_id)
                if self._session_id and cap.status in {"confirmed", "edited"}
            ]
            session = self.store.get_session(self._session_id) if self._session_id else None
            summary = self.curator.curate(
                capsules=caps,
                date_str=date_str,
                goal_title=session["goal_title"] if session else "",
            )
            return summary.to_dict()

    def get_usage_summary(self, date_str: str | None = None) -> dict[str, Any]:
        with self._lock:
            summary = self.usage_ledger.daily_summary(date_str=date_str)
            summary["prefix_cache_hit_rate"] = self.context_assembler.prefix_state.hit_rate
            return summary

    def list_memory_slots(self) -> dict[str, Any]:
        with self._lock:
            return {"slots": self.slot_router.list_all_slots()}

    def audit_memory_lifecycle(self) -> dict[str, int]:
        with self._lock:
            return self.slot_router.audit_lifecycle()

    def get_resumption_snapshot(self) -> dict[str, Any]:
        """Return latest goal and project-scoped stop-point, evidence, and next step for instant resumption."""
        with self._lock:
            sessions = self.store.list_sessions(limit=200)
            goals = self.daily_kb.list_goals()
            latest_goal = goals[-1].to_dict() if goals else None
            target_goal = (
                self._goal_title
                or (latest_goal["title"] if latest_goal else "")
                or (sessions[0]["goal_title"] if sessions else "")
            ).strip()

            all_caps = [c for c in self.store.list_capsules() if c.status != "deleted"]
            if target_goal:
                norm_goal = target_goal.lower()
                matching_sids = self.store.session_ids_for_goal(norm_goal)
                if self._session_id and (self._goal_title or "").strip().lower() == norm_goal:
                    matching_sids.add(self._session_id)
                scoped_caps = [c for c in all_caps if c.session_id in matching_sids]
            elif self._session_id:
                scoped_caps = [c for c in all_caps if c.session_id == self._session_id]
            elif sessions:
                latest_sid = sessions[0]["session_id"]
                scoped_caps = [c for c in all_caps if c.session_id == latest_sid]
            else:
                scoped_caps = all_caps

            preferred = [c for c in scoped_caps if c.status in {"confirmed", "edited"}] or scoped_caps
            latest = preferred[0] if preferred else None
            return {
                "has_resumption": latest is not None or bool(target_goal),
                "goal": target_goal,
                "session_id": latest.session_id if latest is not None else self._session_id,
                "stop_point": (
                    (latest.confirmed_stop_point or latest.inferred_draft or latest.title)
                    if latest is not None
                    else ""
                ),
                "next_step": latest.next_step if latest is not None else "",
                "evidence": (
                    [item.statement for item in latest.observed_facts[:3]]
                    if latest is not None
                    else []
                ),
                "capsule_id": latest.capsule_id if latest is not None else None,
                "status": latest.status if latest is not None else None,
            }
