"""notify の Windows 通知: 文書由来の文字列を PowerShell のスクリプトへ埋め込まない。"""

from __future__ import annotations

import subprocess

import pytest

from docsweep import notify


class _Proc:
    returncode = 0
    stderr = b""


def _capture_windows_call(monkeypatch: pytest.MonkeyPatch) -> dict:
    calls: dict = {}

    def fake_run(args, **kwargs):
        calls["args"] = args
        calls["kwargs"] = kwargs
        return _Proc()

    monkeypatch.setattr(notify.sys, "platform", "win32")
    monkeypatch.setattr(notify.subprocess, "run", fake_run)
    return calls


@pytest.mark.parametrize(
    "quote",
    ["'", "‘", "’", "‚", "‛"],
)
def test_windows_script_does_not_depend_on_document_text(
    monkeypatch: pytest.MonkeyPatch, quote: str
) -> None:
    calls = _capture_windows_call(monkeypatch)
    body = f"x{quote}) | Out-Null; marker-not-in-script; #"

    ok, backend, _ = notify.send_os_notification("docsweep", body)
    assert ok and backend == "windows-toast"
    script = calls["args"][-1]
    assert "marker-not-in-script" not in script

    calls_plain = _capture_windows_call(monkeypatch)
    notify.send_os_notification("other", "plain")
    assert calls_plain["args"][-1] == script


def test_windows_passes_text_through_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _capture_windows_call(monkeypatch)
    monkeypatch.setenv("DOCSWEEP_TEST_INHERITED", "1")
    notify.send_os_notification("docsweep", "a’b\x00c\x1bd")
    env = calls["kwargs"]["env"]
    assert env["DOCSWEEP_NOTIFY_TITLE"] == "docsweep"
    assert env["DOCSWEEP_NOTIFY_BODY"] == "a’bcd"
    # 起動に要る既存の環境は引き継ぐ。
    assert env.get("DOCSWEEP_TEST_INHERITED") == "1"


def test_windows_text_is_length_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _capture_windows_call(monkeypatch)
    notify.send_os_notification("docsweep", "y" * 5000)
    assert len(calls["kwargs"]["env"]["DOCSWEEP_NOTIFY_BODY"]) <= notify._NOTIFY_TEXT_MAX


def test_windows_subprocess_error_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notify.sys, "platform", "win32")

    def boom(*_a, **_k):
        raise subprocess.SubprocessError("nope")

    monkeypatch.setattr(notify.subprocess, "run", boom)
    ok, backend, detail = notify.send_os_notification("docsweep", "b")
    assert not ok and backend == "windows-toast" and "nope" in detail
