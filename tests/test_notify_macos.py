"""notify の macOS 通知: 文書由来の文字列が AppleScript の文字列の外へ出ない。"""

from __future__ import annotations

import pytest

from docsweep import notify


class _Proc:
    returncode = 0
    stderr = b""


def _capture_darwin_call(monkeypatch: pytest.MonkeyPatch) -> dict:
    calls: dict = {}

    def fake_run(args, **kwargs):
        calls["args"] = args
        calls["kwargs"] = kwargs
        return _Proc()

    monkeypatch.setattr(notify.sys, "platform", "darwin")
    monkeypatch.setattr(notify.subprocess, "run", fake_run)
    return calls


def _read_as_string(script: str, pos: int) -> tuple[str, int]:
    """script[pos] の `"` から始まる AppleScript の文字列を読み、(中身, 閉じた `"` の次の位置) を返す。"""
    assert script[pos] == '"'
    out: list[str] = []
    i = pos + 1
    escapes = {'"': '"', "\\": "\\", "n": "\n", "r": "\r", "t": "\t"}
    while i < len(script):
        ch = script[i]
        if ch == "\\":
            nxt = script[i + 1]
            assert nxt in escapes, f"AppleScript が読めない \\{nxt}"
            out.append(escapes[nxt])
            i += 2
            continue
        if ch == '"':
            return "".join(out), i + 1
        out.append(ch)
        i += 1
    raise AssertionError("文字列が閉じていない")


def _parse_script(script: str) -> tuple[str, str]:
    """`display notification "<body>" with title "<title>"` の形だけを受け、(body, title) を返す。"""
    head = "display notification "
    assert script.startswith(head)
    body, i = _read_as_string(script, len(head))
    mid = " with title "
    assert script[i : i + len(mid)] == mid
    title, j = _read_as_string(script, i + len(mid))
    # 文字列の外に、命令として読まれる残りが無い。
    assert j == len(script)
    return body, title


@pytest.mark.parametrize(
    "quote",
    ['"', "\\", "'", "‘", "’", "‚", "‛", "“", "”"],
)
def test_macos_text_stays_inside_applescript_string(
    monkeypatch: pytest.MonkeyPatch, quote: str
) -> None:
    calls = _capture_darwin_call(monkeypatch)
    body = f'x{quote}" & (do shell script "marker-not-a-command") & "{quote}; #'
    title = f"t{quote}\\\" with title \"x"

    ok, backend, _ = notify.send_os_notification(title, body)
    assert ok and backend == "osascript"
    args = calls["args"]
    assert args[:2] == ["osascript", "-e"] and len(args) == 3
    got_body, got_title = _parse_script(args[2])
    assert got_body == body
    assert got_title == title


def test_macos_newline_stays_inside_string(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _capture_darwin_call(monkeypatch)
    body = 'a\n" & (do shell script "marker") & "\nb'
    notify.send_os_notification("docsweep", body)
    got_body, got_title = _parse_script(calls["args"][2])
    assert got_body == body and got_title == "docsweep"
