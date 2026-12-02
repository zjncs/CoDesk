"""Human-readable, auditable plain-Markdown memory vault for CoDesk."""

from __future__ import annotations

from datetime import date
from pathlib import Path
import re
from typing import Any

from codesk.core.daily_kb import DailyReport, PreferenceRule
from codesk.core.grounding import ThreeTierCapsule


def _safe_slug(name: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", (name or "general").strip())
    return cleaned.strip("_")[:48] or "general"


class MarkdownMemoryVault:
    """Stores verifiable, user-editable Markdown memory files under ``root_dir``.

    Directory layout:
    - ``daily/YYYY-MM-DD.md``: daily goals, confirmed learnings, unfinished stop-points.
    - ``topics/<topic>.md``: incremental topic/study notes with OBS/INF/CONF provenance.
    - ``rules.md``: user-confirmed cross-session preference rules.
    """

    def __init__(self, root_dir: str | Path) -> None:
        self.root = Path(root_dir)
        self.daily_dir = self.root / "daily"
        self.topics_dir = self.root / "topics"
        self.rules_path = self.root / "rules.md"
        self.daily_dir.mkdir(parents=True, exist_ok=True)
        self.topics_dir.mkdir(parents=True, exist_ok=True)

    def write_daily_report(self, report: DailyReport) -> Path:
        target = self.daily_dir / f"{report.date_str}.md"
        target.write_text(report.markdown.strip() + "\n", encoding="utf-8")
        return target

    def write_rules(self, rules: list[PreferenceRule]) -> Path:
        lines = ["# CoDesk 跨会话偏好规则（可随时手动编辑）", ""]
        if not rules:
            lines.append("- 暂无自定义规则。")
        else:
            for r in rules:
                lines.append(f"- **[{r.scope}]** {r.rule_text} *(来源: {r.source})*")
        self.rules_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return self.rules_path

    def append_capsule_to_topic(self, capsule: ThreeTierCapsule, *, topic_name: str | None = None) -> Path:
        slug = _safe_slug(topic_name or (capsule.concepts[0] if capsule.concepts else capsule.title))
        target = self.topics_dir / f"{slug}.md"
        header = f"# 主题笔记：{topic_name or capsule.title}\n\n"
        existing = target.read_text(encoding="utf-8") if target.is_file() else header
        marker = f"<!-- capsule:{capsule.capsule_id} -->"
        if marker in existing:
            return target

        obs_lines = [f"  - [OBS] {item.statement}" for item in capsule.observed_facts[:4]]
        block_lines = [
            f"## {capsule.title} ({date.today().isoformat()})",
            marker,
            f"- **状态**: `{capsule.status}` · 显著性 `{capsule.salience_score:.2f}`",
        ]
        if obs_lines:
            block_lines.append("- **屏幕可见依据**:")
            block_lines.extend(obs_lines)
        if capsule.inferred_draft:
            block_lines.append(f"- **模型草稿 [INF]**: {capsule.inferred_draft}")
        if capsule.confirmed_stop_point:
            block_lines.append(f"- **用户确认停点 [CONF]**: {capsule.confirmed_stop_point}")
        if capsule.next_step:
            block_lines.append(f"- **下一步**: {capsule.next_step}")
        block_lines.append("")

        target.write_text(existing.rstrip() + "\n\n" + "\n".join(block_lines) + "\n", encoding="utf-8")
        return target

    def remove_capsule_from_topics(self, capsule_id: str) -> int:
        """Remove any Markdown sections linked to ``capsule_id`` after privacy redaction or deletion."""
        marker = f"<!-- capsule:{capsule_id} -->"
        removed = 0
        for path in sorted(self.topics_dir.glob("*.md")):
            text = path.read_text(encoding="utf-8")
            if marker not in text:
                continue
            sections = re.split(r"(?=\n## )", text)
            kept = [sec for sec in sections if marker not in sec]
            if len(kept) < len(sections):
                removed += len(sections) - len(kept)
                remaining_text = "".join(kept).rstrip()
                if "\n## " not in remaining_text and not remaining_text.startswith("## "):
                    path.unlink(missing_ok=True)
                else:
                    path.write_text(remaining_text + "\n", encoding="utf-8")
        return removed

    def write_skill(self, capsule: ThreeTierCapsule, trajectory: dict) -> Path:
        folder = self.root / "skills" / capsule.capsule_id
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "SKILL.md"
        stages = {
            "error": "定位报错", "reference": "查找同一问题的参考资料",
            "edit": "回到编辑器修正", "success": "重新运行检查并核对结果",
        }
        steps = "\n".join(
            f"{i}. {stages[step['kind']]}（{step['app']}）"
            + (f"。当时的窗口：{step['title'][:120]}" if step["title"] else "")
            for i, step in enumerate(trajectory["steps"], 1)
        )
        body = capsule.confirmed_stop_point or capsule.title
        path.write_text(
            f"---\nname: {capsule.capsule_id.replace('_', '-')}\ndescription: Reuse a confirmed troubleshooting workflow when a similar issue recurs.\n---\n\n"
            f"# 已验证的排错流程\n\n{body}\n\n{steps}\n\n复用时先确认报错和项目一致，再执行目标项目的验证。\n",
            encoding="utf-8",
        )
        return path

    def remove_skill(self, capsule_id: str) -> None:
        folder = self.root / "skills" / capsule_id
        (folder / "SKILL.md").unlink(missing_ok=True)
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()

    def rebuild_reports(self, daily_kb) -> None:
        for path in self.daily_dir.glob("*.md"):
            self.write_daily_report(daily_kb.generate_daily_report(date_str=path.stem))

    def list_files(self) -> list[dict[str, Any]]:
        files: list[dict[str, Any]] = []
        for path in sorted(self.root.rglob("*.md")):
            rel = path.relative_to(self.root).as_posix()
            content = path.read_text(encoding="utf-8")
            files.append(
                {
                    "path": rel,
                    "abs_path": str(path),
                    "size_bytes": path.stat().st_size,
                    "preview": content[:500],
                    "content": content,
                }
            )
        return files
