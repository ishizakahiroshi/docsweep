"""archive 済みの文書を、プロジェクトごとの archive 先の違いによらず走査に入れないことの固定。

起動時の設定 1 つの archive_dir だけを除くと、archive 先を自分の .docsweep.yaml で決めた
プロジェクトの完了文書が、横断の sweep のたびに plan_x_2.md・plan_x_2_2.md と動き続ける。
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from docsweep.archive import archive_file
from docsweep.cli import main
from docsweep.config import load_config
from docsweep.scan import scan


def _project(root: Path, name: str, config: str = "") -> Path:
    project = root / name
    (project / ".git").mkdir(parents=True)
    if config:
        (project / ".docsweep.yaml").write_text(config, encoding="utf-8")
    return project


def _doc(path: Path, state: str = "done", label: str = "完了") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntype: plan\nstatus: draft\ndocsweep_state: {state}\n---\n# [{label}] t\n",
        encoding="utf-8",
        newline="\n",
    )
    return path


def _plans(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("plan_*.md"))


def test_repeated_cross_project_sweep_leaves_project_archive_alone(tmp_path: Path) -> None:
    _project(tmp_path, "a")
    b = _project(tmp_path, "b", "archive_dir: docs/done\n")
    _doc(b / "docs/local/plan_x.md")
    for _ in range(3):
        assert main(["sweep", "--root", str(tmp_path)]) == 0
    assert _plans(tmp_path) == ["b/docs/done/plan_x.md"]


def test_same_folder_name_in_another_project_is_still_scanned(tmp_path: Path) -> None:
    """除くのは実パス。別のプロジェクトの同じ名前のフォルダは落とさない。"""
    a = _project(tmp_path, "a")
    b = _project(tmp_path, "b", "archive_dir: docs/done\n")
    _doc(a / "docs/done/plan_a.md", "planned", "計画")
    _doc(b / "docs/done/plan_b.md")
    config = load_config(explicit_roots=[str(tmp_path)])
    assert [d.record.path.rsplit("/", 1)[-1] for d in scan(config)] == ["plan_a.md"]


@pytest.mark.parametrize("archive_root", ["docs/local/archive", "docs/old"])
def test_older_version_boxes_are_not_moved_into_the_current_one(
    tmp_path: Path, archive_root: str
) -> None:
    a = _project(tmp_path, "a", f"archive_dir: {archive_root}/v0.2.x\n")
    _doc(a / archive_root / "v0.1.x/plan_old.md")
    _doc(a / archive_root / "v0.1.x/plan_watch.md", "watching", "様子見")
    _doc(a / "docs/local/plan_new.md")
    base = ["--project-dir", str(a), "--root", str(a)]
    assert main(["sweep", *base]) == 0
    assert main(["promote", *base]) == 0
    assert _plans(a) == [
        f"{archive_root}/v0.1.x/plan_old.md",
        f"{archive_root}/v0.1.x/plan_watch.md",
        f"{archive_root}/v0.2.x/plan_new.md",
    ]


def test_release_boxes_of_a_project_are_not_scanned(tmp_path: Path) -> None:
    a = _project(
        tmp_path,
        "a",
        "archive_dir: docs/old\narchive_partition: release\nrelease_tracking:\n  mode: enabled\n",
    )
    _doc(a / "docs/old/v0.1.x/plan_old.md")
    _doc(a / "docs/local/plan_new.md", "planned", "計画")
    config = load_config(explicit_roots=[str(tmp_path)])
    assert [d.record.path.rsplit("/", 1)[-1] for d in scan(config)] == ["plan_new.md"]


@pytest.mark.parametrize("archive_dir", ["docs", "docs/local", "."])
def test_archive_dir_that_contains_the_queue_does_not_hide_the_queue(
    tmp_path: Path, archive_dir: str
) -> None:
    a = _project(tmp_path, "a", f"archive_dir: {archive_dir}\n")
    _doc(a / "docs/local/plan_x.md", "planned", "計画")
    config = load_config(explicit_roots=[str(tmp_path)])
    assert len(scan(config)) == 1


@pytest.mark.parametrize("archive_dir", ["docs", "."])
def test_archive_dir_that_contains_a_linked_queue_does_not_hide_the_queue(
    tmp_path: Path, archive_dir: str
) -> None:
    """queue をプロジェクトの外へ link で出していても、link のある場所を含む設定で queue を隠さない。"""
    root, real = tmp_path / "work", tmp_path / "shared/a"
    a = _project(root, "a", f"archive_dir: {archive_dir}\n")
    _doc(real / "plan_x.md", "planned", "計画")
    (a / "docs").mkdir()
    link = a / "docs/local"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(real)], check=True, capture_output=True)
    else:
        link.symlink_to(real, target_is_directory=True)
    config = load_config(explicit_roots=[str(root)])
    assert len(scan(config)) == 1


@pytest.mark.parametrize("kind", ["parent", "through_own_folder", "absolute", "version_box"])
def test_archive_dir_outside_the_project_does_not_hide_another_project(
    tmp_path: Path, kind: str
) -> None:
    """移す段階で拒む設定（clone した他人の .docsweep.yaml など）で、別の文書を一覧から消さない。"""
    other = _project(tmp_path, "z-other")
    _doc(other / "docs/local/plan_z.md", "planned", "計画")
    _doc(other / "docs/v0.1.x/plan_box.md", "planned", "計画")
    value = {
        "parent": "../z-other/docs/local",
        "through_own_folder": "docs/../../z-other/docs/local",
        "absolute": (other / "docs/local").as_posix(),
        "version_box": "../z-other/docs/v0.2.x",
    }[kind]
    _project(tmp_path, "a", f"archive_dir: '{value}'\n")
    config = load_config(explicit_roots=[str(tmp_path)])
    names = {d.record.path.rsplit("/", 1)[-1] for d in scan(config)}
    assert names == {"plan_z.md", "plan_box.md"}


def test_document_already_in_the_destination_folder_is_not_renamed(tmp_path: Path) -> None:
    a = _project(tmp_path, "a")
    src = _doc(a / "docs/local/plan_x.md")
    for dry_run in (True, False):
        with pytest.raises(ValueError):
            archive_file(
                src=src, project_dir=a, archive_dir="docs/local", root=a,
                project="a", status="done", dry_run=dry_run,
            )
    assert _plans(a) == ["docs/local/plan_x.md"]
