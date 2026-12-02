"""SQLite persistence store for CoDesk sessions, goals, capsules, knowledge, rules, receipts, and traces."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any

from codesk.core.cognitive_gap import KnowledgeEntry
from codesk.core.daily_kb import DailyGoal, PreferenceRule
from codesk.core.grounding import ThreeTierCapsule
from codesk.core.privacy import RedactionReceipt


class CoDeskStore:
    """Thread-safe SQLite store backing CoDesk's persistent workspace memory."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        self._lock = threading.RLock()
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        if self.db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA secure_delete=ON;")
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    goal_title TEXT NOT NULL DEFAULT '',
                    capture_mode TEXT NOT NULL DEFAULT 'pixel_only',
                    strategy TEXT NOT NULL DEFAULT 'auto',
                    status TEXT NOT NULL DEFAULT 'active',
                    started_at REAL NOT NULL,
                    ended_at REAL,
                    active_sec REAL NOT NULL DEFAULT 0.0,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS daily_goals (
                    goal_id TEXT PRIMARY KEY,
                    date_str TEXT NOT NULL,
                    title TEXT NOT NULL,
                    target_minutes INTEGER NOT NULL DEFAULT 60,
                    completed_minutes REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'active'
                );

                CREATE TABLE IF NOT EXISTS capsules (
                    capsule_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'draft',
                    salience_score REAL NOT NULL DEFAULT 0.0,
                    created_at REAL NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS knowledge_entries (
                    concept_key TEXT PRIMARY KEY,
                    concept TEXT NOT NULL,
                    familiarity REAL NOT NULL DEFAULT 0.0,
                    exposure_count INTEGER NOT NULL DEFAULT 1,
                    last_seen_ts REAL NOT NULL,
                    user_pinned INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS capsule_learning (
                    capsule_id TEXT NOT NULL,
                    concept_key TEXT NOT NULL,
                    PRIMARY KEY (capsule_id, concept_key)
                );

                CREATE TABLE IF NOT EXISTS preference_rules (
                    rule_id TEXT PRIMARY KEY,
                    scope TEXT NOT NULL,
                    rule_text TEXT NOT NULL,
                    source TEXT NOT NULL,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS redaction_receipts (
                    receipt_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    redacted_frames INTEGER NOT NULL DEFAULT 0,
                    deleted_bytes INTEGER NOT NULL DEFAULT 0,
                    timestamp REAL NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS traces (
                    span_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    ts REAL NOT NULL,
                    clock TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    duration_ms REAL NOT NULL DEFAULT 0.0,
                    payload_json TEXT NOT NULL DEFAULT '{}'
                );
                """
            )
            self._conn.commit()

    # -- Sessions --

    def save_session(
        self,
        session_id: str,
        *,
        goal_title: str = "",
        capture_mode: str = "pixel_only",
        strategy: str = "auto",
        status: str = "active",
        started_at: float | None = None,
        ended_at: float | None = None,
        active_sec: float = 0.0,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO sessions
                    (session_id, goal_title, capture_mode, strategy, status, started_at, ended_at, active_sec, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    goal_title=excluded.goal_title,
                    capture_mode=excluded.capture_mode,
                    strategy=excluded.strategy,
                    status=excluded.status,
                    ended_at=excluded.ended_at,
                    active_sec=excluded.active_sec,
                    metadata_json=excluded.metadata_json
                """,
                (
                    session_id,
                    goal_title,
                    capture_mode,
                    strategy,
                    status,
                    started_at if started_at is not None else time.time(),
                    ended_at,
                    float(active_sec),
                    json.dumps(metadata or {}, ensure_ascii=False),
                ),
            )
            self._conn.commit()

    def session_ids_for_goal(self, goal_title: str) -> set[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT session_id FROM sessions WHERE lower(trim(goal_title)) = ?", (goal_title,)
            )
            return {row["session_id"] for row in rows}

    def set_session_goal(self, session_id: str, goal_title: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE sessions SET goal_title = ? WHERE session_id = ?", (goal_title, session_id))

    def delete_session_traces(self, session_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM traces WHERE session_id = ?", (session_id,))

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            if row is None:
                return None
            return {
                "session_id": row["session_id"],
                "goal_title": row["goal_title"],
                "capture_mode": row["capture_mode"],
                "strategy": row["strategy"],
                "status": row["status"],
                "started_at": row["started_at"],
                "ended_at": row["ended_at"],
                "active_sec": row["active_sec"],
                "metadata": json.loads(row["metadata_json"] or "{}"),
            }

    def list_sessions(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM sessions ORDER BY started_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [
                {
                    "session_id": r["session_id"],
                    "goal_title": r["goal_title"],
                    "capture_mode": r["capture_mode"],
                    "strategy": r["strategy"],
                    "status": r["status"],
                    "started_at": r["started_at"],
                    "ended_at": r["ended_at"],
                    "active_sec": r["active_sec"],
                    "metadata": json.loads(r["metadata_json"] or "{}"),
                }
                for r in rows
            ]

    # -- Daily Goals --

    def save_goal(self, goal: DailyGoal) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO daily_goals (goal_id, date_str, title, target_minutes, completed_minutes, status)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(goal_id) DO UPDATE SET
                    date_str=excluded.date_str,
                    title=excluded.title,
                    target_minutes=excluded.target_minutes,
                    completed_minutes=excluded.completed_minutes,
                    status=excluded.status
                """,
                (
                    goal.goal_id,
                    goal.date_str,
                    goal.title,
                    goal.target_minutes,
                    goal.completed_minutes,
                    goal.status,
                ),
            )
            self._conn.commit()

    def list_goals(self, date_str: str | None = None) -> list[DailyGoal]:
        with self._lock:
            if date_str is not None:
                rows = self._conn.execute(
                    "SELECT * FROM daily_goals WHERE date_str = ? ORDER BY rowid ASC",
                    (date_str,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM daily_goals ORDER BY rowid ASC"
                ).fetchall()
            return [
                DailyGoal(
                    goal_id=r["goal_id"],
                    date_str=r["date_str"],
                    title=r["title"],
                    target_minutes=r["target_minutes"],
                    completed_minutes=r["completed_minutes"],
                    status=r["status"],
                )
                for r in rows
            ]

    # -- Capsules --

    def save_capsule(self, capsule: ThreeTierCapsule) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO capsules (capsule_id, session_id, strategy, title, status, salience_score, created_at, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(capsule_id) DO UPDATE SET
                    strategy=excluded.strategy,
                    title=excluded.title,
                    status=excluded.status,
                    salience_score=excluded.salience_score,
                    payload_json=excluded.payload_json
                """,
                (
                    capsule.capsule_id,
                    capsule.session_id,
                    capsule.strategy,
                    capsule.title,
                    capsule.status,
                    capsule.salience_score,
                    capsule.created_at,
                    json.dumps(capsule.to_dict(), ensure_ascii=False),
                ),
            )
            self._conn.commit()

    def get_capsule(self, capsule_id: str) -> ThreeTierCapsule | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload_json FROM capsules WHERE capsule_id = ?",
                (capsule_id,),
            ).fetchone()
            if row is None:
                return None
            return ThreeTierCapsule.from_dict(json.loads(row["payload_json"]))

    def checkpoint_privacy(self) -> None:
        with self._lock:
            busy, _, _ = self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if busy:
                raise RuntimeError("SQLite privacy checkpoint is busy; retry deletion.")

    def delete_capsule(self, capsule_id: str) -> bool:
        """Hard-delete a capsule row from SQLite so no text or evidence thumbnails remain."""
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM capsules WHERE capsule_id = ?",
                (capsule_id,),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def delete_traces_for_capsules(self, capsule_ids: list[str]) -> int:
        """Remove trace rows whose payload references any hard-deleted capsule_id."""
        if not capsule_ids:
            return 0
        with self._lock:
            removed = 0
            for cid in capsule_ids:
                cur = self._conn.execute(
                    "DELETE FROM traces WHERE payload_json LIKE ? OR summary LIKE ?",
                    (f"%{cid}%", f"%{cid}%"),
                )
                removed += cur.rowcount
            self._conn.commit()
            return removed

    def list_capsules(self, session_id: str | None = None) -> list[ThreeTierCapsule]:
        with self._lock:
            if session_id is not None:
                rows = self._conn.execute(
                    "SELECT payload_json FROM capsules WHERE session_id = ? ORDER BY created_at DESC",
                    (session_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT payload_json FROM capsules ORDER BY created_at DESC"
                ).fetchall()
            return [
                ThreeTierCapsule.from_dict(json.loads(r["payload_json"])) for r in rows
            ]

    # -- Knowledge Entries --

    def save_knowledge_entry(self, entry: KnowledgeEntry, *, capsule_id: str = "") -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO knowledge_entries (concept_key, concept, familiarity, exposure_count, last_seen_ts, user_pinned)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(concept_key) DO UPDATE SET
                    concept=excluded.concept,
                    familiarity=excluded.familiarity,
                    exposure_count=excluded.exposure_count,
                    last_seen_ts=excluded.last_seen_ts,
                    user_pinned=excluded.user_pinned
                """,
                (
                    entry.concept.strip().lower(),
                    entry.concept.strip(),
                    entry.familiarity,
                    entry.exposure_count,
                    entry.last_seen_ts,
                    1 if entry.user_pinned else 0,
                ),
            )
            if capsule_id:
                self._conn.execute(
                    "INSERT OR IGNORE INTO capsule_learning VALUES (?, ?)",
                    (capsule_id, entry.concept.strip().lower()),
                )
            self._conn.commit()

    def list_knowledge_entries(self) -> list[KnowledgeEntry]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM knowledge_entries ORDER BY last_seen_ts DESC"
            ).fetchall()
            return [
                KnowledgeEntry(
                    concept=r["concept"],
                    familiarity=r["familiarity"],
                    exposure_count=r["exposure_count"],
                    last_seen_ts=r["last_seen_ts"],
                    user_pinned=bool(r["user_pinned"]),
                )
                for r in rows
            ]

    # -- Preference Rules --

    def save_preference_rule(self, rule: PreferenceRule) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO preference_rules (rule_id, scope, rule_text, source, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(rule_id) DO UPDATE SET
                    scope=excluded.scope,
                    rule_text=excluded.rule_text,
                    source=excluded.source
                """,
                (
                    rule.rule_id,
                    rule.scope,
                    rule.rule_text,
                    rule.source,
                    rule.created_at,
                ),
            )
            self._conn.commit()

    def delete_preference_rule(self, rule_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM preference_rules WHERE rule_id = ?", (rule_id,))

    def forget_concepts(self, concepts: set[str], capsule_ids: list[str]) -> set[str]:
        with self._lock, self._conn:
            keys = {concept.strip().lower() for concept in concepts}
            for capsule_id in capsule_ids:
                rows = self._conn.execute(
                    "SELECT concept_key FROM capsule_learning WHERE capsule_id = ?", (capsule_id,)
                )
                keys.update(row["concept_key"] for row in rows)
            for key in sorted(keys):
                self._conn.execute("DELETE FROM knowledge_entries WHERE concept_key = ?", (key,))
                self._conn.execute("DELETE FROM capsule_learning WHERE concept_key = ?", (key,))
            return keys

    def list_preference_rules(self, scope: str | None = None) -> list[PreferenceRule]:
        with self._lock:
            if scope is not None:
                rows = self._conn.execute(
                    "SELECT * FROM preference_rules WHERE scope IN ('global', ?) ORDER BY created_at ASC",
                    (scope,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM preference_rules ORDER BY created_at ASC"
                ).fetchall()
            return [
                PreferenceRule(
                    rule_id=r["rule_id"],
                    scope=r["scope"],
                    rule_text=r["rule_text"],
                    source=r["source"],
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    # -- Redaction Receipts --

    def save_redaction_receipt(self, receipt: RedactionReceipt) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO redaction_receipts (receipt_id, session_id, redacted_frames, deleted_bytes, timestamp, payload_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(receipt_id) DO UPDATE SET
                    redacted_frames=excluded.redacted_frames,
                    deleted_bytes=excluded.deleted_bytes,
                    payload_json=excluded.payload_json
                """,
                (
                    receipt.receipt_id,
                    receipt.session_id,
                    receipt.redacted_frames,
                    receipt.deleted_bytes,
                    receipt.timestamp,
                    json.dumps(receipt.to_dict(), ensure_ascii=False),
                ),
            )
            self._conn.commit()

    def list_redaction_receipts(
        self, session_id: str | None = None
    ) -> list[RedactionReceipt]:
        with self._lock:
            if session_id is not None:
                rows = self._conn.execute(
                    "SELECT payload_json FROM redaction_receipts WHERE session_id = ? ORDER BY timestamp DESC",
                    (session_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT payload_json FROM redaction_receipts ORDER BY timestamp DESC"
                ).fetchall()
            return [
                RedactionReceipt.from_dict(json.loads(r["payload_json"])) for r in rows
            ]

    # -- Traces --

    def save_trace(
        self,
        *,
        span_id: str,
        session_id: str,
        ts: float,
        clock: str,
        kind: str,
        title: str,
        summary: str,
        duration_ms: float,
        payload: dict[str, Any],
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO traces (span_id, session_id, ts, clock, kind, title, summary, duration_ms, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(span_id) DO UPDATE SET
                    summary=excluded.summary,
                    duration_ms=excluded.duration_ms,
                    payload_json=excluded.payload_json
                """,
                (
                    span_id,
                    session_id,
                    ts,
                    clock,
                    kind,
                    title,
                    summary,
                    float(duration_ms),
                    json.dumps(payload, ensure_ascii=False),
                ),
            )
            self._conn.commit()

    def list_traces(
        self, session_id: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        with self._lock:
            if session_id is not None:
                rows = self._conn.execute(
                    "SELECT * FROM traces WHERE session_id = ? ORDER BY ts DESC LIMIT ?",
                    (session_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM traces ORDER BY ts DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [
                {
                    "span_id": r["span_id"],
                    "session_id": r["session_id"],
                    "ts": r["ts"],
                    "clock": r["clock"],
                    "kind": r["kind"],
                    "title": r["title"],
                    "summary": r["summary"],
                    "duration_ms": r["duration_ms"],
                    "payload": json.loads(r["payload_json"] or "{}"),
                }
                for r in rows
            ]
