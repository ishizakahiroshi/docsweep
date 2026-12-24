"""archive した文書が手で消されていても、undo がその手前で止まり続けないこと。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from docsweep.cli import main
from docsweep.config import load_config
from docsweep.services import archive as archive_service
from docsweep.services.archive import undo_last_batch


def _done(queue: Path, name: str) -> Path:
    path = queue / f"plan_{name}.md"
    path.write_text(
        f"---\ntype: plan\ndocsweep_state: done\n---\n# [完了] {name}\n", encoding="utf-8", newline="\n"
    )
    return path


@pytest.fixture
def swept(tmp_path: Path) -> tuple[Path, Path, list[str]]:
    """old を sweep したあとに new1 / new2 を sweep した状態。"""
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    queue = root / "docs/local"
    queue.mkdir(parents=True)
    argv = ["--root", str(root)]
    _done(queue, "old")
    assert main(["sweep", *argv]) == 0
    _done(queue, "new1")
    _done(queue, "new2")
    assert main(["sweep", *argv]) == 0
    return root, queue, argv


def _live(queue: Path) -> list[str]:
    return sorted(p.name for p in queue.glob("*.md"))


def test_deleted_batch_is_reported_and_the_previous_one_is_restored(swept, capsys) -> None:
    root, queue, argv = swept
    for name in ("new1", "new2"):
        (queue / f"archive/plan_{name}.md").unlink()
    capsys.readouterr()
    assert main(["undo", *argv]) == 0
    out = capsys.readouterr().out
    assert _live(queue) == ["plan_old.md"]
    assert "plan_new1.md" in out and "plan_new2.md" in out
    # もう戻せる物が無いときは、飛ばした物を出して 1 で終わる。
    assert main(["undo", *argv, "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["batch_id"] is None and payload["failed"] == []
    assert sorted(Path(item["path"]).name for item in payload["skipped"]) == [
        "plan_new1.md", "plan_new2.md",
    ]


def test_batch_with_something_left_is_restored_before_moving_on(swept, capsys) -> None:
    _root, queue, argv = swept
    (queue / "archive/plan_new1.md").unlink()
    assert main(["undo", *argv]) == 0
    assert _live(queue) == ["plan_new2.md"]  # 残っている分を先に戻す
    assert main(["undo", *argv]) == 0
    assert _live(queue) == ["plan_new2.md", "plan_old.md"]


def test_document_put_back_later_can_still_be_restored(swept) -> None:
    """飛ばしたことは記録しない。ごみ箱から戻したら、次の undo で元の場所へ戻る。"""
    _root, queue, argv = swept
    kept = {}
    for name in ("new1", "new2"):
        path = queue / f"archive/plan_{name}.md"
        kept[path] = path.read_bytes()
        path.unlink()
    assert main(["undo", *argv]) == 0
    for path, data in kept.items():
        path.write_bytes(data)
    assert main(["undo", *argv]) == 0
    assert _live(queue) == ["plan_new1.md", "plan_new2.md", "plan_old.md"]


def test_occupied_destination_still_stops(swept) -> None:
    """元の場所に別の文書があるだけのときは、利用者が片付ければ戻せるので飛ばさない。"""
    _root, queue, argv = swept
    for name in ("new1", "new2"):
        _done(queue, name)
    assert main(["undo", *argv]) == 1
    assert _live(queue) == ["plan_new1.md", "plan_new2.md"]


def test_unreadable_archive_is_not_taken_as_deleted(swept, monkeypatch) -> None:
    """archive のあるドライブが外れている間は、消されたとは言えないので飛ばさない。"""
    root, queue, _argv = swept
    for name in ("new1", "new2"):
        (queue / f"archive/plan_{name}.md").unlink()
    monkeypatch.setattr(archive_service, "_is_deleted", lambda _path: False)
    result = undo_last_batch(config=load_config(explicit_roots=[str(root)]))
    assert result.skipped == [] and len(result.failed) == 2
    assert _live(queue) == []


def test_web_undo_returns_the_skipped_documents(swept) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from docsweep.server.app import create_app

    root, queue, _argv = swept
    for name in ("new1", "new2"):
        (queue / f"archive/plan_{name}.md").unlink()
    app = create_app(load_config(explicit_roots=[str(root)]), token="t")
    client = TestClient(app, base_url="http://127.0.0.1")
    body = client.post("/api/cards/undo", headers={"X-Docsweep-Token": "t"}, data={"token": "t"}).json()
    assert len(body["restored"]) == 1
    assert sorted(Path(item["path"]).name for item in body["skipped"]) == ["plan_new1.md", "plan_new2.md"]
