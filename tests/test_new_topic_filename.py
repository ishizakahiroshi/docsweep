"""topic に、ファイル名に使えない文字があっても、中身のある .md が 1 つできることの固定。

Windows（NTFS）では ``plan_fix: x.md`` への書き込みが失敗せず、``plan_fix`` という 0 バイトの
ファイルの隠れた別ストリームへ本文が入る。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from docsweep.templates_gen import new_doc


@pytest.mark.parametrize(
    ("topic", "name"),
    [
        ("fix: login error", "plan_fix-login-error.md"),
        ('a<b>c"d|e?f*g', "plan_a-b-c-d-e-f-g.md"),
        ("what is this?", "plan_what-is-this.md"),
        ("a\nb\tc", "plan_a-b-c.md"),
        ("::", "plan_untitled.md"),
        ("ログイン 修正", "plan_ログイン-修正.md"),
    ],
)
def test_topic_becomes_one_readable_md(tmp_path: Path, topic: str, name: str) -> None:
    project = tmp_path / "app"
    (project / ".git").mkdir(parents=True)
    doc = new_doc("plan", topic, project_dir=project)
    files = [p for p in project.rglob("*") if p.is_file()]
    assert [p.name for p in files] == [name]
    assert doc.path == files[0]
    assert files[0].read_text(encoding="utf-8").startswith("---\n")


def test_title_keeps_the_original_characters(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    doc = new_doc("plan", "fix: login error", project_dir=tmp_path)
    assert "fix: login error" in doc.path.read_text(encoding="utf-8")
