"""System-level Context Manager: TokenBudget, CompressionBoundary, PrefixCache, and VisualDedup."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from typing import Any


def estimate_tokens(text: str) -> int:
    """Fast bilingual token estimator (CJK ~1.3 tok/char, ASCII ~0.28 tok/char)."""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return max(1, int(round(cjk * 1.3 + other * 0.28)))


@dataclass(slots=True)
class TokenBudget:
    """Explicit per-bucket token allocation preventing context overflow."""

    total_limit: int = 8192
    system_prefix: int = 1200
    memory_slots: int = 1600
    screen_context: int = 2000
    chat_history: int = 2000
    reserve_output: int = 1392

    def trim_text(self, text: str, max_tokens: int) -> str:
        if not text or max_tokens <= 0:
            return ""
        if estimate_tokens(text) <= max_tokens:
            return text
        ratio = max_tokens / max(1, estimate_tokens(text))
        cut = max(16, int(len(text) * ratio * 0.92))
        return text[:cut].rstrip() + " …[truncated]"


@dataclass(slots=True)
class ContextUsage:
    """Per-call context assembly telemetry."""

    prefix_tokens: int = 0
    memory_tokens: int = 0
    screen_tokens: int = 0
    chat_tokens: int = 0
    total_tokens: int = 0
    budget_limit: int = 8192
    compressed_turns: int = 0
    deduped_visual_refs: int = 0
    prefix_hash: str = ""
    prefix_cache_reused: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "prefix_tokens": self.prefix_tokens,
            "memory_tokens": self.memory_tokens,
            "screen_tokens": self.screen_tokens,
            "chat_tokens": self.chat_tokens,
            "total_tokens": self.total_tokens,
            "budget_limit": self.budget_limit,
            "compressed_turns": self.compressed_turns,
            "deduped_visual_refs": self.deduped_visual_refs,
            "prefix_hash": self.prefix_hash,
            "prefix_cache_reused": self.prefix_cache_reused,
        }


class ContextPrefixState:
    """Tracks stable invariant prompt prefixes to maximize cloud KV/Prompt Cache hits."""

    def __init__(self) -> None:
        self._last_hash: str = ""
        self._hits: int = 0
        self._misses: int = 0

    def register(self, static_prefix: str) -> tuple[str, bool]:
        digest = hashlib.sha256(static_prefix.encode("utf-8")).hexdigest()[:16]
        reused = bool(self._last_hash and digest == self._last_hash)
        if reused:
            self._hits += 1
        else:
            self._misses += 1
            self._last_hash = digest
        return digest, reused

    @property
    def hit_rate(self) -> float:
        total = self._hits + self._misses
        return round(self._hits / total, 3) if total else 0.0


class VisualContextReferenceTracker:
    """Tracks visual slices already sent to the model to avoid redundant image billing."""

    def __init__(self, max_entries: int = 256) -> None:
        self._max_entries = max_entries
        self._seen: dict[str, str] = {}  # content_hash -> slice_id

    def filter_slices(
        self, slices: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[str], int]:
        """Return (new_slices_to_encode, already_seen_refs, deduped_count)."""
        new_slices: list[dict[str, Any]] = []
        seen_refs: list[str] = []
        deduped = 0
        for sl in slices:
            sid = str(sl.get("slice_id") or "")
            raw_key = str(sl.get("image_b64") or sl.get("ocr_excerpt") or sid)
            digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:16]
            if digest in self._seen:
                seen_refs.append(self._seen[digest])
                deduped += 1
            else:
                if len(self._seen) >= self._max_entries:
                    self._seen.pop(next(iter(self._seen)))
                self._seen[digest] = sid or digest
                new_slices.append(sl)
        return new_slices, seen_refs, deduped

    def reset(self) -> None:
        self._seen.clear()


class CompressionBoundary:
    """Compresses older chat turns when history exceeds its token budget."""

    def __init__(self, keep_recent_turns: int = 4) -> None:
        self.keep_recent_turns = max(1, keep_recent_turns)

    def apply(
        self,
        turns: list[dict[str, Any]],
        max_tokens: int,
    ) -> tuple[str, int]:
        """Return (formatted_history_text, compressed_turn_count)."""
        if not turns:
            return "", 0
        formatted_all = "\n".join(
            f"[{t.get('role', 'user')}] {str(t.get('text', '')).strip()}"
            for t in turns
            if str(t.get("text", "")).strip()
        )
        if estimate_tokens(formatted_all) <= max_tokens:
            return formatted_all, 0

        split_idx = max(0, len(turns) - self.keep_recent_turns)
        older = turns[:split_idx]
        recent = turns[split_idx:]

        older_bullets = [
            f"- {t.get('role', 'user')}: {str(t.get('text', '')).strip()[:60]}"
            for t in older[-8:]
            if str(t.get("text", "")).strip()
        ]
        summary_block = (
            "【早期对话压缩摘要】\n" + "\n".join(older_bullets)
            if older_bullets
            else ""
        )
        recent_block = "\n".join(
            f"[{t.get('role', 'user')}] {str(t.get('text', '')).strip()}"
            for t in recent
            if str(t.get("text", "")).strip()
        )
        combined = (summary_block + "\n\n【近期对话】\n" + recent_block).strip()
        budget = TokenBudget()
        return budget.trim_text(combined, max_tokens), len(older)


class ContextAssembler:
    """Assembles cache-friendly static prefix + budgeted volatile suffix."""

    def __init__(
        self,
        *,
        budget: TokenBudget | None = None,
        prefix_state: ContextPrefixState | None = None,
        visual_tracker: VisualContextReferenceTracker | None = None,
        boundary: CompressionBoundary | None = None,
    ) -> None:
        self.budget = budget or TokenBudget()
        self.prefix_state = prefix_state or ContextPrefixState()
        self.visual_tracker = visual_tracker or VisualContextReferenceTracker()
        self.boundary = boundary or CompressionBoundary()

    def assemble(
        self,
        *,
        static_prefix: str,
        memory_context: str = "",
        screen_context: str = "",
        visual_slices: list[dict[str, Any]] | None = None,
        chat_turns: list[dict[str, Any]] | None = None,
        user_query: str = "",
    ) -> tuple[str, str, ContextUsage]:
        sys_text = self.budget.trim_text(static_prefix, self.budget.system_prefix)
        prefix_hash, reused = self.prefix_state.register(sys_text)

        mem_text = self.budget.trim_text(memory_context, self.budget.memory_slots)

        deduped = 0
        visual_note = ""
        if visual_slices:
            new_s, seen_refs, deduped = self.visual_tracker.filter_slices(visual_slices)
            parts: list[str] = []
            if new_s:
                parts.append(
                    "新增视觉切片: "
                    + " | ".join(
                        f"{s.get('slice_id', '')}:{str(s.get('ocr_excerpt', ''))[:80]}"
                        for s in new_s[:4]
                    )
                )
            if seen_refs:
                parts.append("复用已编码切片引用: " + ", ".join(seen_refs[:6]))
            visual_note = "\n".join(parts)

        raw_screen = "\n".join(p for p in (screen_context, visual_note) if p).strip()
        scr_text = self.budget.trim_text(raw_screen, self.budget.screen_context)

        chat_text, compressed = self.boundary.apply(
            chat_turns or [], self.budget.chat_history
        )

        sections = [
            f"## 长期记忆槽位\n{mem_text}" if mem_text else "",
            f"## 当前桌面上下文\n{scr_text}" if scr_text else "",
            f"## 会话历史\n{chat_text}" if chat_text else "",
            f"## 当前请求\n{user_query.strip()}" if user_query.strip() else "",
        ]
        user_prompt = "\n\n".join(s for s in sections if s)

        p_tok = estimate_tokens(sys_text)
        m_tok = estimate_tokens(mem_text)
        s_tok = estimate_tokens(scr_text)
        c_tok = estimate_tokens(chat_text)
        q_tok = estimate_tokens(user_query)

        usage = ContextUsage(
            prefix_tokens=p_tok,
            memory_tokens=m_tok,
            screen_tokens=s_tok,
            chat_tokens=c_tok,
            total_tokens=p_tok + m_tok + s_tok + c_tok + q_tok,
            budget_limit=self.budget.total_limit,
            compressed_turns=compressed,
            deduped_visual_refs=deduped,
            prefix_hash=prefix_hash,
            prefix_cache_reused=reused,
        )
        return sys_text, user_prompt, usage
