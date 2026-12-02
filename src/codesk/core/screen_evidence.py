"""Readable screen evidence from OCR lines and optional visual observations."""

from __future__ import annotations

import re

_MENU_WORDS = frozenset({
    "file", "edit", "view", "window", "help", "history", "bookmarks", "profiles",
    "tab", "selection", "go", "run", "terminal", "shell", "format", "insert",
    "arrange", "tools", "debug", "navigate", "refactor", "build", "chrome",
    "safari", "finder", "code", "cursor", "antigravity", "apple",
})
_MENU = re.compile(
    r"\b(?:File|Shell)\s+Edit\s+View\b|Privacy Policy|Terms of Service"
    r"|^\s*(?:File|Edit|View|Window|Help|History|Bookmarks|Selection|Go|Run|Tools|Debug|Format)(?:\s+(?:File|Edit|View|Window|Help|History|Selection|Go|Run))*\s*$",
    re.I,
)
_APP_MENU_PAIR = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{1,24}\s+(?:File|Edit|View|Window|Help)$", re.I)
_TOOLBAR_NOISE = re.compile(r"(?:←→|→←|[≡×▪▫◆◇★☆]{2,}|^[0-9←→↑↓Q\s]{2,}\s*\S*\.{2,}$)")
_STRAY_KANA_NOISE = re.compile(r"[•·▪▫].*[\u30a0-\u30ff\u3040-\u309f]|[\u30a0-\u30ff\u3040-\u309f].*[\u4e00-\u9fff]")
_TRUNCATED_UI = re.compile(r"^[A-Za-z0-9←→↑↓\s•·]{1,18}\.{3,}$")
_ERROR = re.compile(r"\b(?:[A-Za-z]+Error|AssertionError|Error|Exception|fatal|HTTP\s*[45]\d\d)\b|报错|异常", re.I)
_RESULT = re.compile(r"\b\d+\s+(?:failed|passed)\b|\b(?:build succeeded|tests passed|exit code 0)\b|测试通过|构建成功", re.I)
_COMMAND = re.compile(r"^(?:\$\s*|❯\s*|>>>\s*)\S|^(?:pytest|npm test|cargo test|go test|python -m pytest|swift test)\b", re.I)
_NOISE = re.compile(r"^(?:\W+|[\d:]+|\d+%|\w{1,2})$")
_LABELS = {
    "terminal": ("terminal", "iterm", "wezterm", "warp", "console"),
    "editor": ("code", "cursor", "xcode", "pycharm", "zed"),
    "browser": ("chrome", "safari", "firefox", "browser", "edge"),
}


def _is_ocr_noise(line: str) -> bool:
    """Return True if ``line`` is OS menu chrome, toolbar icon gibberish, or truncated UI noise."""
    if not line or _NOISE.fullmatch(line):
        return True
    if _MENU.search(line) or _APP_MENU_PAIR.fullmatch(line):
        return True
    if _TRUNCATED_UI.fullmatch(line) or _STRAY_KANA_NOISE.search(line):
        return True
    # High-symbol icon gibberish (e.g. "1←→Q Retrievi....", "•J/パW以三")
    if _TOOLBAR_NOISE.search(line) and len(line) < 28:
        return True
    words = re.findall(r"[A-Za-z]+", line.lower())
    if words and all(w in _MENU_WORDS for w in words) and not re.search(r"[\u4e00-\u9fff]", line):
        return True
    # Purely weird symbol-heavy short fragments
    good_chars = len(re.findall(r"[A-Za-z0-9\u4e00-\u9fff]", line))
    if len(line) >= 3 and (good_chars / len(line)) < 0.45 and not _COMMAND.search(line):
        return True
    return False


def content_lines(text: str) -> list[str]:
    """Remove visible OS chrome and OCR icon gibberish while preserving meaningful body lines."""
    lines: dict[str, str] = {}
    for raw in text.splitlines():
        line = re.sub(r"\s+", " ", raw).strip(" \t")
        if line and not _is_ocr_noise(line):
            lines.setdefault(line.casefold(), line)
    return list(lines.values())


def merge_readable_lines(lines: list[str], *, max_items: int = 3) -> list[str]:
    """Merge wrapped OCR lines into coherent, readable sentences without losing key facts."""
    if not lines:
        return []
    merged: list[str] = []
    for line in lines:
        if not merged:
            merged.append(line)
            continue
        prev = merged[-1]
        starts_new_item = bool(
            re.match(r"^(?:\d+[.、)）]|[-*•]|\[|\$|❯|>>>|def |class |import |from )", line)
            or _ERROR.search(line)
            or _RESULT.search(line)
            or _COMMAND.search(line)
        )
        prev_ends_sentence = prev.endswith(("。", "！", "？", "；", ".", "!", "?", ";", ":", "："))
        if not starts_new_item and not prev_ends_sentence and len(prev) < 110:
            joiner = "" if re.search(r"[\u4e00-\u9fff]$", prev) and re.match(r"^[\u4e00-\u9fff（(]", line) else " "
            merged[-1] = f"{prev}{joiner}{line}"
        else:
            merged.append(line)
    # Prefer informative sentences over tiny isolated labels
    ranked = sorted(
        merged,
        key=lambda s: (
            1 if (_ERROR.search(s) or _RESULT.search(s) or _COMMAND.search(s)) else 0,
            1 if len(s) >= 12 else 0,
            min(len(s), 140),
        ),
        reverse=True,
    )
    # Preserve natural order among the top selected items
    top_set = set(ranked[:max_items])
    return [s for s in merged if s in top_set][:max_items]


