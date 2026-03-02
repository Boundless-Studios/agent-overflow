from __future__ import annotations

import os
import platform
import shutil
import subprocess
from uuid import uuid4

_DISABLED_VALUES = {"0", "false", "no", "off"}


def _notifications_enabled() -> bool:
    value = os.getenv("AGENTFLOW_DESKTOP_NOTIFICATIONS", "1").strip().lower()
    return value not in _DISABLED_VALUES


def _compact_text(value: str) -> str:
    return " ".join(value.strip().split())


def _truncate_text(value: str, max_length: int) -> str:
    if max_length <= 0:
        return ""
    if len(value) <= max_length:
        return value
    if max_length <= 3:
        return value[:max_length]
    return f"{value[: max_length - 3]}..."


def _apple_script_quote(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _notify_macos(*, title: str, subtitle: str, body: str) -> bool:
    if shutil.which("osascript") is None:
        return False
    script = (
        f'display notification "{_apple_script_quote(body)}" '
        f'with title "{_apple_script_quote(title)}" '
        f'subtitle "{_apple_script_quote(subtitle)}"'
    )
    result = subprocess.run(
        ["osascript", "-e", script],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return result.returncode == 0


def _notify_linux(*, title: str, body: str) -> bool:
    if shutil.which("notify-send") is None:
        return False
    result = subprocess.run(
        ["notify-send", title, body],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return result.returncode == 0


def notify_pending_input_request(
    *,
    request_id: str,
    session_id: str,
    title: str,
    question: str,
    priority: str,
) -> bool:
    if not _notifications_enabled():
        return False

    normalized_title = _truncate_text(_compact_text(title) or "Input Request", 80)
    normalized_question = _truncate_text(_compact_text(question), 220)
    subtitle = _truncate_text(f"{priority} | {session_id}", 120)
    short_request_id = _truncate_text(request_id, 40)
    body = normalized_question or "A request is waiting for your response."
    notification_body = f"{subtitle}\n{body}\nRequest: {short_request_id}"
    os_name = platform.system()

    try:
        if os_name == "Darwin":
            return _notify_macos(title="AgentFlow", subtitle=normalized_title, body=notification_body)
        elif os_name == "Linux":
            return _notify_linux(title=f"AgentFlow: {normalized_title}", body=notification_body)
    except Exception:
        # Notifications are best-effort and must never break request creation flow.
        return False

    return False


def send_test_notification() -> tuple[bool, str]:
    if not _notifications_enabled():
        return False, "disabled"

    sent = notify_pending_input_request(
        request_id=f"test-{uuid4()}",
        session_id="local-test",
        title="AgentFlow Notification Test",
        question="This is a test alert from AgentFlow.",
        priority="NORMAL",
    )
    return sent, "sent" if sent else "delivery_failed"
