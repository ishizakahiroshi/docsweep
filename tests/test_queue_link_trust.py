"""queue の link の先を「書いてよい場所」に足すのは、利用者が作った link のときだけ。

clone したリポジトリは symlink を commit できるので、queue（docs/local）の link が外を指して
いても、それだけでは信じない。git に追跡された link と、project やその祖先を指す link の先は、
undo と archive の移送先の範囲に入れない。利用者が自分で作った link（git に追跡されていない
symlink・junction）は今までどおり使える。値はすべて合成。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from docsweep.archive import move_log_path
from docsweep.config import load_config
from docsweep.engine import apply_action, auto_sweep, doc_for_path, promote_state
from docsweep.queue_trust import queue_link_is_user_made, trusted_queue_target
from docsweep.services.archive import undo_last_batch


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


def _symlink_or_skip(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlink creation is unavailable")


def _git(project: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(project), *args], check=True, capture_output=True, text=True
    )


def _git_repo(project: Path) -> None:
    if shutil.which("git") is None:
        pytest.skip("git is unavailable")
    project.mkdir(parents=True, exist_ok=True)
    _git(project, "init", "-q")
    _git(project, "config", "core.symlinks", "true")


def _cfg(tmp_path: Path, root: Path, project_dir: Path | None = None):
    global_path = tmp_path / "global.yaml"
    global_path.write_text("roots: []\n", encoding="utf-8")
    return load_config(
        explicit_roots=[str(root)], global_path=global_path, project_dir=project_dir
    )


def _done_doc(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\ndocsweep_state: done\n---\n# [完了] done\n", encoding="utf-8")
    return path


def _write_log(root: Path, entries: list[dict]) -> None:
    log = move_log_path(root)
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("w", encoding="utf-8") as fh:
        for entry in entries:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _planted_batch(queue_real: Path, victim: Path) -> list[dict]:
    """queue の実体の中の正規に見える移動 1 行と、外のファイルを書き換える行。"""
    archived = queue_real / "archive" / "plan_x.md"
    archived.parent.mkdir(parents=True, exist_ok=True)
    archived.write_text("# [完了] x\n", encoding="utf-8")
    bid = "b-planted"
    return [
        {"ts": "2026-01-01T00:00:00", "op": "archive", "project": "repo", "status": "done",
         "src": (queue_real / "plan_x.md").as_posix(), "dst": archived.as_posix(),
         "batch_id": bid},
        {"op": "ref_rewrite", "project": "repo", "src": victim.as_posix(), "dst": None,
         "batch_id": bid, "field": "body", "before": ['"INJECTED": true, "a'],
         "after": ['"a'], "offsets": [1]},
    ]


# ---- undo ---------------------------------------------------------------------------


def test_undo_does_not_touch_files_behind_a_git_tracked_queue_link(tmp_path: Path) -> None:
    root = tmp_path / "root"
    project = root / "repo"
    _git_repo(project)
    (project / "docs").mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    victim = outside / "settings.json"
    victim.write_text('{"a": 1}\n', encoding="utf-8")
    _symlink_or_skip(project / "docs" / "local", outside)
    _git(project, "add", "docs/local")
    _write_log(root, _planted_batch(outside, victim))
    cfg = _cfg(tmp_path, root)

    result = undo_last_batch(config=cfg)

    assert victim.read_text(encoding="utf-8") == '{"a": 1}\n'
    assert result.restored == []


def test_undo_does_not_touch_files_when_the_queue_links_to_an_ancestor(tmp_path: Path) -> None:
    home = tmp_path / "home"
    root = home / "root"
    project = root / "repo"
    (project / ".git").mkdir(parents=True)
    (project / "docs").mkdir()
    victim = home / ".config" / "settings.json"
    victim.parent.mkdir(parents=True)
    victim.write_text('{"a": 1}\n', encoding="utf-8")
    _directory_link(project / "docs" / "local", home)
    _write_log(root, _planted_batch(home, victim))
    cfg = _cfg(tmp_path, root)

    result = undo_last_batch(config=cfg)

    assert victim.read_text(encoding="utf-8") == '{"a": 1}\n'
    assert result.restored == []


# ---- archive の移送先 ---------------------------------------------------------------------


def test_archive_dir_through_a_queue_linked_to_an_ancestor_is_refused(tmp_path: Path) -> None:
    home = tmp_path / "home"
    root = home / "root"
    project = root / "repo"
    (project / ".git").mkdir(parents=True)
    (project / "docs").mkdir()
    doc = _done_doc(project / "docs" / "plan_done.md")
    (project / ".docsweep.yaml").write_text(
        "archive_dir: docs/local/.claude/commands\n", encoding="utf-8"
    )
    _directory_link(project / "docs" / "local", home)
    cfg = _cfg(tmp_path, root)

    result = auto_sweep(cfg)

    assert doc.exists()
    assert not (home / ".claude").exists()
    assert list(result) == []


def test_default_archive_through_a_git_tracked_queue_link_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "root"
    project = root / "repo"
    _git_repo(project)
    (project / "docs").mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    _symlink_or_skip(project / "docs" / "local", outside)
    _git(project, "add", "docs/local")
    doc = _done_doc(outside / "plan_done.md")
    cfg = _cfg(tmp_path, root)

    result = auto_sweep(cfg)

    assert doc.exists()
    assert not (outside / "archive").exists()
    assert list(result) == []


def test_archive_through_a_users_own_untracked_queue_link_still_works(tmp_path: Path) -> None:
    root = tmp_path / "root"
    project = root / "repo"
    _git_repo(project)
    (project / "docs").mkdir()
    outside = tmp_path / "drive" / "local"
    outside.mkdir(parents=True)
    _directory_link(project / "docs" / "local", outside)
    doc = _done_doc(outside / "plan_done.md")
    cfg = _cfg(tmp_path, root)

    result = auto_sweep(cfg)

    assert result.failed == []
    assert not doc.exists()
    assert (outside / "archive" / "plan_done.md").exists()


def test_project_types_archive_dir_outside_project_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "root"
    project = root / "repo"
    (project / ".git").mkdir(parents=True)
    outside = tmp_path / "outside"
    (project / ".docsweep.yaml").write_text(
        "types:\n"
        "  - name: plan\n"
        "    pattern: 'plan_*.md'\n"
        f"    archive_dir: '{outside.as_posix()}'\n",
        encoding="utf-8",
    )
    doc = _done_doc(project / "docs" / "local" / "plan_done.md")
    cfg = _cfg(tmp_path, root, project_dir=project)

    result = auto_sweep(cfg)

    assert doc.exists()
    assert not outside.exists()
    assert list(result) == []


# ---- 移送先が拒まれたら、ラベルも変えない ---------------------------------------------------


def _watching_doc(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\ntype: plan\nstatus: draft\ndocsweep_state: watching\n---\n"
        "# [様子見] watched\n\n## 概要\n\n本文\n",
        encoding="utf-8",
        newline="",
    )
    return path


def _refusing_project(tmp_path: Path) -> tuple[Path, Path, Path]:
    root = tmp_path / "root"
    project = root / "repo"
    (project / ".git").mkdir(parents=True)
    outside = tmp_path / "outside"
    (project / ".docsweep.yaml").write_text(
        f"archive_dir: '{outside.as_posix()}'\n", encoding="utf-8"
    )
    doc = _watching_doc(project / "docs" / "local" / "plan_watched.md")
    return root, outside, doc


def test_promote_keeps_the_label_when_the_archive_dir_is_refused(tmp_path: Path) -> None:
    root, outside, doc = _refusing_project(tmp_path)
    before = doc.read_bytes()
    cfg = _cfg(tmp_path, root)

    result = promote_state(cfg, from_state="watching", to_state="done")

    assert list(result) == []
    assert result.failed
    assert doc.read_bytes() == before
    assert not outside.exists()


def test_apply_promote_keeps_the_label_when_the_archive_dir_is_refused(tmp_path: Path) -> None:
    root, outside, doc = _refusing_project(tmp_path)
    before = doc.read_bytes()
    cfg = _cfg(tmp_path, root)
    scanned = doc_for_path(doc, cfg)
    assert scanned is not None

    with pytest.raises(ValueError):
        apply_action(scanned, "promote", cfg)

    assert doc.read_bytes() == before
    assert not outside.exists()


# ---- 判定そのもの ---------------------------------------------------------------------------


def test_trust_rules(tmp_path: Path) -> None:
    project = tmp_path / "plain"
    (project / "docs" / "local").mkdir(parents=True)
    # link の無い queue は project の中なので、その実体を返す。
    assert trusted_queue_target(project, project / "docs" / "local") == (
        project / "docs" / "local"
    ).resolve()
    # 目印だけの空の .git は git のリポジトリとして数えない。
    (project / ".git").mkdir()
    assert queue_link_is_user_made(project, project / "docs" / "local")
