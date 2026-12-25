"""frontmatter の中の ``# コメント`` を見出しと読まないことの固定。"""

from __future__ import annotations

from pathlib import Path

import pytest

from docsweep.cli import main
from docsweep.config import load_config
from docsweep.detect import find_h1
from docsweep.engine import relabel_file, run_scan
from docsweep.services.archive import undo_last_batch
from docsweep.services.content import update_content


def _write(root: Path, text: str, *, newline: str = "\n") -> Path:
    (root / ".git").mkdir(exist_ok=True)
    path = root / "docs/local/plan_x.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline=newline)
    return path


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("bom", ["", "\ufeff"])
def test_relabel_changes_the_heading_not_the_comment(
    tmp_path: Path, newline: str, bom: str
) -> None:
    path = _write(
        tmp_path,
        bom + "---\n# メモ: コメント\ntype: plan\ndocsweep_state: watching\n---\n# [様子見] 題名\n",
        newline=newline,
    )
    args = ["apply", "--root", str(tmp_path), "--path", str(path)]
    assert main([*args, "--action", "relabel", "--to", "in-progress"]) == 0
    assert path.read_bytes().decode("utf-8").replace("\r\n", "\n") == (
        bom + "---\n# メモ: コメント\ntype: plan\ndocsweep_state: in-progress\n---\n"
        "# [実行中] 題名\n"
    )


def test_heading_only_state_is_read_and_swept_and_undone(tmp_path: Path) -> None:
    path = _write(tmp_path, "---\n# メモ\ntype: plan\nstatus: draft\n---\n# [様子見] 題名\n")
    original = path.read_bytes()
    config = load_config(explicit_roots=[str(tmp_path)])
    [doc] = run_scan(config).docs
    assert (doc.record.state, doc.record.title) == ("watching", "題名")
    assert main(["promote", "--root", str(tmp_path)]) == 0
    moved = tmp_path / "docs/local/archive/plan_x.md"
    assert "# [完了] 題名" in moved.read_text(encoding="utf-8")
    undo_last_batch(config=config)
    assert path.read_bytes() == original


def test_comment_deep_inside_a_long_frontmatter(tmp_path: Path) -> None:
    long = "\n".join(f"k{i}: {'v' * 40}" for i in range(300))
    path = _write(tmp_path, f"---\n{long}\n# メモ\n---\n# [完了] 題名\n")
    assert relabel_file(path, "[計画]", load_config(explicit_roots=[str(tmp_path)]))
    text = path.read_text(encoding="utf-8")
    assert "\n# メモ\n---\n# [計画] 題名\n" in text


def test_missing_heading_is_reported_even_with_a_comment(tmp_path: Path) -> None:
    path = _write(tmp_path, "# [計画] x\n")
    result = update_content(path, "---\n# メモ\ntype: plan\n---\n本文だけ\n")
    assert result.warnings


def test_rule_lines_around_a_heading_are_not_frontmatter() -> None:
    match = find_h1("---\n# [完了] 題名\n---\n本文\n")
    assert match is not None and match.group(1) == "[完了] 題名"
