"""plan の「変更予定ファイル」に書かれた UNC・デバイスパスへ繋がないことのテスト。

closeout-check と linkcheck は、文書に書かれたパスの存在を確かめる。UNC
（``\\\\host\\share``）を stat すると Windows は相手のホストへ SMB で繋ぐので、
文書由来のその形は解決しない。値は合成値（``host.invalid``）だけを使う。
"""

from __future__ import annotations

import pathlib
from pathlib import Path

import pytest

from docsweep.closeout import check_closeout
from docsweep.config import load_config
from docsweep.linkcheck import linkcheck

_REMOTE_MARK = "host.invalid"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    return path


@pytest.fixture
def stat_calls(monkeypatch):
    """Path.exists の呼び出しを記録する。合成の遠隔パスは実際には触らない。"""
    calls: list[str] = []
    original = pathlib.Path.exists

    def recording_exists(self, *args, **kwargs):
        text = str(self)
        calls.append(text)
        if _REMOTE_MARK in text:
            return False
        return original(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "exists", recording_exists)
    return calls


def _plan_with_remote_files(outside: Path) -> str:
    return (
        "---\n"
        "type: plan\n"
        "status: draft\n"
        "docsweep_state: planned\n"
        "related: []\n"
        "---\n"
        "# [計画] remote\n\n"
        "## 概要\n\n概要。\n\n"
        "## 変更予定ファイル\n\n"
        "- `src/inside.py`\n"
        f"- `\\\\{_REMOTE_MARK}\\share\\a.py`\n"
        f"- `//{_REMOTE_MARK}/share/b.py`\n"
        f"- `\\\\?\\UNC\\{_REMOTE_MARK}\\share\\c.py`\n"
        f"- `{outside.as_posix()}`\n"
    )


@pytest.mark.parametrize(
    "value",
    [
        "\\\\host.invalid\\share\\x.py",
        "//host.invalid/share/x.py",
        "\\\\?\\C:\\x.py",
        "\\\\.\\pipe\\x.py",
        "\\\\?\\UNC\\host.invalid\\share\\x.py",
    ],
)
def test_unc_and_device_paths_are_detected(value):
    from docsweep.linkcheck import is_unc_or_device_path

    assert is_unc_or_device_path(value) is True


@pytest.mark.parametrize("value", ["src/a.py", "C:/proj/a.py", "/opt/proj/a.py", "..\\a.py"])
def test_ordinary_paths_are_not_flagged(value):
    from docsweep.linkcheck import is_unc_or_device_path

    assert is_unc_or_device_path(value) is False


def test_closeout_does_not_stat_unc_or_outside_paths(tmp_path: Path, stat_calls):
    project = tmp_path / "repo"
    _write(project / "src" / "inside.py", "# fixture\n")
    outside = _write(tmp_path / "elsewhere" / "z.py", "# fixture\n")
    parent = _write(project / "docs" / "local" / "plan_remote.md", _plan_with_remote_files(outside))

    cfg = load_config(explicit_roots=[project.as_posix()], global_path=project / "missing.yaml")
    result = check_closeout(parent, project_dir=project, config=cfg)

    assert not [call for call in stat_calls if _REMOTE_MARK in call]
    assert not [call for call in stat_calls if Path(call) == outside]
    details = result.parent["details"]["linkcheck"]
    by_path = {item["path"]: item for item in details["declared_files"]}
    assert by_path["src/inside.py"]["exists"] is True
    assert by_path["src/inside.py"]["inside_project"] is True
    remote = [item for path, item in by_path.items() if _REMOTE_MARK in path]
    assert len(remote) == 3
    assert all(item["exists"] is None and item["inside_project"] is False for item in remote)
    assert by_path[outside.as_posix()]["exists"] is None
    assert by_path[outside.as_posix()]["inside_project"] is False
    assert details["progress_hint"] == "declared_files_missing_or_outside"


def test_linkcheck_does_not_stat_or_git_log_unc_paths(tmp_path: Path, stat_calls, monkeypatch):
    import docsweep.linkcheck as linkcheck_mod

    git_args: list[str] = []
    original_run = linkcheck_mod.subprocess.run

    def recording_run(args, *a, **kw):
        git_args.extend(str(arg) for arg in args)
        return original_run(args, *a, **kw)

    monkeypatch.setattr(linkcheck_mod.subprocess, "run", recording_run)

    project = tmp_path / "proj"
    (project / "pyproject.toml").parent.mkdir(parents=True, exist_ok=True)
    (project / "pyproject.toml").write_text("[project]\nname='proj'\n", encoding="utf-8")
    _write(project / "src" / "inside.py", "# fixture\n")
    outside = _write(tmp_path / "elsewhere" / "z.py", "# fixture\n")
    _write(project / "docs" / "local" / "plan_remote_2026-06-29.md", _plan_with_remote_files(outside))

    cfg = load_config(explicit_roots=[str(project)], global_path=tmp_path / "no.yaml")
    results = linkcheck(cfg)

    assert len(results) == 1
    assert not [call for call in stat_calls if _REMOTE_MARK in call]
    assert not [arg for arg in git_args if _REMOTE_MARK in arg]
    statuses = {f.path: f for f in results[0].declared_files}
    remote = [s for path, s in statuses.items() if _REMOTE_MARK in path]
    assert len(remote) == 3
    assert all(s.exists is False and s.touches_since_plan == 0 for s in remote)
    inside = [s for path, s in statuses.items() if path.replace("\\", "/").endswith("src/inside.py")]
    assert inside and inside[0].exists is True
