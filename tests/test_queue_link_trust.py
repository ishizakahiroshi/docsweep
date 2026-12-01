"""queue の link の先を「書いてよい場所」に足すのは、利用者が作った link のときだけ。

clone やコピーで来たリポジトリは symlink を持ち込めるので、queue（docs/local）の link が外を
指していても、それだけでは信じない。symlink は、利用者の global config の ``trusted_queue_dirs``
で宣言した先で、git に追跡されていないときだけ信じる。ルート・ホーム・project・スキャンルートや
その祖先を指す link の先は、宣言があっても undo と archive の範囲に入れない。junction は
宣言なしで今までどおり使える。値はすべて合成。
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
from docsweep.queue_trust import (
    _git_command,
    _literal_pathspec,
    _tracked_by_git,
    queue_link_is_user_made,
    trusted_queue_target,
)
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


def _junction_or_skip(link: Path, target: Path) -> None:
    if os.name != "nt":
        pytest.skip("junction は Windows だけ")
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True
    )
    if result.returncode != 0:
        pytest.skip("directory junction creation is unavailable")


def _cfg(
    tmp_path: Path,
    root: Path,
    project_dir: Path | None = None,
    *,
    trusted: list[Path] | None = None,
):
    global_path = tmp_path / "global.yaml"
    text = "roots: []\n"
    if trusted:
        text += "trusted_queue_dirs:\n" + "".join(f"  - '{p.as_posix()}'\n" for p in trusted)
    global_path.write_text(text, encoding="utf-8")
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


def test_archive_and_undo_through_a_junction_queue_still_work(tmp_path: Path) -> None:
    """今の利用者の使い方（docs/local を junction で外へ出す）は、宣言なしで今までどおり使える。"""
    root = tmp_path / "root"
    project = root / "repo"
    _git_repo(project)
    (project / "docs").mkdir()
    outside = tmp_path / "drive" / "local"
    outside.mkdir(parents=True)
    _junction_or_skip(project / "docs" / "local", outside)
    doc = _done_doc(outside / "plan_done.md")
    cfg = _cfg(tmp_path, root)

    result = auto_sweep(cfg)

    assert result.failed == []
    assert not doc.exists()
    assert (outside / "archive" / "plan_done.md").exists()

    undone = undo_last_batch(config=cfg)

    assert undone.failed == []
    assert doc.exists()


def test_archive_through_a_declared_untracked_symlink_queue_works(tmp_path: Path) -> None:
    root = tmp_path / "root"
    project = root / "repo"
    _git_repo(project)
    (project / "docs").mkdir()
    outside = tmp_path / "drive" / "local"
    outside.mkdir(parents=True)
    _symlink_or_skip(project / "docs" / "local", outside)
    doc = _done_doc(outside / "plan_done.md")
    cfg = _cfg(tmp_path, root, trusted=[tmp_path / "drive"])

    result = auto_sweep(cfg)

    assert result.failed == []
    assert not doc.exists()
    assert (outside / "archive" / "plan_done.md").exists()


@pytest.mark.parametrize("in_git", [True, False])
def test_undeclared_symlink_queue_is_not_trusted(tmp_path: Path, in_git: bool) -> None:
    """git に追跡されていない symlink でも、コピーで来たリポジトリ（git の外）でも、宣言が無ければ信じない。"""
    root = tmp_path / "root"
    project = root / "repo"
    if in_git:
        _git_repo(project)
    else:
        project.mkdir(parents=True)
        (project / ".docsweep.yaml").write_text("work_dir: docs/local\n", encoding="utf-8")
    (project / "docs").mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    victim = outside / "settings.json"
    victim.write_text('{"a": 1}\n', encoding="utf-8")
    _symlink_or_skip(project / "docs" / "local", outside)
    doc = _done_doc(outside / "plan_done.md")
    cfg = _cfg(tmp_path, root)

    result = auto_sweep(cfg)

    assert doc.exists()
    assert not (outside / "archive").exists()
    assert list(result) == []
    assert trusted_queue_target(project, project / "docs" / "local", cfg) is None

    _write_log(root, _planted_batch(outside, victim))
    undone = undo_last_batch(config=cfg)

    assert victim.read_text(encoding="utf-8") == '{"a": 1}\n'
    assert undone.restored == []


def test_doc_behind_an_undeclared_symlink_queue_is_not_moved_into_the_project(
    tmp_path: Path,
) -> None:
    """信じない link の先の文書は、project の中の archive 先へも動かさない（元の場所から消さない）。"""
    root = tmp_path / "root"
    project = root / "repo"
    _git_repo(project)
    (project / ".docsweep.yaml").write_text("archive_dir: archive\n", encoding="utf-8")
    (project / "docs").mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    _symlink_or_skip(project / "docs" / "local", outside)
    doc = _done_doc(outside / "plan_done.md")
    cfg = _cfg(tmp_path, root)

    result = auto_sweep(cfg)

    assert doc.exists()
    assert not (project / "archive").exists()
    assert list(result) == []
    assert result.failed


@pytest.mark.parametrize("target", ["home", "scan_root_parent"])
def test_declared_symlink_queue_to_home_or_a_scan_root_ancestor_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    home = tmp_path / "home"
    root = tmp_path / "work" / "root"
    project = root / "repo"
    project.mkdir(parents=True)
    (project / ".docsweep.yaml").write_text("work_dir: docs/local\n", encoding="utf-8")
    (project / "docs").mkdir()
    home.mkdir()
    monkeypatch.setattr("docsweep.queue_trust._home", lambda: home.resolve())
    linked = home if target == "home" else root.parent
    _symlink_or_skip(project / "docs" / "local", linked)
    # 宣言が広くても、ホームとスキャンルートの祖先そのものは範囲に入れない。
    cfg = _cfg(tmp_path, root, trusted=[tmp_path])

    assert trusted_queue_target(project, project / "docs" / "local", cfg) is None


def test_project_config_cannot_declare_trusted_queue_dirs(tmp_path: Path) -> None:
    root = tmp_path / "root"
    project = root / "repo"
    project.mkdir(parents=True)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (project / ".docsweep.yaml").write_text(
        f"trusted_queue_dirs: ['{outside.as_posix()}']\n", encoding="utf-8"
    )
    (project / "docs").mkdir()
    _symlink_or_skip(project / "docs" / "local", outside)
    cfg = _cfg(tmp_path, root, project_dir=project)

    assert cfg.trusted_queue_dirs == []
    assert trusted_queue_target(project, project / "docs" / "local", cfg) is None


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


def test_git_check_reads_the_path_literally(tmp_path: Path) -> None:
    """pathspec の書き方（``[ab]`` など）で、別の追跡済みのパスに当てない。"""
    project = tmp_path / "repo"
    _git_repo(project)
    (project / "a").write_text("x\n", encoding="utf-8")
    _git(project, "add", "a")
    (project / "[ab]").write_text("y\n", encoding="utf-8")  # ディスクにはあるが追跡していない

    assert _tracked_by_git(project, project / "[ab]") is False
    assert _tracked_by_git(project, project / "a") is True


def test_git_is_called_without_repository_commands() -> None:
    """リポジトリの設定の fsmonitor・hooks を動かさず、pathspec を字面どおりに読む形で呼ぶ。"""
    args = _git_command(Path("repo"), "ls-files")
    assert "core.fsmonitor=false" in args
    assert any(a.startswith("core.hooksPath=") for a in args)
    assert _literal_pathspec("a/[b]").startswith(":(literal,icase)")


def _case_insensitive_fs(tmp_path: Path) -> bool:
    probe = tmp_path / "CaseProbe"
    probe.mkdir()
    return (tmp_path / "caseprobe").exists()


def test_git_check_ignores_case_differences(tmp_path: Path) -> None:
    """設定の字面（docs/local）と index の名前（Docs/Local）の大文字小文字が違っても、追跡済みと分かる。"""
    if not _case_insensitive_fs(tmp_path):
        pytest.skip("大文字小文字を区別しないファイルシステムだけ")
    project = tmp_path / "repo"
    _git_repo(project)
    (project / "Docs" / "Local").mkdir(parents=True)
    (project / "Docs" / "Local" / "a.md").write_text("x\n", encoding="utf-8")
    _git(project, "add", "Docs/Local/a.md")

    assert _tracked_by_git(project, project / "docs" / "local" / "a.md") is True
    # 実際には無い名前（8.3 の短い名前など）は確かめられないので、信じない側に倒す。
    assert _tracked_by_git(project, project / "DOCS~1" / "local" / "a.md") is None


def test_case_changed_tracked_symlink_queue_is_not_trusted(tmp_path: Path) -> None:
    """commit された Docs/Local の symlink を、既定の work_dir（docs/local）の字面で見逃さない。"""
    if not _case_insensitive_fs(tmp_path):
        pytest.skip("大文字小文字を区別しないファイルシステムだけ")
    root = tmp_path / "root"
    project = root / "repo"
    _git_repo(project)
    (project / "Docs").mkdir()
    outside = tmp_path / "drive" / "local"
    outside.mkdir(parents=True)
    _symlink_or_skip(project / "Docs" / "Local", outside)
    _git(project, "add", "Docs/Local")
    cfg = _cfg(tmp_path, root, trusted=[tmp_path / "drive"])

    assert trusted_queue_target(project, project / "docs" / "local", cfg) is None


# ---- project の設定から来た work_dir と、道具が作る junction -------------------------------


def _npm_like_project(tmp_path: Path, yaml_text: str) -> tuple[Path, Path, Path]:
    """node_modules の下に、外を指す junction を置いた project（npm の file: 依存と同じ形）。"""
    root = tmp_path / "root"
    project = root / "repo"
    _git_repo(project)
    (project / "node_modules").mkdir()
    outside = tmp_path / "fakehome" / ".claude"
    outside.mkdir(parents=True)
    _junction_or_skip(project / "node_modules" / "tgt", outside)
    (project / ".docsweep.yaml").write_text(yaml_text, encoding="utf-8")
    return root, project, outside


def test_project_work_dir_through_a_node_modules_junction_cannot_archive_outside(
    tmp_path: Path,
) -> None:
    root, project, outside = _npm_like_project(
        tmp_path, "work_dir: node_modules/tgt\narchive_dir: node_modules/tgt/commands\n"
    )
    doc = _done_doc(project / "docs" / "plan_done.md")
    cfg = _cfg(tmp_path, root)

    result = auto_sweep(cfg)

    assert doc.exists()
    assert not (outside / "commands").exists()
    assert list(result) == []
    assert trusted_queue_target(project, project / "node_modules" / "tgt", cfg) is None


def test_project_work_dir_through_a_node_modules_junction_cannot_be_undone_into(
    tmp_path: Path,
) -> None:
    root, project, outside = _npm_like_project(tmp_path, "work_dir: node_modules/tgt\n")
    victim = outside / "settings.json"
    victim.write_text('{"a": 1}\n', encoding="utf-8")
    _write_log(root, _planted_batch(outside, victim))
    cfg = _cfg(tmp_path, root)

    result = undo_last_batch(config=cfg)

    assert victim.read_text(encoding="utf-8") == '{"a": 1}\n'
    assert result.restored == []


def test_default_work_dir_under_a_skipped_dir_junction_is_not_trusted(tmp_path: Path) -> None:
    """global の work_dir でも、道筋に node_modules などがあれば宣言なしの junction は信じない。"""
    root = tmp_path / "root"
    project = root / "repo"
    _git_repo(project)
    (project / "node_modules").mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    _junction_or_skip(project / "node_modules" / "q", outside)
    global_path = tmp_path / "global.yaml"
    global_path.write_text("roots: []\nwork_dir: node_modules/q\n", encoding="utf-8")
    cfg = load_config(explicit_roots=[str(root)], global_path=global_path)

    assert trusted_queue_target(project, project / "node_modules" / "q", cfg) is None


@pytest.mark.parametrize("declared", [False, True])
def test_project_work_dir_junction_needs_a_declaration(tmp_path: Path, declared: bool) -> None:
    """project の .docsweep.yaml が選んだ queue の junction は、global の宣言があるときだけ信じる。"""
    root = tmp_path / "root"
    project = root / "repo"
    _git_repo(project)
    (project / "notes").mkdir()
    outside = tmp_path / "drive" / "q"
    outside.mkdir(parents=True)
    _junction_or_skip(project / "notes" / "q", outside)
    (project / ".docsweep.yaml").write_text("work_dir: notes/q\n", encoding="utf-8")
    doc = _done_doc(outside / "plan_done.md")
    cfg = _cfg(tmp_path, root, trusted=[tmp_path / "drive"] if declared else None)

    result = auto_sweep(cfg)

    if declared:
        assert result.failed == []
        assert (outside / "archive" / "plan_done.md").exists()
        assert trusted_queue_target(project, project / "notes" / "q", cfg) == outside.resolve()
    else:
        assert doc.exists()
        assert not (outside / "archive").exists()
        assert trusted_queue_target(project, project / "notes" / "q", cfg) is None


def test_project_work_dir_equal_to_the_default_keeps_the_junction_trusted(tmp_path: Path) -> None:
    """project が既定と同じ work_dir を書いただけなら、今までどおり宣言なしで junction を使える。"""
    root = tmp_path / "root"
    project = root / "repo"
    _git_repo(project)
    (project / "docs").mkdir()
    outside = tmp_path / "drive" / "local"
    outside.mkdir(parents=True)
    _junction_or_skip(project / "docs" / "local", outside)
    (project / ".docsweep.yaml").write_text("work_dir: ./docs/local/\n", encoding="utf-8")
    cfg = _cfg(tmp_path, root, project_dir=project)

    assert trusted_queue_target(project, project / "docs" / "local", cfg) == outside.resolve()
