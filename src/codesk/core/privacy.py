"""PrivacyGate: pre-ingestion segment redaction, secret masking, and hard-delete receipts."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
import time
from typing import Any
import uuid

from codesk.core.workspace_graph import FrameEvent

_DEFAULT_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"(?i)(password|passwd|api[_-]?key|secret|token)\s*[:=]\s*\S+"),
    re.compile(r"\b\d{15,19}\b"),  # bank/card-like digit strings
)


@dataclass(slots=True)
class RedactionRule:
    """A privacy rule matching either a time segment, app name, or text regex."""

    rule_id: str
    kind: str  # time_range | app_block | text_pattern
    pattern: str = ""
    start_sec: float | None = None
    end_sec: float | None = None
    reason: str = "privacy_redaction"

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "kind": self.kind,
            "pattern": self.pattern,
            "start_sec": self.start_sec,
            "end_sec": self.end_sec,
            "reason": self.reason,
        }


@dataclass(slots=True)
class RedactionReceipt:
    """Auditable hard-delete receipt generated whenever frames/bytes are redacted."""

    receipt_id: str
    session_id: str
    redacted_frames: int
    deleted_bytes: int
    timestamp: float = field(default_factory=time.time)
    rule_ids: list[str] = field(default_factory=list)
    reason: str = "privacy_redaction"

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "session_id": self.session_id,
            "redacted_frames": self.redacted_frames,
            "deleted_bytes": self.deleted_bytes,
            "timestamp": self.timestamp,
            "rule_ids": list(self.rule_ids),
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RedactionReceipt:
        return cls(
            receipt_id=str(data.get("receipt_id", "")),
            session_id=str(data.get("session_id", "")),
            redacted_frames=int(data.get("redacted_frames", 0)),
            deleted_bytes=int(data.get("deleted_bytes", 0)),
            timestamp=float(data.get("timestamp", time.time())),
            rule_ids=[str(r) for r in data.get("rule_ids", [])],
            reason=str(data.get("reason", "privacy_redaction")),
        )


class PrivacyGate:
    """Enforces pre-ingestion segment deletion and secret masking before any LLM call."""

    def __init__(self, rules: list[RedactionRule] | None = None) -> None:
        self._rules: list[RedactionRule] = list(rules or [])
        self._receipts: list[RedactionReceipt] = []

    def add_rule(self, rule: RedactionRule) -> None:
        """Register a persistent redaction rule."""
        self._rules.append(rule)

    def list_rules(self) -> list[RedactionRule]:
        return list(self._rules)

    def list_receipts(self, session_id: str | None = None) -> list[RedactionReceipt]:
        if session_id is None:
            return list(self._receipts)
        return [r for r in self._receipts if r.session_id == session_id]

    def redact_text(
        self, text: str, *, extra_rules: list[RedactionRule] | None = None
    ) -> str:
        """Mask secrets and user-specified text patterns before sending text downstream."""
        if not text:
            return ""
        masked = text
        for pat in _DEFAULT_SECRET_PATTERNS:
            masked = pat.sub("[REDACTED]", masked)
        for rule in [*self._rules, *(extra_rules or [])]:
            if rule.kind == "text_pattern" and rule.pattern:
                try:
                    masked = re.sub(rule.pattern, "[REDACTED]", masked, flags=re.IGNORECASE)
                except re.error:
                    masked = masked.replace(rule.pattern, "[REDACTED]")
        return masked

    def filter_events(
        self,
        session_id: str,
        events: list[FrameEvent],
        *,
        extra_rules: list[RedactionRule] | None = None,
        reason: str = "pre_ingestion_privacy_gate",
    ) -> tuple[list[FrameEvent], RedactionReceipt]:
        """Hard-delete matching frames and mask sensitive text, returning a receipt."""
        active_rules = [*self._rules, *(extra_rules or [])]
        kept: list[FrameEvent] = []
        redacted_frames = 0
        deleted_bytes = 0
        triggered_rules: list[str] = []

        for ev in events:
            matched_rule = self._match_drop_rule(ev, active_rules)
            if matched_rule is not None:
                redacted_frames += 1
                deleted_bytes += (
                    len(ev.image_b64.encode("utf-8"))
                    + len(ev.ocr_text.encode("utf-8"))
                    + len(ev.window_title.encode("utf-8"))
                    + len(ev.ax_summary.encode("utf-8"))
                )
                # Zero out sensitive fields in place to guarantee hard-delete semantics.
                ev.image_b64 = ""
                ev.ocr_text = ""
                ev.ocr_blocks = []
                ev.visual_summary = ""
                ev.window_title = ""
                ev.ax_summary = ""
                if matched_rule.rule_id not in triggered_rules:
                    triggered_rules.append(matched_rule.rule_id)
                continue

            orig_ocr = ev.ocr_text
            orig_title = ev.window_title
            orig_ax = ev.ax_summary
            ev.ocr_text = self.redact_text(ev.ocr_text, extra_rules=extra_rules)
            ev.visual_summary = self.redact_text(ev.visual_summary, extra_rules=extra_rules)
            ev.ocr_blocks = [
                {**block, "text": self.redact_text(str(block.get("text", "")), extra_rules=extra_rules)}
                for block in ev.ocr_blocks
            ]
            if ev.ocr_text != orig_ocr:
                ev.image_b64 = ""
            ev.window_title = self.redact_text(ev.window_title, extra_rules=extra_rules)
            ev.ax_summary = self.redact_text(ev.ax_summary, extra_rules=extra_rules)
            removed_chars = (
                max(0, len(orig_ocr.encode("utf-8")) - len(ev.ocr_text.encode("utf-8")))
                + max(0, len(orig_title.encode("utf-8")) - len(ev.window_title.encode("utf-8")))
                + max(0, len(orig_ax.encode("utf-8")) - len(ev.ax_summary.encode("utf-8")))
            )
            deleted_bytes += removed_chars
            kept.append(ev)

        receipt = RedactionReceipt(
            receipt_id=f"rcpt_{uuid.uuid4().hex[:10]}",
            session_id=session_id,
            redacted_frames=redacted_frames,
            deleted_bytes=deleted_bytes,
            timestamp=time.time(),
            rule_ids=triggered_rules,
            reason=reason,
        )
        self._receipts.append(receipt)
        return kept, receipt

    def redact_range(
        self,
        session_id: str,
        events: list[FrameEvent],
        start_sec: float,
        end_sec: float,
        *,
        reason: str = "user_requested_range_delete",
    ) -> tuple[list[FrameEvent], RedactionReceipt]:
        """Convenience helper to hard-delete all frames within ``[start_sec, end_sec]``."""
        rule = RedactionRule(
            rule_id=f"range_{uuid.uuid4().hex[:8]}",
            kind="time_range",
            start_sec=min(float(start_sec), float(end_sec)),
            end_sec=max(float(start_sec), float(end_sec)),
            reason=reason,
        )
        return self.filter_events(
            session_id, events, extra_rules=[rule], reason=reason
        )

    def _match_drop_rule(
        self, ev: FrameEvent, rules: list[RedactionRule]
    ) -> RedactionRule | None:
        for rule in rules:
            if rule.kind == "time_range":
                s = rule.start_sec if rule.start_sec is not None else float("-inf")
                e = rule.end_sec if rule.end_sec is not None else float("inf")
                if s <= ev.active_sec <= e:
                    return rule
            elif rule.kind == "app_block" and rule.pattern:
                if rule.pattern.lower() in (ev.app_hint or "").lower():
                    return rule
        return None
