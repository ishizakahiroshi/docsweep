"""``--project-dir`` を付けたコマンドは、そのプロジェクトの文書だけを対象にする。

設定を読む場所を決めるだけで、対象は roots の全プロジェクトのままだったので、1 つのフォルダを
名指しした promote / sweep がほかのプロジェクトの文書まで動かしていた。
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

from docsweep.cli import main


def _doc(path: Path, state: str, label: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntype: plan\nstatus: draft\ndocsweep_state: {state}\n---\n# [{label}] {path.stem}\n",
        encoding="utf-8",
        newline="\n",
    )
    return path


def _project(root: Path, name: str) -> Path:
    project = root / name
    (project / ".git").mkdir(parents=True)
    _doc(project / f"docs/local/plan_{name}-done.md", "done", "完了")
    _doc(project / f"docs/local/plan_{name}-watch.md", "watching", "様子見")
    return project


@pytest.fixture
def two(tmp_path: Path) -> tuple[Path, Path, list[str]]:
    """roots に 2 つのプロジェクトが入る場所。戻り値は (a, b, 共通の引数)。"""
    root = tmp_path / "work"
    a, b = _project(root, "a"), _project(root, "b")
    config = tmp_path / "global.yaml"
    config.write_text(f"roots:\n  - {root.as_posix()}\n", encoding="utf-8")
    return a, b, ["--config", str(config)]


def _live(project: Path) -> list[str]:
    return sorted(p.name for p in (project / "docs/local").glob("plan_*.md"))


def _json(capsys: pytest.CaptureFixture[str], argv: list[str]):
    capsys.readouterr()
    main(argv)
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(
    ("command", "left"), [("sweep", "plan_a-watch.md"), ("promote", "plan_a-done.md")]
)
def test_moves_only_the_named_project(two, command: str, left: str) -> None:
    a, b, common = two
    assert main([command, *common, "--project-dir", str(a)]) == 0
    assert _live(a) == [left]
    assert _live(b) == ["plan_b-done.md", "plan_b-watch.md"]


def test_dry_run_and_lists_show_only_the_named_project(two, capsys) -> None:
    a, _b, common = two
    scope = [*common, "--project-dir", str(a)]
    moved = _json(capsys, ["sweep", *scope, "--dry-run", "--json"])["moved"]
    assert [Path(m["src"]).name for m in moved] == ["plan_a-done.md"]
    assert {r["project"] for r in _json(capsys, ["scan", *scope, "--all", "--json"])} == {"a"}
    # 名指ししないときは、今までどおり全部を対象にする。
    assert {r["project"] for r in _json(capsys, ["scan", *common, "--all", "--json"])} == {"a", "b"}


def test_index_backed_lists_show_only_the_named_project(two, capsys) -> None:
    a, b, common = two
    assert main(["index-sync", *common]) == 0
    rows = _json(capsys, ["scan", *common, "--project-dir", str(a), "--all", "--json"])
    assert {r["project"] for r in rows} == {"a"}
    # 索引を作ったあとにできたプロジェクトを名指ししても、0 件と答えない。
    c = _project(a.parent, "c")
    rows = _json(capsys, ["scan", *common, "--project-dir", str(c), "--all", "--json"])
    assert {r["project"] for r in rows} == {"c"}
    assert b.is_dir()


@pytest.mark.parametrize("where", ["other project", "outside the roots", "inside"])
def test_brief_and_activity_answer_for_the_named_project(
    two, tmp_path: Path, capsys, monkeypatch, where: str
) -> None:
    """別のプロジェクトの中で打っても、今いるほうを「作業文書がありません」と答えない。"""
    a, b, common = two
    monkeypatch.chdir({"other project": b, "outside the roots": tmp_path, "inside": a / "docs"}[where])
    scope = [*common, "--project-dir", str(a), "--json"]
    (brief,) = _json(capsys, ["brief", *scope])["projects"]
    assert (brief["project"], brief["open_count"]) == ("a", 1)
    activity = json.dumps(_json(capsys, ["activity", *scope]))
    assert "plan_a-watch.md" in activity and "plan_b-" not in activity


def test_plain_undo_finds_the_move_and_named_undo_leaves_others(two) -> None:
    """移動の記録は今までどおりスキャンルートに残り、--project-dir の無い undo でも戻せる。"""
    a, b, common = two
    assert main(["sweep", *common, "--project-dir", str(a)]) == 0
    assert main(["sweep", *common, "--project-dir", str(b)]) == 0
    # a を名指しした undo は、後から移した b ではなく a を戻す。
    assert main(["undo", *common, "--project-dir", str(a)]) == 0
    assert _live(a) == ["plan_a-done.md", "plan_a-watch.md"]
    assert _live(b) == ["plan_b-watch.md"]
    assert main(["undo", *common]) == 0
    assert _live(b) == ["plan_b-done.md", "plan_b-watch.md"]


def test_named_undo_of_a_shared_batch_restores_only_its_part(two) -> None:
    a, b, common = two
    assert main(["sweep", *common]) == 0
    assert main(["undo", *common, "--project-dir", str(a)]) == 0
    assert _live(a) == ["plan_a-done.md", "plan_a-watch.md"]
    assert _live(b) == ["plan_b-watch.md"]
    assert main(["undo", *common]) == 0
    assert _live(b) == ["plan_b-done.md", "plan_b-watch.md"]


def test_cross_project_index_file_keeps_every_project(two) -> None:
    """INDEX は全プロジェクトの一覧なので、1 つを名指しした sweep でほかを消さない。"""
    a, _b, common = two
    assert main(["sweep", *common, "--project-dir", str(a)]) == 0
    index = json.loads((a.parent / ".docsweep/INDEX.json").read_text(encoding="utf-8"))
    listed = {d["project"] for docs in index["by_state"].values() for d in docs}
    assert listed == {"a", "b"}


def test_project_outside_the_configured_roots_is_used_as_the_root(two, tmp_path: Path) -> None:
    a, b, common = two
    other = _project(tmp_path / "elsewhere", "c")
    assert main(["sweep", *common, "--project-dir", str(other)]) == 0
    assert _live(other) == ["plan_c-watch.md"]
    assert len(_live(a)) == len(_live(b)) == 2


@pytest.mark.parametrize("command", ["index-sync", "index-rebuild"])
def test_index_commands_keep_every_project(
    two, tmp_path: Path, isolate_index_db: Path, command: str
) -> None:
    """索引は全プロジェクトの写しなので、roots の外を名指ししてもほかを消さない。"""
    a, _b, common = two
    other = _project(tmp_path / "elsewhere", "c")
    assert main(["index-sync", *common]) == 0
    late = _doc(a / "docs/local/plan_a-late.md", "planned", "計画")
    assert main([command, *common, "--project-dir", str(other)]) == 0
    with sqlite3.connect(isolate_index_db) as conn:
        rows = conn.execute("SELECT project_id, abs_path FROM files").fetchall()
    assert {project for project, _path in rows} == {"a", "b"}
    assert late.name in {Path(path).name for _project_id, path in rows}


def test_root_option_does_not_widen_the_named_project(two) -> None:
    a, b, _common = two
    assert main(["sweep", "--root", str(a.parent), "--project-dir", str(a)]) == 0
    assert _live(a) == ["plan_a-watch.md"]
    assert len(_live(b)) == 2


def test_folder_inside_a_project_keeps_its_archive_out(two, capsys) -> None:
    """プロジェクトの中のフォルダを名指ししても、上の .docsweep.yaml に書いた archive 先は対象にしない。"""
    a, _b, common = two
    (a / ".docsweep.yaml").write_text("archive_dir: docs/old\n", encoding="utf-8")
    _doc(a / "docs/old/plan_a-old.md", "done", "完了")
    argv = [*common, "--project-dir", str(a / "docs")]
    rows = _json(capsys, ["scan", *argv, "--all", "--json"])
    assert sorted(Path(r["path"]).name for r in rows) == ["plan_a-done.md", "plan_a-watch.md"]
    assert main(["sweep", *argv]) == 0
    assert (a / "docs/old/plan_a-done.md").is_file()


@pytest.mark.parametrize("folder", ["docs/local/archive", "docs/local/archive/v0.1.x", "docs/old"])
def test_folder_inside_the_archive_is_left_alone(two, folder: str) -> None:
    """archive の中のフォルダを名指ししても、archive 済みの文書を動かさない。"""
    a, _b, common = two
    if folder == "docs/old":
        (a / ".docsweep.yaml").write_text("archive_dir: docs/old\n", encoding="utf-8")
    old = _doc(a / folder / "v0.1.x/plan_a-old.md", "done", "完了")
    watch = _doc(a / folder / "plan_a-older.md", "watching", "様子見")
    argv = [*common, "--project-dir", str(a / folder)]
    assert main(["sweep", *argv]) == 0
    assert main(["promote", *argv]) == 0
    assert old.is_file() and watch.is_file()
    # archive の中のフォルダが 1 つのプロジェクトなら、その文書は対象にする。
    nested = _project(a / folder, "x")
    assert main(["sweep", *common, "--project-dir", str(nested)]) == 0
    assert _live(nested) == ["plan_x-watch.md"]


def test_undo_of_a_folder_restores_the_reference_outside_it(two) -> None:
    """sweep が直した README の参照も、文書と一緒に戻す（残すと、無い場所を指したままになる）。"""
    a, _b, common = two
    _doc(a / "docs/more/plan_a-more.md", "done", "完了")
    readme = a / "README.md"
    before = "[1](docs/local/plan_a-done.md) [2](docs/more/plan_a-more.md)\n"
    readme.write_text(before, encoding="utf-8", newline="\n")
    git = ["git", "-C", str(a), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "x"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    argv = [*common, "--project-dir", str(a / "docs/more")]
    assert main(["sweep", *argv, "--ref-scope", "repo"]) == 0
    assert "archive/plan_a-more.md" in readme.read_text(encoding="utf-8")
    assert main(["undo", *argv]) == 0
    assert readme.read_text(encoding="utf-8") == before
    # 同じ操作で外の文書も動かしたときは、残りを戻すまで参照を変えない。
    assert main(["sweep", *common, "--project-dir", str(a), "--ref-scope", "repo"]) == 0
    moved = readme.read_text(encoding="utf-8")
    assert main(["undo", *argv]) == 0
    assert readme.read_text(encoding="utf-8") == moved != before
    assert main(["undo", *common]) == 0
    assert readme.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("scope", ["queue", "repo"])
@pytest.mark.parametrize("order", [("one", "two"), ("two", "one"), ("one", None), ("two", None)])
def test_undo_folder_by_folder_ends_where_it_started(two, scope: str, order: tuple) -> None:
    """一緒に移した文書をフォルダごとに分けて戻しても、最後には全部の参照が元どおりになる。"""
    a, _b, common = two
    (a / "docs/local/plan_a-done.md").unlink()
    texts = {}
    for folder, other in (("one", "two"), ("two", "one")):
        doc = _doc(a / f"docs/local/{folder}/plan_{folder}.md", "done", "完了")
        doc.write_text(
            doc.read_text(encoding="utf-8") + f"[x](../{other}/plan_{other}.md)\n",
            encoding="utf-8", newline="\n",
        )
        texts[doc] = doc.read_text(encoding="utf-8")
    readme = _doc(a / "docs/local/plan_a-index.md", "planned", "計画")
    readme.write_text(
        readme.read_text(encoding="utf-8") + "[1](one/plan_one.md) [2](two/plan_two.md)\n",
        encoding="utf-8", newline="\n",
    )
    texts[readme] = readme.read_text(encoding="utf-8")
    git = ["git", "-C", str(a), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "x"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    assert main(["sweep", *common, "--project-dir", str(a), "--ref-scope", scope]) == 0
    assert readme.read_text(encoding="utf-8") != texts[readme]
    for folder in order:
        named = ["--project-dir", str(a / "docs/local" / folder)] if folder else []
        assert main(["undo", *common, *named]) == 0
    assert {path: path.read_text(encoding="utf-8") for path in texts} == texts


def test_missing_project_dir_stops_instead_of_reporting_nothing(two, capsys) -> None:
    a, b, common = two
    assert main(["sweep", *common, "--project-dir", str(a.parent / "typo")]) == 2
    assert "typo" in capsys.readouterr().err
    assert len(_live(a)) == len(_live(b)) == 2


def _link(link: Path, target: Path, kind: str) -> None:
    if kind == "junction":
        if os.name != "nt":
            pytest.skip("junction は Windows だけ")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
        return
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("symlink を作れない環境")


def test_export_and_resurrect_read_only_the_named_archive(two) -> None:
    from docsweep.config import load_config
    from docsweep.export import _gather_archive_files
    from docsweep.resurrect.service import _walk_archive
    from docsweep.scan import limit_to_project

    a, b, _common = two
    assert main(["sweep", "--root", str(a.parent)]) == 0
    config = load_config(project_dir=a, explicit_roots=[str(a.parent)])
    assert len(_gather_archive_files(config)) == len(_walk_archive(config)) == 2
    limit_to_project(config, a, explicit_roots=True)
    assert [Path(item[1]).name for item in _gather_archive_files(config)] == ["plan_a-done.md"]
    assert [path.name for path, _text in _walk_archive(config)] == ["plan_a-done.md"]


@pytest.mark.parametrize("shared_is_root", [False, True])
@pytest.mark.parametrize("kind", ["junction", "symlink"])
def test_queue_linked_into_a_shared_folder(
    tmp_path: Path, capsys, kind: str, shared_is_root: bool
) -> None:
    """作業 queue を、全プロジェクトの queue を並べた共有フォルダへ link で出している形。"""
    root = tmp_path / "work"
    shared = tmp_path / "shared" if shared_is_root else root / "shared"
    for name in ("a", "b"):
        (root / name / ".git").mkdir(parents=True)
        (root / name / "docs").mkdir()
        real = shared / name / "local"
        _doc(real / f"plan_{name}-watch.md", "watching", "様子見")
        _doc(real / f"archive/v0.1.x/plan_{name}-old.md", "watching", "様子見")
        _link(root / name / "docs/local", real, kind)
    config = tmp_path / "global.yaml"
    config.write_text(
        "roots:\n"
        + (f"  - {shared.as_posix()}\n" if shared_is_root else "")
        + f"  - {root.as_posix()}\ntrusted_queue_dirs:\n  - {shared.as_posix()}\n",
        encoding="utf-8",
    )
    argv = ["--config", str(config), "--project-dir", str(root / "a")]
    moved = _json(capsys, ["promote", *argv, "--dry-run", "--json"])
    assert [(m["project"], Path(m["src"]).name) for m in moved] == [("a", "plan_a-watch.md")]
    # archive 先は、link の実体の側ではなく、名指しされたプロジェクトの queue の中。
    assert Path(moved[0]["dst"]).parent == (shared / "a/local/archive").resolve()
    assert main(["index-sync", "--config", str(config)]) == 0
    rows = _json(capsys, ["scan", *argv, "--all", "--json"])
    assert [Path(r["path"]).name for r in rows] == ["plan_a-watch.md"]
    # queue 自身を位置引数で渡したときは、link でない queue と同じく移さずに止まる。
    assert main(["promote", str(root / "a/docs/local"), *argv]) == 2
    assert (shared / "a/local/plan_a-watch.md").is_file()
