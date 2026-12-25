"""索引を使っているとき、new と sweep のあとに、そのプロジェクトの分だけ索引が追い付くこと。"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

from docsweep import scan as scan_module
from docsweep.cli import main


def _doc(path: Path, state: str = "planned", label: str = "計画") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntype: plan\ndocsweep_state: {state}\n---\n# [{label}] {path.stem}\n",
        encoding="utf-8", newline="\n",
    )
    return path


@pytest.fixture
def work(tmp_path: Path) -> tuple[Path, list[str]]:
    root = tmp_path / "work"
    for name in ("a", "b"):
        (root / name / ".git").mkdir(parents=True)
        _doc(root / name / f"docs/local/plan_{name}.md")
    config = tmp_path / "global.yaml"
    config.write_text(
        f"roots:\n  - {root.as_posix()}\nrelease_tracking:\n  mode: disabled\n", encoding="utf-8"
    )
    return root, ["--config", str(config)]


def _listed(capsys: pytest.CaptureFixture[str], argv: list[str]) -> set[str]:
    capsys.readouterr()
    assert main(["scan", *argv, "--all", "--json"]) == 0
    return {Path(r["path"]).name for r in json.loads(capsys.readouterr().out)}


def _rows(db: Path) -> dict[str, str]:
    with sqlite3.connect(db) as conn:
        return {Path(p).name: pid for p, pid in conn.execute("SELECT abs_path, project_id FROM files")}


def _new(root: Path, name: str, topic: str, argv: list[str], *extra: str) -> None:
    assert main(["new", "plan", topic, "--no-due", "--project-dir", str(root / name), *argv, *extra]) == 0


def test_new_document_is_listed_without_index_sync(work, capsys) -> None:
    root, argv = work
    assert main(["index-sync", *argv]) == 0
    _doc(root / "b/docs/local/plan_b-later.md")
    _new(root, "a", "fresh", argv)
    listed = _listed(capsys, argv)
    assert any(name.startswith("plan_fresh") for name in listed)
    # 更新するのは、書いたプロジェクトの分だけ。
    assert "plan_b-later.md" not in listed and {"plan_a.md", "plan_b.md"} <= listed


def test_split_plans_are_listed(work, capsys) -> None:
    root, argv = work
    assert main(["index-sync", *argv]) == 0
    _new(root, "a", "big", argv, "--split", "2")
    assert len([n for n in _listed(capsys, argv) if n.startswith("plan_big")]) == 3


def test_first_document_of_a_project_missing_from_the_index(work, capsys) -> None:
    """索引を作ったあとにできたプロジェクトは、新しい 1 件だけでなく全部の文書が一覧に出る。"""
    root, argv = work
    assert main(["index-sync", *argv]) == 0
    (root / "c/.git").mkdir(parents=True)
    _doc(root / "c/docs/local/plan_c.md")
    _new(root, "c", "fresh", argv)
    listed = _listed(capsys, [*argv, "--project", "c"])
    assert "plan_c.md" in listed and len(listed) == 2


def test_sweep_updates_the_swept_project(work, capsys, isolate_index_db: Path) -> None:
    root, argv = work
    done = _doc(root / "a/docs/local/plan_a-done.md", "done", "完了")
    assert main(["index-sync", *argv]) == 0
    _doc(root / "a/docs/local/plan_a-later.md")
    assert main(["sweep", *argv, "--dry-run"]) == 0
    assert set(_rows(isolate_index_db)) == {"plan_a.md", "plan_b.md", "plan_a-done.md"}
    assert main(["sweep", *argv]) == 0
    assert not done.exists()
    assert set(_rows(isolate_index_db)) == {"plan_a.md", "plan_b.md", "plan_a-later.md"}


def test_index_is_not_created_for_people_who_do_not_use_it(work, isolate_index_db: Path) -> None:
    root, argv = work
    _doc(root / "a/docs/local/plan_a-done.md", "done", "完了")
    _new(root, "a", "fresh", argv)
    assert main(["sweep", *argv]) == 0
    assert not isolate_index_db.exists()


def test_index_made_for_another_root_does_not_hide_the_neighbours(work, tmp_path: Path, capsys) -> None:
    """別のルートで作った索引に 1 件だけ足すと、同じルートのほかのプロジェクトが一覧から消える。"""
    root, argv = work
    other = tmp_path / "other/x"
    (other / ".git").mkdir(parents=True)
    _doc(other / "docs/local/plan_x.md")
    assert main(["index-sync", "--root", str(other.parent)]) == 0
    _new(root, "a", "fresh", argv)
    assert {"plan_a.md", "plan_b.md"} <= _listed(capsys, argv)


def test_project_indexed_with_an_explicit_root(work, tmp_path: Path, capsys) -> None:
    """roots を設定に書かず、--root で索引を作って使っている人にも効く。"""
    root, _argv = work
    config = tmp_path / "no-roots.yaml"
    config.write_text("release_tracking:\n  mode: disabled\n", encoding="utf-8")
    assert main(["index-sync", "--root", str(root), "--config", str(config)]) == 0
    _new(root, "a", "fresh", ["--config", str(config)])
    listed = _listed(capsys, ["--root", str(root), "--config", str(config)])
    assert any(name.startswith("plan_fresh") for name in listed) and "plan_b.md" in listed


@pytest.mark.parametrize("kind", ["junction", "symlink"])
def test_queue_linked_out_of_the_project(work, tmp_path: Path, isolate_index_db: Path, kind: str) -> None:
    root, argv = work
    (root / "c/.git").mkdir(parents=True)
    (root / "c/docs").mkdir()
    real = tmp_path / "shared/c"
    _doc(real / "plan_c.md")
    link = root / "c/docs/local"
    if kind == "junction":
        if os.name != "nt":
            pytest.skip("junction は Windows だけ")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(real)], check=True, capture_output=True)
    else:
        try:
            link.symlink_to(real, target_is_directory=True)
        except OSError:
            pytest.skip("symlink を作れない環境")
    assert main(["index-sync", *argv]) == 0
    _new(root, "c", "fresh", argv)
    rows = _rows(isolate_index_db)
    assert [pid for name, pid in rows.items() if name.startswith(("plan_c", "plan_fresh"))] == ["c", "c"]


@pytest.mark.parametrize("shared_first", [True, False])
def test_queue_linked_into_another_scan_root(
    tmp_path: Path, isolate_index_db: Path, shared_first: bool
) -> None:
    """queue の実体を並べた共有フォルダも roots にあるとき、index-sync と同じ持ち主の下に入る。"""
    root, shared = tmp_path / "work", tmp_path / "shared"
    (root / "b/.git").mkdir(parents=True)
    _doc(root / "b/docs/local/plan_b.md")
    (root / "a/.git").mkdir(parents=True)
    (root / "a/docs").mkdir()
    _doc(shared / "a/local/plan_a.md")
    _doc(shared / "a/local/plan_a-done.md", "done", "完了")
    link, real = root / "a/docs/local", shared / "a/local"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(real)], check=True, capture_output=True)
    else:
        link.symlink_to(real, target_is_directory=True)
    roots = [shared, root] if shared_first else [root, shared]
    config = tmp_path / "global.yaml"
    config.write_text(
        "roots:\n" + "".join(f"  - {path.as_posix()}\n" for path in roots)
        + f"trusted_queue_dirs:\n  - {shared.as_posix()}\nrelease_tracking:\n  mode: disabled\n",
        encoding="utf-8",
    )
    argv = ["--config", str(config)]

    def ids() -> list[tuple[str, str]]:
        with sqlite3.connect(isolate_index_db) as conn:
            rows = conn.execute("SELECT project_id, abs_path FROM files").fetchall()
        return sorted((project, Path(path).name) for project, path in rows)

    assert main(["index-sync", *argv]) == 0
    _new(root, "a", "fresh", argv)
    assert main(["sweep", *argv, "--project-dir", str(root / "a")]) == 0
    after = ids()
    assert [name for project, name in after if project == "a"] == ["plan_a.md", "plan_fresh.md"]
    assert main(["index-sync", *argv]) == 0
    assert ids() == after


def test_same_folder_name_does_not_take_over_the_other_project(work, isolate_index_db: Path, capsys) -> None:
    root, argv = work
    assert main(["index-sync", *argv]) == 0
    (root / "team/a/.git").mkdir(parents=True)
    _new(root / "team", "a", "twin", argv)
    rows = _rows(isolate_index_db)
    twin = next(pid for name, pid in rows.items() if name.startswith("plan_twin"))
    assert rows["plan_a.md"] == "a" and twin.startswith("a@")
    # 次の index-sync でも、同じ ID のまま変わらない。
    assert main(["index-sync", *argv]) == 0
    assert _rows(isolate_index_db) == rows


def test_broken_index_does_not_fail_the_command(work, isolate_index_db: Path, capsys) -> None:
    root, argv = work
    isolate_index_db.write_bytes(b"not a database, just some text that is long enough" * 4)
    _new(root, "a", "fresh", argv)
    assert "index-sync" in capsys.readouterr().err
    assert len(list((root / "a/docs/local").glob("plan_fresh*.md"))) == 1


def test_new_does_not_walk_the_whole_root(work, monkeypatch) -> None:
    root, argv = work
    assert main(["index-sync", *argv]) == 0
    scan_module.clear_work_dir_alias_cache()
    walked: list[Path] = []
    real = scan_module.os.walk
    monkeypatch.setattr(
        scan_module.os, "walk", lambda top, **kw: walked.append(Path(top)) or real(top, **kw)
    )
    _new(root, "a", "fresh", argv)
    assert walked and all(top.is_relative_to((root / "a").resolve()) for top in walked)


def test_undo_lists_the_restored_document_again(work, capsys) -> None:
    """sweep が索引から外した文書は、undo で戻したら index-sync を待たずに一覧へ戻る。"""
    root, argv = work
    done = _doc(root / "a/docs/local/plan_a-done.md", "done", "完了")
    assert main(["index-sync", *argv]) == 0
    assert main(["sweep", *argv]) == 0
    assert main(["undo", *argv]) == 0
    assert done.is_file()
    assert _listed(capsys, argv) == {"plan_a.md", "plan_a-done.md", "plan_b.md"}


@pytest.mark.parametrize("folder", ["a/node_modules/x", "a/vendor/x", "archive/x", "a/docs/old/x"])
def test_project_the_scan_does_not_reach_is_not_added(work, isolate_index_db: Path, folder: str) -> None:
    """index-sync が降りない場所のプロジェクトを足すと、索引にだけ残り続ける。"""
    root, argv = work
    (root / ".gitignore").write_text("vendor/\n", encoding="utf-8")
    (root / "a/.docsweep.yaml").write_text("archive_dir: docs/old\n", encoding="utf-8")
    assert main(["index-sync", *argv]) == 0
    before = _rows(isolate_index_db)
    (root / folder / ".git").mkdir(parents=True)
    assert main(["new", "plan", "fresh", "--no-due", "--project-dir", str(root / folder), *argv]) == 0
    assert _rows(isolate_index_db) == before


def test_leftover_id_of_the_same_folder_is_not_picked(work, isolate_index_db: Path) -> None:
    """同じ場所を指す古い ID の行が残っていても、今の ID のほうへ入れる。"""
    root, argv = work
    assert main(["index-sync", *argv]) == 0
    with sqlite3.connect(isolate_index_db) as conn:
        conn.execute(
            "INSERT INTO projects (project_id, root_path) "
            "SELECT 'A-old', root_path FROM projects WHERE project_id = 'a'"
        )
    _new(root, "a", "fresh", argv)
    rows = _rows(isolate_index_db)
    assert [pid for name, pid in rows.items() if name.startswith("plan_fresh")] == ["a"]
