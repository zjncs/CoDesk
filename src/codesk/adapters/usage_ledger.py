"""Lightweight JSONL LLM usage & cost ledger (one row per call, never breaks caller)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime
import json
from pathlib import Path
import time
from typing import Any

# Approximate CNY per 1M tokens (China mainland list price reference)
_DEFAULT_PRICE_PER_M: dict[str, tuple[float, float]] = {
    "qwen3-vl-plus": (1.0, 10.0),
    "qwen-vl-plus": (1.0, 10.0),
    "qwen-vl-max": (3.0, 9.0),
    "qwen-plus": (2.0, 8.0),
    "qwen-turbo": (0.3, 0.6),
    "qwen-max": (4.0, 12.0),
    "offline": (0.0, 0.0),
}


def estimate_cost_cny(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    cached_tokens: int = 0,
) -> float:
    low = (model or "").lower()
    in_price, out_price = (2.0, 8.0)
    for key, pair in _DEFAULT_PRICE_PER_M.items():
        if key in low:
            in_price, out_price = pair
            break
    uncached = max(0, prompt_tokens - cached_tokens)
    # Cached prefix typically billed at ~20% of input price
    cost = (uncached * in_price + cached_tokens * in_price * 0.2 + completion_tokens * out_price) / 1_000_000.0
    return round(cost, 6)


@dataclass(slots=True)
class UsageRecord:
    ts: float
    date_str: str
    tier: str  # vision | chat | memory
    model: str
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int = 0
    estimated_cost_cny: float = 0.0
    latency_ms: float = 0.0
    prefix_hash: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class UsageLedger:
    """Append-only JSONL usage tracker for transparent daily token & cost accounting."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def record(
        self,
        *,
        tier: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        cached_tokens: int = 0,
        latency_ms: float = 0.0,
        prefix_hash: str = "",
        ts: float | None = None,
    ) -> UsageRecord:
        now = ts if ts is not None else time.time()
        d_str = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        cost = estimate_cost_cny(model, prompt_tokens, completion_tokens, cached_tokens)
        rec = UsageRecord(
            ts=round(now, 3),
            date_str=d_str,
            tier=tier,
            model=model,
            prompt_tokens=int(prompt_tokens),
            completion_tokens=int(completion_tokens),
            cached_tokens=int(cached_tokens),
            estimated_cost_cny=cost,
            latency_ms=round(float(latency_ms), 2),
            prefix_hash=prefix_hash,
        )
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec.to_dict(), ensure_ascii=False) + "\n")
        except Exception:
            pass
        return rec

    def daily_summary(self, date_str: str | None = None) -> dict[str, Any]:
        target = date_str or date.today().isoformat()
        calls = 0
        prompt_tok = 0
        comp_tok = 0
        cached_tok = 0
        total_cny = 0.0
        by_tier: dict[str, dict[str, Any]] = {}

        if self.path.is_file():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                if row.get("date_str") != target:
                    continue
                calls += 1
                p = int(row.get("prompt_tokens", 0))
                c = int(row.get("completion_tokens", 0))
                ca = int(row.get("cached_tokens", 0))
                cost = float(row.get("estimated_cost_cny", 0.0))
                prompt_tok += p
                comp_tok += c
                cached_tok += ca
                total_cny += cost
                t = str(row.get("tier", "chat"))
                bucket = by_tier.setdefault(t, {"calls": 0, "tokens": 0, "cost_cny": 0.0})
                bucket["calls"] += 1
                bucket["tokens"] += p + c
                bucket["cost_cny"] = round(bucket["cost_cny"] + cost, 5)

        cache_ratio = round(cached_tok / prompt_tok, 3) if prompt_tok > 0 else 0.0
        return {
            "date_str": target,
            "calls": calls,
            "prompt_tokens": prompt_tok,
            "completion_tokens": comp_tok,
            "cached_tokens": cached_tok,
            "cache_hit_ratio": cache_ratio,
            "estimated_cost_cny": round(total_cny, 5),
            "by_tier": by_tier,
        }
