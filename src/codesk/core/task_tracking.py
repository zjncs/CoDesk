"""Online task estimates from observable desktop episodes."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import re

from codesk.core.grounding import ThreeTierCapsule
from codesk.core.workspace_graph import FrameEvent


_ERROR = re.compile(r"\b(traceback|[a-z]+error|failed|exception|fatal)\b|报错|失败", re.I)
_SUCCESS = re.compile(r"\b(?:\d+ passed|build succeeded|tests passed|exit code 0)\b|构建成功|测试通过", re.I)
_TERMS = re.compile(r"[a-z][a-z0-9_-]{2,}|[\u3400-\u9fff]{2,}", re.I)
def executed_evidence(capsule: ThreeTierCapsule, trajectory: dict) -> bool:
    steps = trajectory.get("steps", [])
    if not steps:
        return False
    return any(steps[0]["start"] <= item.active_sec <= steps[-1]["end"] for item in capsule.evidence_slices)


_LEISURE = re.compile(r"\b(?:tiktok|netflix|twitch|douyin|bilibili|instagram|steam)\b|抖音|哔哩哔哩", re.I)


def terms(text: str) -> set[str]:
    words = set()
    for token in _TERMS.findall(text.lower()):
        if token[0].isascii():
            words.add(token)
        else:
            words.update(token[i:i + 2] for i in range(len(token) - 1))
    return words - {"the", "and", "with", "for", "今天", "继续", "完成", "一下", "一个", "当前"}


@dataclass(slots=True)
class Episode:
    role: str
    app: str
    title: str
    start: float
    excerpt: str
    end: float


class TaskTracker:
    """Detect sustained observable departures and link likely troubleshooting steps."""

    def __init__(self, drift_after: float = 25, cooldown: float = 180) -> None:
        self.episodes: deque[Episode] = deque(maxlen=24)
        self.drift_after = drift_after
        self.cooldown = cooldown
        self.last_cue = -float("inf")
        self.off_task_since: float | None = None
        self.time_cue_sent = False
        self.state: dict = {"status": "uncertain"}
        self.trajectory: dict | None = None

    @staticmethod
    def role(app: str, title: str, text: str) -> str:
        base = f"{app} {title}".lower()
        if _ERROR.search(text) and any(x in base for x in ("terminal", "iterm", "wezterm", "warp", "zsh", "pytest", "console")):
            return "error"
        if _SUCCESS.search(text) and any(x in base for x in ("terminal", "iterm", "wezterm", "warp", "zsh", "pytest", "console")):
            return "success"
        if any(x in base for x in ("chrome", "safari", "firefox", "edge", "browser", "arc")):
            return "reference"
        if any(x in base for x in ("vscode", "visual studio", "code", "xcode", "cursor", "pycharm", "zed", "editor")):
            return "edit"
        return "other"

    def observe(self, event: FrameEvent, goal: str, target_minutes: int, *, idle_seconds: float = 0) -> str:
        now = event.active_sec
        goal_words = terms(goal)
        title = event.window_title
        text = event.readable_text()
        visible = f"{event.app_hint} {title} {text}"
        overlap = goal_words & terms(visible)
        related = len(overlap) >= (1 if len(goal_words) < 4 else 2)
        role = self.role(event.app_hint, title, text)
        if not event.is_static and idle_seconds < 45 and (text or title):
            self._record(Episode(role, event.app_hint, title, now, text[:350], now))
        trajectory = self.trajectory or {}
        evidence = trajectory.get("steps", [])
        linked = any(
            step["app"] == event.app_hint and step["title"] == title for step in evidence
        )
        drifting = bool(goal_words and not related and not linked and _LEISURE.search(f"{event.app_hint} {title}"))
        if event.is_static or idle_seconds >= 45 or not goal_words or (not text and not title):
            status = "uncertain"
            self.off_task_since = None
        elif drifting:
            if self.off_task_since is None:
                self.off_task_since = now
            status = "possibly_away" if now - self.off_task_since >= self.drift_after else "uncertain"
        else:
            self.off_task_since = None
            status = "on_task" if related or linked else "uncertain"
        previous_status = self.state.get("status")
        self.state = {
            "status": status,
            "app": event.app_hint,
            "target_minutes": target_minutes,
            "elapsed_seconds": round(now),
            "trajectory": self.trajectory,
            "returned_to_task": previous_status == "possibly_away" and status == "on_task",
        }
        if idle_seconds >= 45 or now - self.last_cue < self.cooldown:
            return ""
        if status == "possibly_away":
            self.last_cue = now
            return "要回到刚才的目标吗？"
        if not self.time_cue_sent and goal_words and now >= target_minutes * 60:
            self.time_cue_sent = True
            self.last_cue = now
            return "到你设定的时间了。要继续，还是歇一下？"
        return ""

    def _record(self, episode: Episode) -> None:
        prior = self.episodes[-1] if self.episodes else None
        if prior and (prior.role, prior.app, prior.title) == (episode.role, episode.app, episode.title):
            prior.end = episode.end
            if episode.excerpt:
                prior.excerpt = episode.excerpt
        else:
            self.episodes.append(episode)
        recent = [e for e in self.episodes if episode.end - e.end <= 420]
        failure = next((i for i in range(len(recent) - 1, -1, -1) if recent[i].role == "error"), None)
        if failure is None:
            return
        error = recent[failure]
        common = terms(error.excerpt + " " + error.title)
        common -= {"error", "failed", "test", "tests", "traceback", "terminal", "exception", "zsh", "pytest", "python", "npm", "node", "passed", "build", "testcase", "assertionerror"}
        tail = recent[failure + 1:]
        reference = next((e for e in tail if e.role == "reference" and common & terms(e.excerpt + " " + e.title)), None)
        edit = next((e for e in tail if e.role == "edit" and (reference is None or e.start >= reference.start) and common & terms(e.excerpt + " " + e.title)), None)
        result = next((e for e in tail if edit and e.role == "success" and e.start >= edit.start and e.app == error.app and common & terms(e.excerpt + " " + e.title)), None)
        steps = [e for e in (error, reference, edit, result) if e is not None]
        self.trajectory = {
            "reason": "可能是为了排查前面出现的报错" if reference else "",
            "outcome": "check_passed" if result else "unverified",
            "steps": [{"kind": e.role, "app": e.app, "title": e.title, "start": e.start, "end": e.end} for e in steps],
        }

    def dismiss(self, now: float) -> None:
        self.last_cue = now
        self.off_task_since = None
