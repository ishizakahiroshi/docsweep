"""project の .docsweep.yaml の archive_dir は、その project の中だけを指せる。

clone した他人のリポジトリの .docsweep.yaml が、横断 sweep で移送先を project の外へ
向けられないこと。利用者自身の global config に書いた絶対パスの archive_dir は今までどおり
使えること。値はすべて合成。
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from docsweep.config import load_config
from docsweep.engine import auto_sweep


def _project(root: Path, yaml_text: str | None = None) -> tuple[Path, Path]:
    project = root / "repo"
    (project / ".git").mkdir(parents=True)
    queue = project / "docs" / "local"
    queue.mkdir(parents=True)
    if yaml_text is not None:
        (project / ".docsweep.yaml").write_text(yaml_text, encoding="utf-8")
    doc = queue / "plan_done.md"
    doc.write_text("---\ndocsweep_state: done\n---\n# [完了] done\n", encoding="utf-8")
    return project, doc


def _cfg(tmp_path: Path, root: Path, global_text: str = "roots: []\n"):
    global_path = tmp_path / "global.yaml"
    global_path.write_text(global_text, encoding="utf-8")
    return load_config(explicit_roots=[str(root)], global_path=global_path)


@pytest.mark.parametrize("kind", ["absolute", "parent"])
def test_project_archive_dir_outside_project_is_refused(tmp_path: Path, kind: str) -> None:
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    value = outside.as_posix() if kind == "absolute" else "../../outside"
    _project_dir, doc = _project(root, f"archive_dir: '{value}'\n")
    cfg = _cfg(tmp_path, root)

    result = auto_sweep(cfg)

    assert doc.exists()
    assert not outside.exists()
    assert list(result) == []
    assert any(f["path"].endswith("plan_done.md") for f in result.failed)


def test_project_archive_dir_inside_project_still_works(tmp_path: Path) -> None:
    root = tmp_path / "root"
    project, doc = _project(root, "archive_dir: attic\n")
    cfg = _cfg(tmp_path, root)

    result = auto_sweep(cfg)

    assert not doc.exists()
    assert (project / "attic" / "plan_done.md").exists()
    assert result.failed == []


def test_global_absolute_archive_dir_is_still_allowed(tmp_path: Path) -> None:
    root = tmp_path / "root"
    shelf = tmp_path / "shelf"
    _project_dir, doc = _project(root)
    cfg = _cfg(tmp_path, root, f"roots: []\narchive_dir: '{shelf.as_posix()}'\n")

    result = auto_sweep(cfg)

    assert result.failed == []
    assert not doc.exists()
    assert (shelf / "plan_done.md").exists()


def _directory_link(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=True)
        return
    except OSError:
        if os.name != "nt":
            pytest.skip("directory symlink creation is unavailable")
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True
    )
    if result.returncode != 0:
        pytest.skip("directory junction creation is unavailable")


def test_archive_dir_linked_outside_project_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "root"
    project, doc = _project(root)
    outside = tmp_path / "outside"
    outside.mkdir()
    _directory_link(project / "docs" / "local" / "archive", outside)
    cfg = _cfg(tmp_path, root)

    result = auto_sweep(cfg)

    assert doc.exists()
    assert list(outside.iterdir()) == []
    assert list(result) == []
