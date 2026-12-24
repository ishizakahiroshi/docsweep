"""移送が途中で失敗しても、文書が二重にならず、記録の無い変更が残らないことの固定。"""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path

import pytest

from docsweep import archive
from docsweep.cli import main


def _doc(path: Path, state: str = "done", label: str = "完了") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntype: plan\nstatus: draft\ndocsweep_state: {state}\n---\n# [{label}] t\n",
        encoding="utf-8",
        newline="\n",
    )
    return path


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "app"
    (root / ".git").mkdir(parents=True)
    return root


def _plans(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("plan_*.md"))


def test_read_only_document_moves_once(project: Path) -> None:
    src = _doc(project / "docs/local/plan_x.md")
    os.chmod(src, stat.S_IREAD)
    try:
        for _ in range(3):
            assert main(["sweep", "--root", str(project)]) == 0
        assert _plans(project) == ["docs/local/archive/plan_x.md"]
    finally:
        for path in project.rglob("plan_*.md"):
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)


def test_failed_cross_volume_move_leaves_no_copy(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """別ボリュームへの写しのあと元を消せないとき、読み取り専用の写しも片付ける。"""
    src = _doc(project / "docs/local/plan_x.md")
    real_replace = os.replace

    def _cross_volume(a, b):
        if Path(a).name == "plan_x.md":
            raise OSError(errno.EXDEV, "cross-device")
        return real_replace(a, b)

    def _copy_then_fail(a, b):
        Path(b).write_bytes(Path(a).read_bytes())
        os.chmod(b, stat.S_IREAD)
        raise PermissionError(errno.EACCES, "source is read-only")

    monkeypatch.setattr(archive.os, "replace", _cross_volume)
    monkeypatch.setattr(archive.shutil, "move", _copy_then_fail)
    assert main(["sweep", "--root", str(project)]) != 0
    assert _plans(project) == ["docs/local/plan_x.md"]
    assert src.read_text(encoding="utf-8").startswith("---\n")


def test_move_does_not_happen_when_the_log_lock_is_unavailable(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _doc(project / "docs/local/plan_x.md")
    (project / ".docsweep/moves.lock").mkdir(parents=True)  # 開けない lock
    assert main(["sweep", "--root", str(project)]) != 0
    assert _plans(project) == ["docs/local/plan_x.md"]


@pytest.mark.parametrize("command", ["promote", "apply"])
def test_label_is_put_back_when_the_move_fails(project: Path, command: str) -> None:
    doc = _doc(project / "docs/local/plan_x.md", "watching", "様子見")
    before = doc.read_bytes()
    (project / "docs/local/archive").write_text("a file, not a folder", encoding="utf-8")
    args = ["--root", str(project)]
    if command == "apply":
        args += ["--path", str(doc), "--action", "promote"]
    assert main([command, *args]) != 0
    assert doc.read_bytes() == before
