"""Slot-based verifiable Markdown memory router with active -> paused -> archived lifecycle."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import time
from typing import Any

from codesk.core.context_manager import estimate_tokens

VALID_DOMAINS = ("projects", "topics", "habits", "stop_points")


def _slugify(text: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", (text or "slot").strip().lower())
    return cleaned.strip("_")[:42] or "slot"


def _keywords(text: str) -> set[str]:
    tokens = re.findall(r"[a-zA-Z0-9_]{2,}|[\u4e00-\u9fff]{2,}", (text or "").lower())
    return set(tokens)


@dataclass
class MemorySlot:
    """Metadata for a single long-term memory slot."""

    slot_id: str
    domain: str
    title: str
    summary: str
    status: str = "active"  # active | paused | archived
    pinned: bool = False
    created_at: float = 0.0
    last_active_at: float = 0.0
    entry_count: int = 1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SlotMemoryRouter:
    """Manages domain-partitioned Markdown memory slots with automatic hot/cold lifecycle.

    Layout under ``root_dir``:
    - ``_slots/{domain}.json``: slot metadata index
    - ``{domain}/{slot_id}/main.md``: human-readable auditable Markdown log
    """

    def __init__(self, root_dir: str | Path) -> None:
        self.root = Path(root_dir)
        self.meta_dir = self.root / "_slots"
        self.meta_dir.mkdir(parents=True, exist_ok=True)
        for d in VALID_DOMAINS:
            (self.root / d).mkdir(parents=True, exist_ok=True)

    def _meta_path(self, domain: str) -> Path:
        dom = domain if domain in VALID_DOMAINS else "topics"
        return self.meta_dir / f"{dom}.json"

    def _load_slots(self, domain: str) -> list[MemorySlot]:
        path = self._meta_path(domain)
        if not path.is_file():
            return []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return [MemorySlot(**item) for item in raw if isinstance(item, dict)]
        except Exception:
            return []

    def _save_slots(self, domain: str, slots: list[MemorySlot]) -> None:
        path = self._meta_path(domain)
        path.write_text(
            json.dumps([s.to_dict() for s in slots], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _slot_md_path(self, domain: str, slot_id: str) -> Path:
        dom = domain if domain in VALID_DOMAINS else "topics"
        p = self.root / dom / slot_id / "main.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def route_and_write(
        self,
        *,
        domain: str,
        title: str,
        content: str,
        summary: str = "",
        pinned: bool = False,
        now_ts: float | None = None,
        capsule_id: str | None = None,
    ) -> tuple[MemorySlot, str]:
        """Match an existing active/paused slot or create a new one (zero-LLM fast path).

        Returns ``(slot, mode)`` where ``mode`` is ``"created"`` or ``"appended"``.
        """
        dom = domain if domain in VALID_DOMAINS else "topics"
        ts = now_ts if now_ts is not None else time.time()
        stamp = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
        marker_line = f"<!-- capsule:{capsule_id} -->\n" if capsule_id else ""
        slots = self._load_slots(dom)

        q_kw = _keywords(f"{title} {summary}")
        matched: MemorySlot | None = None
        best_overlap = 0.0
        for s in slots:
            if s.status == "archived":
                continue
            if s.title.strip().lower() == title.strip().lower():
                matched = s
                break
            s_kw = _keywords(f"{s.title} {s.summary}")
            if q_kw and s_kw:
                overlap = len(q_kw & s_kw) / max(1, min(len(q_kw), len(s_kw)))
                if overlap >= 0.5 and overlap > best_overlap:
                    best_overlap = overlap
                    matched = s

        if matched is not None:
            matched.last_active_at = ts
            matched.status = "active"
            matched.entry_count += 1
            if summary:
                matched.summary = summary[:160]
            if pinned:
                matched.pinned = True
            md_path = self._slot_md_path(dom, matched.slot_id)
            existing = md_path.read_text(encoding="utf-8") if md_path.is_file() else f"# {matched.title}\n"
            entry = f"\n## {stamp}\n{marker_line}{content.strip()}\n"
            md_path.write_text(existing.rstrip() + "\n" + entry, encoding="utf-8")
            self._save_slots(dom, slots)
            return matched, "appended"

        slot_id = f"{_slugify(title)}_{int(ts) % 100000}"
        new_slot = MemorySlot(
            slot_id=slot_id,
            domain=dom,
            title=title.strip() or "未命名主题",
            summary=(summary or content).strip()[:160],
            status="active",
            pinned=pinned,
            created_at=ts,
            last_active_at=ts,
            entry_count=1,
        )
        slots.append(new_slot)
        md_path = self._slot_md_path(dom, slot_id)
        md_path.write_text(
            f"# {new_slot.title}\n\n> Domain: `{dom}` · Created: {stamp}\n\n## {stamp}\n{marker_line}{content.strip()}\n",
            encoding="utf-8",
        )
        self._save_slots(dom, slots)
        return new_slot, "created"

    def remove_capsule(self, capsule_id: str) -> int:
        """Purge all slot Markdown entries and slot summaries linked to ``capsule_id``."""
        marker = f"<!-- capsule:{capsule_id} -->"
        removed_sections = 0
        for dom in VALID_DOMAINS:
            slots = self._load_slots(dom)
            kept_slots: list[MemorySlot] = []
            changed = False
            for s in slots:
                md_path = self.root / dom / s.slot_id / "main.md"
                if not md_path.is_file():
                    kept_slots.append(s)
                    continue
                text = md_path.read_text(encoding="utf-8")
                if marker not in text:
                    kept_slots.append(s)
                    continue
                changed = True
                sections = re.split(r"(?=\n## )", text)
                kept_secs = [sec for sec in sections if marker not in sec]
                removed_sections += len(sections) - len(kept_secs)
                entry_secs = [sec for sec in kept_secs if sec.lstrip().startswith("## ")]
                if not entry_secs:
                    md_path.unlink(missing_ok=True)
                    try:
                        md_path.parent.rmdir()
                    except OSError:
                        pass
                    continue
                md_path.write_text("".join(kept_secs).rstrip() + "\n", encoding="utf-8")
                s.entry_count = len(entry_secs)
                # Recompute summary from the latest remaining entry so purged text does not linger in metadata
                last_lines = [
                    ln.strip()
                    for ln in entry_secs[-1].splitlines()
                    if ln.strip() and not ln.strip().startswith("## ") and not ln.strip().startswith("<!-- ")
                ]
                s.summary = (" ".join(last_lines))[:160]
                kept_slots.append(s)
            if changed:
                self._save_slots(dom, kept_slots)
        return removed_sections

    def audit_lifecycle(
        self,
        *,
        now_ts: float | None = None,
        pause_after_days: int = 30,
        archive_after_days: int = 90,
    ) -> dict[str, int]:
        """Downgrade stale non-pinned slots: active -> paused (30d) -> archived (90d)."""
        now = now_ts if now_ts is not None else time.time()
        pause_sec = pause_after_days * 86400.0
        archive_sec = archive_after_days * 86400.0
        transitions = {"paused": 0, "archived": 0}

        for dom in VALID_DOMAINS:
            slots = self._load_slots(dom)
            changed = False
            for s in slots:
                if s.pinned or s.status == "archived":
                    continue
                idle = max(0.0, now - s.last_active_at)
                if idle >= archive_sec and s.status != "archived":
                    s.status = "archived"
                    transitions["archived"] += 1
                    changed = True
                elif idle >= pause_sec and s.status == "active":
                    s.status = "paused"
                    transitions["paused"] += 1
                    changed = True
            if changed:
                self._save_slots(dom, slots)
        return transitions

    def retrieve_for_context(
        self,
        query: str,
        *,
        max_tokens: int = 1200,
        domains: tuple[str, ...] = VALID_DOMAINS,
        project: str | None = None,
    ) -> str:
        """Retrieve relevant active/pinned memory slots bounded by ``max_tokens``."""
        q_kw = _keywords(query)
        candidates: list[tuple[float, MemorySlot]] = []
        for dom in domains:
            for s in self._load_slots(dom):
                if s.status == "archived" or (project is not None and s.title.casefold() != project.casefold()):
                    continue
                s_kw = _keywords(f"{s.title} {s.summary}")
                overlap = (len(q_kw & s_kw) / max(1, len(q_kw))) if q_kw else 0.0
                score = (2.0 if s.pinned else 0.0) + (1.0 if s.status == "active" else 0.3) + overlap * 3.0
                candidates.append((score, s))

        candidates.sort(key=lambda x: (x[0], x[1].last_active_at), reverse=True)
        lines: list[str] = []
        used = 0
        for _score, slot in candidates:
            line = f"- [{slot.domain}/{slot.status}] **{slot.title}**: {slot.summary}"
            tok = estimate_tokens(line)
            if used + tok > max_tokens:
                break
            lines.append(line)
            used += tok
        return "\n".join(lines)

    def list_all_slots(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for dom in VALID_DOMAINS:
            for s in self._load_slots(dom):
                out.append(s.to_dict())
        return out
