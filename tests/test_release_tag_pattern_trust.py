"""release_tracking.tag_pattern の正規表現は、利用者自身の global config からだけ受ける。

project の .docsweep.yaml は clone した他人のものでありうる。そこからはプリセット名
（semver / semver_no_v / semver_optional_v）だけを受け、ほかの値は黙って semver へ落とさずに
設定の誤りとして止める。値はすべて合成。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from docsweep.cli import main
from docsweep.config import load_config, release_tracking_for_project

_CUSTOM = r"(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"


def _project(tmp_path: Path, tag_pattern: str) -> Path:
    project = tmp_path / "repo"
    (project / ".git").mkdir(parents=True)
    (project / ".docsweep.yaml").write_text(
        "archive_partition: release\n"
        "release_tracking:\n"
        "  mode: enabled\n"
        f"  tag_pattern: '{tag_pattern}'\n",
        encoding="utf-8",
    )
    return project


def _global(tmp_path: Path, text: str = "roots: []\n") -> Path:
    path = tmp_path / "global.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_project_custom_tag_pattern_is_refused_in_cross_project_lookup(tmp_path: Path) -> None:
    project = _project(tmp_path, _CUSTOM)
    cfg = load_config(explicit_roots=[str(tmp_path)], global_path=_global(tmp_path))

    with pytest.raises(ValueError):
        release_tracking_for_project(cfg, project)


def test_project_custom_tag_pattern_is_refused_when_loading_the_project(tmp_path: Path) -> None:
    project = _project(tmp_path, _CUSTOM)

    with pytest.raises(ValueError):
        load_config(project_dir=project, global_path=_global(tmp_path))


@pytest.mark.parametrize("preset", ["semver", "semver_no_v", "SemVer_Optional_V"])
def test_project_preset_tag_pattern_is_still_accepted(tmp_path: Path, preset: str) -> None:
    project = _project(tmp_path, preset)
    cfg = load_config(explicit_roots=[str(tmp_path)], global_path=_global(tmp_path))

    tracking = release_tracking_for_project(cfg, project)

    assert tracking.tag_pattern == preset


def test_global_custom_tag_pattern_is_still_accepted(tmp_path: Path) -> None:
    global_path = _global(
        tmp_path,
        "roots: []\nrelease_tracking:\n  mode: enabled\n" f"  tag_pattern: '{_CUSTOM}'\n",
    )
    project = tmp_path / "repo"
    (project / ".git").mkdir(parents=True)
    cfg = load_config(explicit_roots=[str(tmp_path)], global_path=global_path)

    assert release_tracking_for_project(cfg, project).tag_pattern == _CUSTOM


@pytest.mark.parametrize("command", [["sweep"], ["promote"], ["new", "plan", "next"]])
def test_refused_setting_is_reported_without_a_traceback(
    tmp_path: Path, capsys, monkeypatch, command: list[str]
) -> None:
    """0.9 まで通っていた設定なので、どのファイルの何を直すかを出し、何も移さず終了コード 2 で止める。"""
    project = _project(tmp_path, _CUSTOM)
    queue = project / "docs/local"
    queue.mkdir(parents=True)
    done = queue / "plan_done.md"
    done.write_text("# [完了] done\n", encoding="utf-8")
    monkeypatch.chdir(project)

    assert main([*command, "--config", str(_global(tmp_path, f"roots:\n  - {tmp_path.as_posix()}\n"))]) == 2

    err = capsys.readouterr().err
    assert ".docsweep.yaml" in err and "semver_no_v" in err
    assert [path.name for path in queue.iterdir()] == [done.name]
