"""inject / eject のファイルの扱い。

- プロジェクトの外を指す symlink の CLAUDE.md / AGENTS.md は読まず書かない
- CLAUDE.md と AGENTS.md の片方がもう片方への symlink なら、link を保ったまま実体へ 1 回だけ書く
- 管理ブロックの開始・終了は「行全体がマーカー」の行だけを数え、対にならなければ書き換えない
- eject は CRLF のファイルの改行を保つ

値はすべて合成。symlink を作れない環境では symlink のテストを飛ばす。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from docsweep.inject.blocks import MARK_END, MARK_START


@pytest.fixture
def manifest(tmp_path, monkeypatch):
    mp = tmp_path / "home" / "injected.json"
    monkeypatch.setattr("docsweep.inject.MANIFEST_PATH", mp)
    monkeypatch.setattr("docsweep.inject.GLOBAL_CONFIG_PATH", tmp_path / "home" / "config.yaml")
    return mp


def _symlink(link: Path, target: Path | str) -> None:
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"file symlink unavailable: {exc}")


def _project(tmp_path: Path) -> Path:
    proj = tmp_path / "proj"
    proj.mkdir()
    return proj


# ---- symlink がプロジェクトの外を指す（U6-S2） ----


def test_inject_does_not_read_or_write_through_a_link_to_outside(tmp_path, manifest):
    from docsweep.inject import inject

    proj = _project(tmp_path)
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("SYNTHETIC-OUTSIDE-CONTENT\n", encoding="utf-8")
    _symlink(proj / "CLAUDE.md", outside)

    result = inject(proj, preset="claude-jp")

    assert (proj / "CLAUDE.md").is_symlink()
    assert outside.read_text(encoding="utf-8") == "SYNTHETIC-OUTSIDE-CONTENT\n"
    assert "CLAUDE.md" not in result.written
    assert any("CLAUDE.md" in w for w in result.warnings)


def test_inject_skips_agents_link_to_outside(tmp_path, manifest):
    from docsweep.inject import inject

    proj = _project(tmp_path)
    outside = tmp_path / "outside-agents.md"
    outside.write_text("SYNTHETIC-OUTSIDE-AGENTS\n", encoding="utf-8")
    _symlink(proj / "AGENTS.md", outside)

    result = inject(proj, preset="claude-jp")

    assert (proj / "AGENTS.md").is_symlink()
    assert outside.read_text(encoding="utf-8") == "SYNTHETIC-OUTSIDE-AGENTS\n"
    assert "AGENTS.md" not in result.written
    assert (proj / "CLAUDE.md").is_file()


def test_eject_does_not_copy_a_linked_outside_file_into_the_project(tmp_path, manifest):
    from docsweep.inject import eject

    proj = _project(tmp_path)
    outside = tmp_path / "outside-global.md"
    original = f"SYNTHETIC-OUTSIDE\n\n{MARK_START}\nbody\n{MARK_END}\n"
    outside.write_text(original, encoding="utf-8")
    _symlink(proj / "AGENTS.md", outside)

    result = eject(proj)

    assert (proj / "AGENTS.md").is_symlink()
    assert outside.read_text(encoding="utf-8") == original
    assert "AGENTS.md" not in result.removed
    assert any("AGENTS.md" in w for w in result.warnings)


def _git_config(proj: Path) -> tuple[Path, bytes]:
    git_dir = proj / ".git"
    git_dir.mkdir()
    config = git_dir / "config"
    original = b"[core]\n\trepositoryformatversion = 0\n"
    config.write_bytes(original)
    return config, original


@pytest.mark.parametrize("name", ["CLAUDE.md", "AGENTS.md"])
def test_inject_does_not_write_through_a_link_into_the_git_dir(tmp_path, manifest, name):
    from docsweep.inject import inject

    proj = _project(tmp_path)
    config, original = _git_config(proj)
    _symlink(proj / name, Path(".git") / "config")

    result = inject(proj, preset="claude-jp")

    assert (proj / name).is_symlink()
    assert config.read_bytes() == original
    assert name not in result.written
    assert any(name in w for w in result.warnings)


def test_eject_does_not_touch_a_link_into_the_git_dir(tmp_path, manifest):
    from docsweep.inject import eject

    proj = _project(tmp_path)
    git_dir = proj / ".git"
    git_dir.mkdir()
    target = git_dir / "SYNTHETIC.md"
    original = f"SYNTHETIC\n\n{MARK_START}\nbody\n{MARK_END}\n".encode("utf-8")
    target.write_bytes(original)
    _symlink(proj / "CLAUDE.md", Path(".git") / "SYNTHETIC.md")

    result = eject(proj)

    assert target.read_bytes() == original
    assert "CLAUDE.md" not in result.removed
    assert any("CLAUDE.md" in w for w in result.warnings)


def test_inject_does_not_write_through_a_link_to_a_non_markdown_file(tmp_path, manifest):
    from docsweep.inject import inject

    proj = _project(tmp_path)
    settings = proj / "settings.toml"
    original = b"[tool]\nname = \"synthetic\"\n"
    settings.write_bytes(original)
    _symlink(proj / "CLAUDE.md", "settings.toml")

    result = inject(proj, preset="claude-jp")

    assert settings.read_bytes() == original
    assert "CLAUDE.md" not in result.written
    assert any("CLAUDE.md" in w for w in result.warnings)


def test_inject_still_follows_a_link_to_markdown_in_a_sub_folder(tmp_path, manifest):
    from docsweep.inject import inject

    proj = _project(tmp_path)
    shared = proj / "docs" / "ai"
    shared.mkdir(parents=True)
    (shared / "RULES.md").write_text("# Rules\n\nhand written\n", encoding="utf-8")
    _symlink(proj / "CLAUDE.md", Path("docs") / "ai" / "RULES.md")

    result = inject(proj, preset="claude-jp")

    assert (proj / "CLAUDE.md").is_symlink()
    text = (shared / "RULES.md").read_text(encoding="utf-8")
    assert text.count(MARK_START) == 1
    assert "hand written" in text
    assert "CLAUDE.md" in result.written


# ---- CLAUDE.md と AGENTS.md を symlink で共有（U6-B4） ----


def test_inject_keeps_agents_link_to_claude(tmp_path, manifest):
    from docsweep.inject import inject

    proj = _project(tmp_path)
    (proj / "CLAUDE.md").write_text("# Proj\n\nhand written\n", encoding="utf-8")
    _symlink(proj / "AGENTS.md", "CLAUDE.md")

    result = inject(proj, preset="claude-jp")

    assert (proj / "AGENTS.md").is_symlink()
    text = (proj / "CLAUDE.md").read_text(encoding="utf-8")
    assert text.count(MARK_START) == 1
    assert "hand written" in text
    assert "| 内部状態 |" in text  # 正本のブロック（ポインタで上書きしない）
    assert "CLAUDE.md" in result.written
    assert "AGENTS.md" not in result.written
    assert any("AGENTS.md" in w for w in result.warnings)


def test_inject_and_eject_keep_claude_link_to_agents(tmp_path, manifest):
    from docsweep.inject import eject, inject

    proj = _project(tmp_path)
    (proj / "AGENTS.md").write_text("# Agents\n\nhand written\n", encoding="utf-8")
    _symlink(proj / "CLAUDE.md", "AGENTS.md")

    inject(proj, preset="claude-jp")

    assert (proj / "CLAUDE.md").is_symlink()
    text = (proj / "AGENTS.md").read_text(encoding="utf-8")
    assert text.count(MARK_START) == 1
    assert "| 内部状態 |" in text

    result = eject(proj)

    assert (proj / "CLAUDE.md").is_symlink()
    assert (proj / "AGENTS.md").read_text(encoding="utf-8") == "# Agents\n\nhand written\n"
    assert not [w for w in result.warnings if "手編集" in w or "hand" in w.lower()]


# ---- 行全体のマーカーだけを数える（U6-B6） ----


def _real_block(body: str = "old body") -> str:
    return f"{MARK_START}\n{body}\n{MARK_END}\n"


def test_inline_marker_text_does_not_swallow_user_text_on_inject(tmp_path, manifest):
    from docsweep.inject import inject

    proj = _project(tmp_path)
    (proj / "CLAUDE.md").write_text(
        "# Proj\n\n"
        f"docsweep は `{MARK_START}` の中を書き換える。\n\n"
        "## 自分の節\n\nKEEP-THIS-USER-TEXT\n\n"
        + _real_block(),
        encoding="utf-8",
    )

    inject(proj, preset="claude-jp")

    text = (proj / "CLAUDE.md").read_text(encoding="utf-8")
    assert "KEEP-THIS-USER-TEXT" in text
    assert f"`{MARK_START}`" in text
    assert "old body" not in text


def test_inline_marker_text_does_not_swallow_user_text_on_eject(tmp_path, manifest):
    from docsweep.inject import eject

    proj = _project(tmp_path)
    (proj / "CLAUDE.md").write_text(
        "# Proj\n\n"
        f"docsweep は `{MARK_START}` の中を書き換える。\n\n"
        "## 自分の節\n\nKEEP-THIS-USER-TEXT\n\n"
        + _real_block(),
        encoding="utf-8",
    )

    eject(proj)

    text = (proj / "CLAUDE.md").read_text(encoding="utf-8")
    assert "KEEP-THIS-USER-TEXT" in text
    assert MARK_END not in text


@pytest.mark.parametrize("op", ["inject", "eject"])
def test_unpaired_start_line_stops_without_rewriting(tmp_path, manifest, op):
    from docsweep import inject as I

    proj = _project(tmp_path)
    original = (
        "# Proj\n\n"
        f"{MARK_START}\n\n"
        "## 自分の節\n\nKEEP-THIS-USER-TEXT\n\n"
        + _real_block()
    ).encode("utf-8")
    (proj / "CLAUDE.md").write_bytes(original)

    result = I.inject(proj, preset="claude-jp") if op == "inject" else I.eject(proj)

    assert (proj / "CLAUDE.md").read_bytes() == original
    assert any("CLAUDE.md" in w for w in result.warnings)


_BOM = "﻿".encode("utf-8")


def test_inject_is_idempotent_when_the_file_starts_with_a_bom(tmp_path, manifest):
    from docsweep.inject import inject

    proj = _project(tmp_path)
    inject(proj, preset="claude-jp")
    path = proj / "CLAUDE.md"
    with_bom = _BOM + path.read_bytes()
    assert with_bom[len(_BOM):].startswith(MARK_START.encode("utf-8"))
    path.write_bytes(with_bom)

    result = inject(proj, preset="claude-jp")

    assert path.read_bytes() == with_bom
    assert "CLAUDE.md" in result.skipped
    assert "CLAUDE.md" not in result.written
    assert not [w for w in result.warnings if "CLAUDE.md" in w]


def test_inject_replaces_an_old_block_at_the_start_of_a_bom_file(tmp_path, manifest):
    from docsweep.inject import inject

    proj = _project(tmp_path)
    path = proj / "CLAUDE.md"
    path.write_bytes(_BOM + (_real_block() + "\n## 自分の節\n\nKEEP-THIS-USER-TEXT\n").encode("utf-8"))

    result = inject(proj, preset="claude-jp")

    data = path.read_bytes()
    assert data.startswith(_BOM + MARK_START.encode("utf-8"))
    text = data.decode("utf-8")
    assert text.count(MARK_START) == 1
    assert "old body" not in text
    assert "KEEP-THIS-USER-TEXT" in text
    assert "CLAUDE.md" in result.written


def test_eject_removes_a_block_at_the_start_of_a_bom_file(tmp_path, manifest):
    from docsweep.inject import eject

    proj = _project(tmp_path)
    path = proj / "CLAUDE.md"
    path.write_bytes(_BOM + (_real_block() + "\n# Proj\n\nKEEP-THIS-USER-TEXT\n").encode("utf-8"))

    result = eject(proj)

    assert path.read_bytes() == _BOM + "# Proj\n\nKEEP-THIS-USER-TEXT\n".encode("utf-8")
    assert "CLAUDE.md" in result.removed
    assert not [w for w in result.warnings if "CLAUDE.md" in w]


# ---- eject が改行を保つ（U6-B7） ----


def test_eject_keeps_crlf_line_endings(tmp_path, manifest):
    from docsweep.inject import eject, inject

    proj = _project(tmp_path)
    user = b"# Proj\r\n\r\nhand written\r\n"
    (proj / "CLAUDE.md").write_bytes(user)

    inject(proj, preset="claude-jp")
    assert b"\r\n" + MARK_START.encode() in (proj / "CLAUDE.md").read_bytes()

    result = eject(proj)

    assert (proj / "CLAUDE.md").read_bytes() == user
    # 前回のハッシュと同じブロックなので、手編集の退避は出ない
    assert not list((manifest.parent / "inject-backups").glob("*.bak"))
    assert "CLAUDE.md" in result.removed
