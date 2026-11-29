"""undo が戻すバッチの選び方と、release close の released_in の書き戻し。

- 同じ文書を archive → undo → もう一度 archive したあとの undo は、いま移したバッチを戻す
  （前の undo の restore の記録を、別のバッチの項目と取り違えない）。
- roots が複数のときは、root の並び順ではなく、いちばん新しく移したバッチを戻す。
  1 回の操作で複数の root をまたいで移したバッチは、全部の root でまとめて戻す。
- release close が書いた released_in は、undo で移動と一緒に元へ戻す。

値はすべて合成。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from docsweep.archive import move_log_path
from docsweep.config import load_config
from docsweep.engine import auto_sweep
from docsweep.release import close_release
from docsweep.services.archive import archive_done, undo_last_batch


def _project(root: Path, name: str = "repo") -> Path:
    project = root / name
    (project / ".git").mkdir(parents=True)
    queue = project / "docs" / "local"
    queue.mkdir(parents=True)
    return queue


def _done(path: Path) -> Path:
    path.write_text(
        f"---\ntype: plan\ndocsweep_state: done\n---\n# [完了] {path.stem}\n\n## 概要\n\nx\n",
        encoding="utf-8",
        newline="",
    )
    return path


def _cfg(tmp_path: Path, *roots: Path):
    global_path = tmp_path / "global.yaml"
    if not global_path.exists():
        global_path.write_text("roots: []\n", encoding="utf-8")
    return load_config(explicit_roots=[str(r) for r in roots], global_path=global_path)


def _shift_log_ts(root: Path, ts: str) -> None:
    """その root の移動ログの時刻を全部 ``ts`` に書き換える（古い操作に見せる）。"""
    log = move_log_path(root)
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
    for row in rows:
        row["ts"] = ts
    log.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8"
    )


def test_undo_after_re_archiving_the_same_doc_undoes_the_new_batch(tmp_path: Path) -> None:
    root = tmp_path / "root"
    queue = _project(root)
    older = _done(queue / "plan_older.md")
    cfg = _cfg(tmp_path, root)
    auto_sweep(cfg)  # バッチ C（まだ戻していない）
    assert not older.exists()

    target = _done(queue / "plan_target.md")
    first = auto_sweep(cfg)  # バッチ A
    assert not target.exists()
    undo_a = undo_last_batch(config=cfg)
    assert undo_a.batch_id == first[0].batch_id
    assert target.exists()

    second = auto_sweep(cfg)  # バッチ B（archive 側の名前は A と同じ）
    assert not target.exists()
    undo_b = undo_last_batch(config=cfg)

    assert undo_b.batch_id == second[0].batch_id
    assert target.exists()
    assert not older.exists()  # バッチ C は戻さない


def test_undo_picks_the_newest_batch_across_roots(tmp_path: Path) -> None:
    first_root = tmp_path / "first"
    second_root = tmp_path / "second"
    first_doc = _done(_project(first_root) / "plan_first.md")
    cfg = _cfg(tmp_path, first_root, second_root)
    auto_sweep(cfg)
    assert not first_doc.exists()
    _shift_log_ts(first_root, "2026-01-01T09:00:00+09:00")

    second_doc = _done(_project(second_root) / "plan_second.md")
    latest = auto_sweep(cfg)
    assert not second_doc.exists()

    undone = undo_last_batch(config=cfg)

    assert undone.batch_id == latest[0].batch_id
    assert second_doc.exists()
    assert not first_doc.exists()


def test_one_batch_across_roots_is_undone_in_every_root(tmp_path: Path) -> None:
    first_root = tmp_path / "first"
    second_root = tmp_path / "second"
    first_doc = _done(_project(first_root) / "plan_first.md")
    second_doc = _done(_project(second_root) / "plan_second.md")
    cfg = _cfg(tmp_path, first_root, second_root)

    moved = archive_done(config=cfg, auto=True)
    assert len(moved.moved) == 2
    assert not first_doc.exists() and not second_doc.exists()

    undone = undo_last_batch(config=cfg)

    assert undone.failed == []
    assert first_doc.exists() and second_doc.exists()
    assert len(undone.restored) == 2


def _git_repo(path: Path, *, tag: str) -> None:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "test@example.invalid"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "docsweep-test"], check=True)
    (path / "README.md").write_text("test\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "init"], check=True)
    subprocess.run(["git", "-C", str(path), "tag", tag], check=True)


def test_release_close_released_in_is_restored_by_undo(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _git_repo(project, tag="v2.3.4")
    (project / ".docsweep.yaml").write_text(
        "archive_dir: docs/local/archive\n"
        "archive_partition: release\n"
        "release_tracking:\n  mode: enabled\n  archive_group_by: minor\n",
        encoding="utf-8",
    )
    path = project / "docs" / "local" / "plan_shipped.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        "---\ntype: plan\nstatus: done\ntarget_release: v2.3.x\n---\n# [完了] shipped\n\n## 概要\n\nbody\n",
        encoding="utf-8",
        newline="",
    )
    before = path.read_bytes()
    global_path = project / "global.yaml"
    global_path.write_text("", encoding="utf-8")
    cfg = load_config(project_dir=project, explicit_roots=[str(project)], global_path=global_path)

    applied = close_release(cfg, "v2.3.4")
    assert len(applied.moved) == 1
    assert applied.failed == []

    undone = undo_last_batch(config=cfg)

    assert undone.failed == []
    assert path.read_bytes() == before
    assert any(change["field"] == "released_in" for change in undone.states_restored)
