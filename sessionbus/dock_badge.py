from __future__ import annotations

import json
import os
import platform
import threading
from urllib.error import URLError
from urllib.request import Request, urlopen

DEFAULT_POLL_INTERVAL_SECONDS = 2.0
_DISABLED_VALUES = {"0", "false", "no", "off"}


def _dock_badge_enabled() -> bool:
    value = os.getenv("AGENTFLOW_DOCK_BADGE", "1").strip().lower()
    return value not in _DISABLED_VALUES


class DockBadgeUpdater:
    def __init__(self, base_url: str, *, poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS) -> None:
        self._base_url = base_url.rstrip("/")
        self._poll_interval_seconds = max(0.5, poll_interval_seconds)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_badge_value: str | None = None
        self._available = self._is_available()
        self._cocoa_module = None

    def _is_available(self) -> bool:
        if not _dock_badge_enabled():
            return False
        return platform.system() == "Darwin"

    def start(self, webview_module=None) -> None:
        if not self._available or self._thread is not None:
            return

        cocoa_module = getattr(webview_module, "guilib", None)
        if cocoa_module is None:
            return
        if not hasattr(cocoa_module, "AppHelper") or not hasattr(cocoa_module, "AppKit"):
            return

        self._cocoa_module = cocoa_module
        self._thread = threading.Thread(target=self._run, name="agentflow-dock-badge", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if not self._available or self._cocoa_module is None:
            return

        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self._thread = None
        self._set_badge_label_main("")

    def _run(self) -> None:
        while not self._stop_event.is_set():
            pending_count = self._fetch_pending_count()
            badge_value = "" if pending_count <= 0 else str(pending_count)
            self._schedule_badge_update(badge_value)
            self._stop_event.wait(self._poll_interval_seconds)

    def _fetch_pending_count(self) -> int:
        request = Request(f"{self._base_url}/api/requests?status=PENDING", method="GET")
        try:
            with urlopen(request, timeout=2.0) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (URLError, TimeoutError, OSError, ValueError):
            return 0

        if isinstance(payload, list):
            return len(payload)
        return 0

    def _schedule_badge_update(self, label: str) -> None:
        if self._cocoa_module is None:
            return
        if label == self._last_badge_value:
            return

        try:
            self._last_badge_value = label
            self._cocoa_module.AppHelper.callAfter(self._set_badge_label_main, label)
        except Exception:
            return

    def _set_badge_label_main(self, label: str) -> None:
        if self._cocoa_module is None:
            return
        try:
            app = self._cocoa_module.AppKit.NSApplication.sharedApplication()
            dock_tile = app.dockTile()
            dock_tile.setBadgeLabel_(label)
            dock_tile.display()
        except Exception:
            return
