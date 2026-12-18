"""``docsweep notify`` — ローカル OS 通知（UX W4 / P53）。クラウド push なし。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from typing import Any

from .config import Config
from .engine import scan_records
from .i18n import t
from .models import Flag


@dataclass
class NotifyResult:
    sent: bool
    title: str
    body: str
    backend: str
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_overdue_message(config: Config) -> tuple[str, str]:
    records = scan_records(config)
    overdue = [r for r in records if Flag.OVERDUE_TODO.value in (r.flags or [])]
    n = len(overdue)
    title = "docsweep"
    if n == 0:
        body = t("notify.no_overdue")
    else:
        sample = "[sensitive]" if overdue[0].sensitive else (overdue[0].title or Path_name(overdue[0].path))
        body = t("notify.overdue", count=n, sample=sample)
    return title, body


def Path_name(path: str) -> str:
    return path.replace("\\", "/").rsplit("/", 1)[-1]


# 通知に出す文字列は文書由来（H1 など）なので、PowerShell のスクリプトへ埋め込まない。
# スクリプトは固定の文字列にし、title / body は環境変数で渡す。
_WINDOWS_TOAST_SCRIPT = (
    "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
    "ContentType = WindowsRuntime] > $null; "
    "$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
    "[Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
    "$text = $template.GetElementsByTagName('text'); "
    "$text.Item(0).AppendChild($template.CreateTextNode($env:DOCSWEEP_NOTIFY_TITLE)) | Out-Null; "
    "$text.Item(1).AppendChild($template.CreateTextNode($env:DOCSWEEP_NOTIFY_BODY)) | Out-Null; "
    "$toast = [Windows.UI.Notifications.ToastNotification]::new($template); "
    "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('docsweep')"
    ".Show($toast)"
)

_NOTIFY_TEXT_MAX = 300


def _notify_text(s: str) -> str:
    """制御文字（NUL を含む）を除き、長さを切る。環境変数に入れられる形にする。"""
    cleaned = "".join(ch for ch in s if ch.isprintable() or ch == " ")
    return cleaned[:_NOTIFY_TEXT_MAX]


def send_os_notification(title: str, body: str) -> tuple[bool, str, str]:
    """(ok, backend, detail)."""
    if sys.platform == "win32":
        # PowerShell トースト（依存ゼロ）
        env = {
            **os.environ,
            "DOCSWEEP_NOTIFY_TITLE": _notify_text(title),
            "DOCSWEEP_NOTIFY_BODY": _notify_text(body),
        }
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", _WINDOWS_TOAST_SCRIPT],
                capture_output=True, timeout=15, check=False, env=env,
            )
            if proc.returncode == 0:
                return True, "windows-toast", ""
            return False, "windows-toast", (proc.stderr or b"").decode("utf-8", errors="ignore")[:200]
        except (OSError, subprocess.SubprocessError) as e:
            return False, "windows-toast", str(e)

    if sys.platform == "darwin":
        # osascript uses AppleScript quotes differently
        script = f'display notification "{_escape_as(body)}" with title "{_escape_as(title)}"'
        try:
            proc = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True, timeout=10, check=False,
            )
            return proc.returncode == 0, "osascript", ""
        except (OSError, subprocess.SubprocessError) as e:
            return False, "osascript", str(e)

    # Linux
    if shutil.which("notify-send"):
        try:
            proc = subprocess.run(
                ["notify-send", title, body],
                capture_output=True, timeout=10, check=False,
            )
            return proc.returncode == 0, "notify-send", ""
        except (OSError, subprocess.SubprocessError) as e:
            return False, "notify-send", str(e)
    return False, "none", t("notify.no_backend")


def _escape_as(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def notify_overdue(config: Config, *, dry_run: bool = False) -> NotifyResult:
    title, body = build_overdue_message(config)
    if dry_run:
        return NotifyResult(
            sent=False, title=title, body=body, backend="dry-run", detail=t("notify.not_sent")
        )
    ok, backend, detail = send_os_notification(title, body)
    return NotifyResult(sent=ok, title=title, body=body, backend=backend, detail=detail)
