"""migrate-frontmatter が HTML の文書へ YAML を差し込まないことの固定。"""

from __future__ import annotations

from pathlib import Path

import pytest

from docsweep.cli import main

META = "<!--docsweep-meta\ntype: design\nstatus: planned\n-->\n"


@pytest.mark.parametrize("meta", [META, ""])
@pytest.mark.parametrize("name", ["design_x.html", "mockup_x.html"])
def test_html_is_skipped_and_unchanged(
    tmp_path: Path, name: str, meta: str, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / ".git").mkdir()
    page = tmp_path / "docs/local" / name
    page.parent.mkdir(parents=True)
    page.write_text(f"<!DOCTYPE html>\n{meta}<html><body>x</body></html>\n", encoding="utf-8")
    plan = page.with_name("plan_x.md")
    plan.write_text("# [計画] x\n", encoding="utf-8")
    before = page.read_bytes()
    assert main(["migrate-frontmatter", "--root", str(tmp_path), "--apply"]) == 0
    assert page.read_bytes() == before
    assert plan.read_text(encoding="utf-8").startswith("---\ntype: plan\n")