def screen_regions(blocks: list[dict]) -> list[dict]:
    """Group positioned lines for side-by-side panes in normalized screen coordinates."""
    positioned = [block for block in blocks if len(block.get("bbox", ())) == 4]
    if len(positioned) < 4:
        return []
    unpositioned = [block for block in blocks if len(block.get("bbox", ())) != 4]
    candidates = []
    for split in (0.35, 0.4, 0.45, 0.5, 0.55, 0.6, 0.65):
        left = [b for b in positioned if b["bbox"][0] + b["bbox"][2] <= split]
        right = [b for b in positioned if b["bbox"][0] >= split]
        if min(len(left), len(right)) < 2 or len(left) + len(right) != len(positioned):
            continue
        gutter = min(b["bbox"][0] for b in right) - max(b["bbox"][0] + b["bbox"][2] for b in left)
        if gutter >= 0.035:
            candidates.append((gutter, left, right))
    if candidates:
        _, left, right = max(candidates, key=lambda candidate: candidate[0])
        groups = [("left", left), ("right", right)]
    else:
        groups = [("main", positioned)]
    regions = [
        {"position": label, "text": "\n".join(b["text"] for b in sorted(group, key=lambda b: (b["bbox"][1], b["bbox"][0])))}
        for label, group in groups
    ]
    if unpositioned:
        regions.append({"position": "unplaced", "text": "\n".join(b["text"] for b in unpositioned)})
    return regions


def foreground_text(raw: str, regions: list[dict], app_name: str) -> str:
    """Only isolate a pane when its visible contents identify it with usable confidence."""
    if len(regions) <= 1:
        return regions[0]["text"] if regions else raw
    app = app_name.casefold()
    aliases = next((group for group in _LABELS.values() if app.startswith(group)), ())
    if not aliases:
        return raw
    matches = []
    for region in regions:
        lines = region["text"].splitlines()
        header = lines[0].casefold() if lines else ""
        terminal_content = aliases == _LABELS["terminal"] and any(_COMMAND.search(line) for line in lines)
        if header.startswith(aliases) or terminal_content:
            matches.append(region["text"])
    return matches[0] if len(matches) == 1 else raw


def prioritized_lines(text: str) -> list[str]:
    lines = content_lines(text)
    key_lines = [line for line in lines if _ERROR.search(line) or _RESULT.search(line) or _COMMAND.search(line)]
    keys = set(key_lines)
    return [*key_lines, *(line for line in lines if line not in keys)]


def summarize_screen(app: str, title: str, text: str, visual_observation: str = "") -> dict[str, str]:
    """Describe an observed outcome or content without promoting screen text to completion."""
    lines = content_lines(text)
    terminal = app.casefold().startswith(_LABELS["terminal"])
    if terminal:
        command_index = next((i for i in range(len(lines) - 1, -1, -1) if _COMMAND.search(lines[i])), None)
        command = lines[command_index].lstrip("$❯> ").strip()[:150] if command_index is not None else ""
        output = lines[command_index + 1:] if command_index is not None else lines
        result = next((line for line in reversed(output) if _RESULT.search(line)), "")
        error = next((line for line in reversed(output) if _ERROR.search(line)), "")
        prefix = f"运行 {command}，" if command else "终端显示"
        title = title or app
        if result:
            failed = bool(re.search(r"\b[1-9]\d*\s+failed\b", result, re.I))
            passed = bool(re.search(r"\b(?:[1-9]\d*\s+passed|build succeeded|tests passed|exit code 0)\b|测试通过|构建成功", result, re.I))
            if failed or (not passed and error):
                action = f"检查这条报错，修改后重跑 {command}。" if command else "回到终端检查具体报错。"
                detail = f"。报错：{error[:200]}" if error else ""
                return {"title": title, "inferred_draft": f"{prefix}{result[:130]}{detail}。", "next_step": action}
            if passed:
                return {"title": title, "inferred_draft": f"{prefix}{result[:130]}。", "next_step": ""}
        if error:
            return {"title": title, "inferred_draft": f"终端报错：{error[:200]}。", "next_step": "回到终端检查这条报错。"}
        if command:
            return {"title": title, "inferred_draft": f"终端显示命令 {command}，画面上还没有可确认的结果。", "next_step": ""}
    if visual_observation:
        return {"title": title or app, "inferred_draft": f"画面识别：{visual_observation.strip()[:220]}", "next_step": ""}
    meaningful = [line for line in lines if line.casefold() != title.strip().casefold()]
    if meaningful:
        readable = merge_readable_lines(meaningful, max_items=2)
        label = "页面上可见" if app.casefold().startswith(_LABELS["browser"]) else "窗口中可见"
        excerpt = " ".join(line.rstrip("。")[:180] for line in readable).strip()
        if not excerpt.endswith(("。", "！", "？", ".", "!", "?")):
            excerpt += "。"
        return {"title": title or app, "inferred_draft": f"{label}：{excerpt}", "next_step": ""}
    return {"title": title or app, "inferred_draft": f"打开了「{title or app}」，画面未提取到足够文字来判断进展。", "next_step": ""}
