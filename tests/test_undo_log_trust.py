"""undo は移動ログ（<root>/.docsweep/moves.jsonl）の記録をそのまま信じない。

ログは scan root の下にあるので、clone したリポジトリが commit した行が混ざりうる。
その root（か queue の実体）の外・保護されたディレクトリ・文書でない拡張子を指す行は
動かさず、書き換えもしない。値はすべて合成。
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from docsweep.archive import move_log_path
from docsweep.config import load_config
from docsweep.services.archive import archive_done, undo_last_batch


def _setup(tmp_path: Path):
    root = tmp_path / "root"
    project = root / "repo"
    (project / ".git").mkdir(parents=True)
    queue = project / "docs" / "local"
    queue.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    global_path = tmp_path / "global.yaml"
    global_path.write_text("roots: []\n", encoding="utf-8")
    cfg = load_config(explicit_roots=[str(root)], global_path=global_path)
    return root, project, queue, outside, cfg


def _write_log(root: Path, entries: list[dict], *, append: bool = False) -> None:
    log = move_log_path(root)
    log.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if append else "w"
    with log.open(mode, encoding="utf-8") as fh:
        for entry in entries:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _move(src: str, dst: str, bid: str = "b-planted") -> dict:
    return {"ts": "2026-01-01T00:00:00", "op": "archive", "project": "repo",
            "status": "done", "src": src, "dst": dst, "batch_id": bid}


def test_move_to_outside_root_is_not_done(tmp_path: Path) -> None:
    root, _project, queue, outside, cfg = _setup(tmp_path)
    payload = queue / "archive" / "plan_payload.md"
    payload.parent.mkdir(parents=True)
    payload.write_text("payload\n", encoding="utf-8")
    target = outside / "plan_x.md"
    _write_log(root, [_move(target.as_posix(), payload.as_posix())])

    result = undo_last_batch(config=cfg)

    assert not target.exists()
    assert payload.exists()
    assert result.restored == []


def test_relative_path_is_not_followed(tmp_path: Path, monkeypatch) -> None:
    root, _project, queue, outside, cfg = _setup(tmp_path)
    # 相対パスが解決される先（作業ディレクトリ）を tmp の中にしておく。
    monkeypatch.chdir(root)
    payload = queue / "archive" / "plan_payload.md"
    payload.parent.mkdir(parents=True)
    payload.write_text("payload\n", encoding="utf-8")
    _write_log(root, [_move("../outside/plan_rel.md", payload.as_posix())])

    result = undo_last_batch(config=cfg)

    assert not (outside / "plan_rel.md").exists()
    assert payload.exists()
    assert result.restored == []


def test_move_out_of_user_file_outside_root_is_not_done(tmp_path: Path) -> None:
    root, _project, queue, outside, cfg = _setup(tmp_path)
    secret = outside / "notes.md"
    secret.write_text("mine\n", encoding="utf-8")
    dest = queue / "plan_stolen.md"
    _write_log(root, [_move(dest.as_posix(), secret.as_posix())])

    undo_last_batch(config=cfg)

    assert secret.exists()
    assert not dest.exists()


def test_move_into_protected_dir_or_non_document_is_not_done(tmp_path: Path) -> None:
    root, project, queue, _outside, cfg = _setup(tmp_path)
    payload = queue / "archive" / "plan_payload.md"
    payload.parent.mkdir(parents=True)
    payload.write_text("payload\n", encoding="utf-8")
    hook = project / ".git" / "hooks" / "plan_hook.md"
    script = project / "conftest.py"
    _write_log(root, [
        _move(hook.as_posix(), payload.as_posix(), "b1"),
        _move(script.as_posix(), payload.as_posix(), "b2"),
    ])

    undo_last_batch(config=cfg)

    assert not hook.exists()
    assert not script.exists()
    assert payload.exists()


def test_ref_rewrite_outside_root_or_with_empty_after_is_not_applied(tmp_path: Path) -> None:
    root, _project, queue, outside, cfg = _setup(tmp_path)
    victim = outside / "victim.txt"
    victim.write_text("hello world\n", encoding="utf-8")
    inside = queue / "plan_inside.md"
    inside.write_text("# [計画] inside\n\nbody\n", encoding="utf-8")
    # 正規のバッチ（root の中の archive）に、仕込まれた書き換えの行を混ぜる。
    doc = queue / "plan_done.md"
    archived = queue / "archive" / "plan_done.md"
    archived.parent.mkdir(parents=True)
    archived.write_text("# [完了] done\n", encoding="utf-8")
    bid = "b-mixed"
    _write_log(root, [
        _move(doc.as_posix(), archived.as_posix(), bid),
        {"op": "ref_rewrite", "project": "repo", "src": victim.as_posix(), "dst": None,
         "batch_id": bid, "field": "body", "before": ["INJECTED"], "after": ["hello"],
         "offsets": [0]},
        {"op": "ref_rewrite", "project": "repo", "src": inside.as_posix(), "dst": None,
         "batch_id": bid, "field": "body", "before": ["INJECTED"], "after": [""],
         "offsets": [0]},
    ])

    result = undo_last_batch(config=cfg)

    assert victim.read_text(encoding="utf-8") == "hello world\n"
    assert inside.read_text(encoding="utf-8") == "# [計画] inside\n\nbody\n"
    assert doc.exists()  # 正規の行は戻る
    assert len(result.failed) == 2


def test_state_rewrite_outside_root_is_not_applied(tmp_path: Path) -> None:
    root, _project, queue, outside, cfg = _setup(tmp_path)
    victim = outside / "plan_victim.md"
    original = "# [完了] victim\n"
    victim.write_text(original, encoding="utf-8")
    doc = queue / "plan_done.md"
    archived = queue / "archive" / "plan_done.md"
    archived.parent.mkdir(parents=True)
    archived.write_text("# [完了] done\n", encoding="utf-8")
    bid = "b-state"
    _write_log(root, [
        _move(doc.as_posix(), archived.as_posix(), bid),
        {"op": "state_rewrite", "project": "repo", "src": victim.as_posix(), "dst": None,
         "batch_id": bid, "field": "h1", "before": "計画", "after": "完了"},
    ])

    undo_last_batch(config=cfg)

    assert victim.read_text(encoding="utf-8") == original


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


def test_queue_linked_outside_root_is_still_undone(tmp_path: Path) -> None:
    """queue の実体が root の外（junction / symlink）でも、正規の archive は戻せる。"""
    root = tmp_path / "root"
    project = root / "repo"
    (project / ".git").mkdir(parents=True)
    (project / "docs").mkdir()
    external = tmp_path / "external" / "local"
    external.mkdir(parents=True)
    _directory_link(project / "docs" / "local", external)
    doc = external / "plan_linked.md"
    doc.write_text("---\ndocsweep_state: done\n---\n# [完了] linked\n", encoding="utf-8")
    global_path = tmp_path / "global.yaml"
    # symlink の queue は、利用者が global config で行き先を宣言したときだけ信じる（junction は不要）。
    global_path.write_text(
        f"roots: []\ntrusted_queue_dirs: ['{external.as_posix()}']\n", encoding="utf-8"
    )
    cfg = load_config(explicit_roots=[str(root)], global_path=global_path)

    archived = archive_done(paths=[str(project / "docs" / "local" / "plan_linked.md")], config=cfg)
    assert len(archived.moved) == 1 and not doc.exists()

    result = undo_last_batch(config=cfg)

    assert result.failed == []
    assert doc.exists()


def test_planted_batch_does_not_block_the_users_own_undo(tmp_path: Path) -> None:
    root, _project, queue, outside, cfg = _setup(tmp_path)
    doc = queue / "plan_real.md"
    doc.write_text("---\ndocsweep_state: done\n---\n# [完了] real\n", encoding="utf-8")
    archived = archive_done(paths=[str(doc)], config=cfg)
    assert len(archived.moved) == 1 and not doc.exists()
    payload = Path(archived.moved[0].dst)
    _write_log(root, [_move((outside / "plan_x.md").as_posix(), payload.as_posix())],
               append=True)

    result = undo_last_batch(config=cfg)

    assert doc.exists()
    assert not (outside / "plan_x.md").exists()
    assert result.batch_id not in (None, "b-planted")
    assert result.failed == []
