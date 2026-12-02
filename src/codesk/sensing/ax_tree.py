"""Optional macOS Accessibility (AXUIElement) snapshot extractor with safe offline fallback."""

from __future__ import annotations

from dataclasses import dataclass
import platform
from typing import Any


@dataclass(slots=True)
class AXWindowSnapshot:
    """Compact accessibility snapshot of the frontmost desktop window."""

    app_name: str = ""
    window_title: str = ""
    focused_text: str = ""
    tree_summary: str = ""
    available: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize snapshot to a JSON-compatible dictionary."""
        return {
            "app_name": self.app_name,
            "window_title": self.window_title,
            "focused_text": self.focused_text,
            "tree_summary": self.tree_summary,
            "available": self.available,
        }


class MacAXExtractor:
    """Toggleable macOS AXUIElement extractor.

    Disabled by default in ``pixel_only`` mode so CoDesk honors strict screen-pixel-only
    operation unless the user explicitly enables ``pixel_plus_ax``. Gracefully returns
    ``AXWindowSnapshot(available=False)`` whenever disabled, non-macOS, or ``pyobjc``
    is absent.
    """

    def __init__(
        self,
        enabled: bool = False,
        max_depth: int = 3,
        max_nodes: int = 24,
    ) -> None:
        self.enabled = enabled
        self.max_depth = max_depth
        self.max_nodes = max_nodes
        self._pyobjc_available = self._probe_pyobjc()

    @property
    def is_supported(self) -> bool:
        """Return True if macOS ApplicationServices/AppKit bindings are available."""
        return self._pyobjc_available

    def _probe_pyobjc(self) -> bool:
        if platform.system() != "Darwin":
            return False
        try:
            import ApplicationServices  # type: ignore[import-not-found]
            import AppKit  # type: ignore[import-not-found]

            return hasattr(
                ApplicationServices, "AXUIElementCreateApplication"
            ) and hasattr(AppKit, "NSWorkspace")
        except Exception:
            return False

    def capture_snapshot(
        self,
        *,
        injected: AXWindowSnapshot | None = None,
    ) -> AXWindowSnapshot:
        """Capture frontmost window accessibility tree if enabled and supported."""
        if not self.enabled:
            return AXWindowSnapshot(available=False)
        if injected is not None:
            return injected
        if not self._pyobjc_available:
            return AXWindowSnapshot(available=False)
        return self._capture_macos_ax()

    def _capture_macos_ax(self) -> AXWindowSnapshot:
        try:
            import AppKit  # type: ignore[import-not-found]
            import ApplicationServices as AS  # type: ignore[import-not-found]

            workspace = AppKit.NSWorkspace.sharedWorkspace()
            active_app = workspace.frontmostApplication()
            if active_app is None:
                return AXWindowSnapshot(available=False)

            app_name = str(active_app.localizedName() or "")
            pid = int(active_app.processIdentifier())
            app_ref = AS.AXUIElementCreateApplication(pid)

            err_win, focused_win = AS.AXUIElementCopyAttributeValue(
                app_ref, AS.kAXFocusedWindowAttribute, None
            )
            window_title = ""
            if err_win == 0 and focused_win is not None:
                err_t, title_val = AS.AXUIElementCopyAttributeValue(
                    focused_win, AS.kAXTitleAttribute, None
                )
                if err_t == 0 and title_val:
                    window_title = str(title_val)

            focused_text = ""
            err_foc, foc_elem = AS.AXUIElementCopyAttributeValue(
                app_ref, AS.kAXFocusedUIElementAttribute, None
            )
            if err_foc == 0 and foc_elem is not None:
                for attr in (AS.kAXValueAttribute, AS.kAXSelectedTextAttribute, AS.kAXTitleAttribute):
                    e, val = AS.AXUIElementCopyAttributeValue(foc_elem, attr, None)
                    if e == 0 and isinstance(val, str) and val.strip():
                        focused_text = val.strip()[:400]
                        break

            summary_parts: list[str] = []
            if focused_win is not None:
                self._walk_ax(AS, focused_win, 0, summary_parts)

            return AXWindowSnapshot(
                app_name=app_name,
                window_title=window_title,
                focused_text=focused_text,
                tree_summary=" | ".join(summary_parts[: self.max_nodes]),
                available=True,
            )
        except Exception:
            return AXWindowSnapshot(available=False)

    def _walk_ax(
        self, as_mod: Any, element: Any, depth: int, out: list[str]
    ) -> None:
        if depth > self.max_depth or len(out) >= self.max_nodes:
            return
        err_r, role = as_mod.AXUIElementCopyAttributeValue(
            element, as_mod.kAXRoleAttribute, None
        )
        err_t, title = as_mod.AXUIElementCopyAttributeValue(
            element, as_mod.kAXTitleAttribute, None
        )
        role_s = str(role) if err_r == 0 and role else ""
        title_s = str(title).strip() if err_t == 0 and title else ""
        if title_s:
            out.append(f"{role_s}:{title_s[:60]}")
        err_c, children = as_mod.AXUIElementCopyAttributeValue(
            element, as_mod.kAXChildrenAttribute, None
        )
        if err_c == 0 and children:
            for child in list(children)[:8]:
                if len(out) >= self.max_nodes:
                    break
                self._walk_ax(as_mod, child, depth + 1, out)
