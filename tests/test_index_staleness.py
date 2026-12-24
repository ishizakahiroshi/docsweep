"""索引（index-sync）を作ったあとに文書が動いても、一覧が古いままにならないことの固定。"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from docsweep.aggregate_index import write_index
from docsweep.cli import main
from docsweep.config import load_config
from docsweep.engine import scan_records
from docsweep.scan import sync_index


def _doc(root: Path, project: str, name: str, state: str = "planned", label: str = "計画") -> Path:
    (root / project / ".git").mkdir(parents=True, exist_ok=True)
    path = root / project / "docs/local" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntype: plan\nstatus: draft\ndocsweep_state: {state}\n---\n# [{label}] t\n",
        encoding="utf-8",
        newline="\n",
    )
    return path


def _names(config, **kwargs) -> list[str]:
    return sorted(Path(r.path).name for r in scan_records(config, **kwargs))


def test_sweep_writes_index_files_from_the_current_tree(tmp_path: Path) -> None:
    _doc(tmp_path, "a", "plan_done.md", "done", "完了")
    _doc(tmp_path, "a", "plan_open.md")
    config = load_config(explicit_roots=[str(tmp_path)])
    sync_index(config)
    assert main(["sweep", "--root", str(tmp_path)]) == 0
    data = json.loads((tmp_path / ".docsweep/INDEX.json").read_text(encoding="utf-8"))
    paths = [r["path"] for recs in data["by_state"].values() for r in recs]
    assert [Path(p).name for p in paths] == ["plan_open.md"]


def test_index_files_include_documents_added_after_the_sync(tmp_path: Path) -> None:
    _doc(tmp_path, "a", "plan_old.md")
    config = load_config(explicit_roots=[str(tmp_path)])
    sync_index(config)
    _doc(tmp_path, "a", "plan_new.md")
    json_path, _ = write_index(config)
    assert "plan_new.md" in json_path.read_text(encoding="utf-8")


def test_documents_that_are_gone_are_not_listed(tmp_path: Path) -> None:
    gone = _doc(tmp_path, "a", "plan_gone.md")
    _doc(tmp_path, "a", "plan_open.md")
    config = load_config(explicit_roots=[str(tmp_path)])
    sync_index(config)
    gone.unlink()
    assert _names(config) == ["plan_open.md"]


def test_project_missing_from_the_index_is_scanned(tmp_path: Path) -> None:
    _doc(tmp_path, "a", "plan_a.md")
    config = load_config(explicit_roots=[str(tmp_path)])
    sync_index(config)
    _doc(tmp_path, "b", "plan_b.md")
    assert _names(config, project="b") == ["plan_b.md"]
    assert _names(config, project="a") == ["plan_a.md"]


def test_root_missing_from_the_index_is_scanned(tmp_path: Path) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    _doc(first, "a", "plan_a.md")
    _doc(second, "c", "plan_c.md")
    sync_index(load_config(explicit_roots=[str(first)]))
    both = load_config(explicit_roots=[str(first), str(second)])
    assert _names(both) == ["plan_a.md", "plan_c.md"]


def test_moved_repository_gets_its_new_path_on_the_next_sync(tmp_path: Path) -> None:
    _doc(tmp_path, "b", "plan_b.md")
    config = load_config(explicit_roots=[str(tmp_path)])
    sync_index(config)
    (tmp_path / "grp").mkdir()
    shutil.move(str(tmp_path / "b"), str(tmp_path / "grp/b"))
    sync_index(config)
    records = scan_records(config)
    assert [r.path for r in records] == [
        (tmp_path / "grp/b/docs/local/plan_b.md").resolve().as_posix()
    ]


def test_queue_linked_outside_the_roots_stays_listed(tmp_path: Path) -> None:
    root, outside = tmp_path / "root", tmp_path / "outside"
    _doc(root, "a", "plan_a.md")
    (root / "b/.git").mkdir(parents=True)
    (root / "b/docs").mkdir()
    outside.mkdir()
    try:
        os.symlink(outside, root / "b/docs/local", target_is_directory=True)
    except OSError:
        pytest.skip("symlink を作れない環境")
    (outside / "plan_b.md").write_text("# [計画] b\n", encoding="utf-8")
    config = load_config(explicit_roots=[str(root)])
    sync_index(config)
    assert _names(config) == ["plan_a.md", "plan_b.md"]
