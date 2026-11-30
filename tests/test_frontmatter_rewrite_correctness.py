"""frontmatter と H1 の書き換えの正しさ（字下げ 0 の行だけを書き換える・BOM・状態ラベルの末尾一致・
設定のコメント保持）の回帰。値はすべて合成値。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
import yaml

from docsweep.config import load_config
from docsweep.detect import detect_status
from docsweep.engine import relabel_file
from docsweep.migrate import apply_migration
from docsweep.okf import is_okf_lifecycle_status
from docsweep.services.frontmatter import (
    FrontmatterValidationError,
    _replace_or_insert,
    read_frontmatter,
    update_frontmatter_field,
)
from docsweep.services.status import _current_h1, revert_state_rewrite, update_status
from docsweep.states import StateModel
from docsweep.workspace_migration import _config_after_text


def _cfg(root: Path):
    return load_config(explicit_roots=[str(root)], global_path=root / "no-global.yaml")


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


# ---- U3-B2: 入れ子・ブロック文字列の中の同名キーを書き換えない -------------------------


def test_due_update_skips_nested_due_and_sets_top_level(tmp_path: Path):
    path = _write(
        tmp_path / "proj" / "plan_a.md",
        "---\n"
        "type: plan\n"
        "milestones:\n"
        "  - name: beta\n"
        "    due: 2026-12-01\n"
        "docsweep_state: in-progress\n"
        "---\n"
        "# [実行中] a\n",
    )

    update_frontmatter_field(path, "due", "2027-01-15")
    data = read_frontmatter(path)

    assert data["due"] == date(2027, 1, 15)
    assert data["milestones"] == [{"name": "beta", "due": date(2026, 12, 1)}]


def test_due_update_skips_line_inside_block_scalar(tmp_path: Path):
    path = _write(
        tmp_path / "proj" / "plan_a.md",
        "---\n"
        "type: plan\n"
        "notes: |\n"
        "  due: 2026-12-01\n"
        "due: 2026-11-01\n"
        "---\n"
        "# [実行中] a\n",
    )

    update_frontmatter_field(path, "due", "2027-01-15")
    data = read_frontmatter(path)

    assert data["due"] == date(2027, 1, 15)
    assert data["notes"] == "due: 2026-12-01\n"


def test_legacy_status_update_skips_nested_status(tmp_path: Path):
    proj = tmp_path / "proj"
    path = _write(
        proj / "plan_a.md",
        "---\n"
        "type: plan\n"
        "review:\n"
        "  status: approved\n"
        "status: in-progress\n"
        "---\n"
        "# [実行中] a\n",
    )

    result = update_status(path, "pending", project_root=proj, config=_cfg(tmp_path), file_type="plan")
    data = read_frontmatter(path)

    assert result.frontmatter_field == "status"
    assert result.old_frontmatter_value == "in-progress"
    assert data["status"] == "pending"
    assert data["review"] == {"status": "approved"}


def test_rewrite_refuses_when_top_level_value_does_not_change():
    # 文書全体が字下げされた mapping は、字下げ 0 の行を足すと YAML として壊れる。
    # 壊れた frontmatter を書かずに止める。
    text = "---\n  type: plan\n  due: 2026-12-01\n---\n# [計画] a\n"
    with pytest.raises(FrontmatterValidationError):
        _replace_or_insert(text, "due", "due: 2027-01-15")


# ---- U2-B4: migrate-frontmatter の旧 status の置き換え ---------------------------------


def test_migrate_replaces_top_level_legacy_status_not_nested(tmp_path: Path):
    root = tmp_path / "root"
    path = _write(
        root / "proj" / "plan_a.md",
        "---\n"
        "type: plan\n"
        "review:\n"
        "  status: approved\n"
        "status: in-progress\n"
        "---\n"
        "# [実行中] a\n",
    )

    result = apply_migration(_cfg(root), today="2026-11-29")
    data = read_frontmatter(path)

    assert path.resolve().as_posix() in result.applied
    assert is_okf_lifecycle_status(data["status"])
    assert data["review"] == {"status": "approved"}


# ---- U2-B5: release tracking の移行で .docsweep.yaml のコメントを消さない ----------------


def test_release_tracking_config_keeps_comments(tmp_path: Path):
    path = tmp_path / ".docsweep.yaml"
    original = (
        "# project settings (synthetic)\n"
        "lang: ja\n"
        "# where finished docs go\n"
        "archive_dir: docs/local/archive  # keep this comment\n"
        "release_tracking:\n"
        "  # explain the mode\n"
        "  mode: manual\n"
        "  tag_pattern: semver\n"
    )
    path.write_bytes(original.encode("utf-8"))
    action = {
        "archive_partition": "release",
        "archive_dir": "docs/local/archive",
        "release_tracking": {
            "mode": "enabled",
            "tag_pattern": "semver",
            "archive_group_by": "minor",
        },
    }

    after = _config_after_text(path, action)
    data = yaml.safe_load(after)

    assert data["lang"] == "ja"
    assert data["archive_dir"] == "docs/local/archive"
    assert data["archive_partition"] == "release"
    assert data["release_tracking"] == {
        "mode": "enabled",
        "tag_pattern": "semver",
        "archive_group_by": "minor",
    }
    assert "# project settings (synthetic)" in after
    assert "# where finished docs go" in after
    assert "# keep this comment" in after
    assert "  # explain the mode" in after


def test_release_tracking_config_keeps_crlf(tmp_path: Path):
    path = tmp_path / ".docsweep.yaml"
    path.write_bytes(b"# synthetic\r\nlang: en\r\n")
    action = {
        "archive_partition": "release",
        "release_tracking": {"mode": "enabled", "tag_pattern": "semver"},
    }

    after = _config_after_text(path, action)

    assert "# synthetic" in after
    assert "\n" not in after.replace("\r\n", "")
    assert yaml.safe_load(after) == {
        "lang": "en",
        "release_tracking": {"mode": "enabled", "tag_pattern": "semver"},
        "archive_partition": "release",
    }


# ---- U3-B1: 否定・部分完了のラベルを done と読まない --------------------------------------


@pytest.mark.parametrize(
    "token",
    ["Not Done", "Partially done", "Almost done", "Half-done", "未 完了", "not done"],
)
def test_negated_or_partial_labels_are_not_states(token: str):
    sm = StateModel()
    assert sm.match(token) is None
    assert sm.label_lang(token) is None


def test_negated_h1_is_not_archivable():
    d = detect_status(text="# [Not Done] Migration\n", filename="plan_x.md", sm=StateModel())
    assert d.state_key is None
    assert d.parse_error is True


def test_negated_frontmatter_state_is_not_done():
    d = detect_status(
        text="---\ndocsweep_state: not done\n---\n# x\n", filename="plan_x.md", sm=StateModel()
    )
    assert d.state_key != "done"


@pytest.mark.parametrize(
    ("token", "key"),
    [
        ("v0.1.0 完了", "done"),
        ("draft 計画", "planned"),
        ("v1.2 Done", "done"),
        ("2026-11 完了", "done"),
    ],
)
def test_version_or_draft_prefixed_labels_still_match(token: str, key: str):
    state = StateModel().match(token)
    assert state is not None and state.key == key


# ---- U3-B3: BOM 付き・frontmatter 無しの文書の H1 -------------------------------------


def test_status_update_rewrites_first_h1_of_bom_document(tmp_path: Path):
    proj = tmp_path / "proj"
    path = _write(proj / "plan_a.md", "﻿# [実行中] タイトル\n\n本文\n\n# 参考\n")

    result = update_status(path, "pending", project_root=proj, config=_cfg(tmp_path), file_type="plan")
    data = path.read_bytes().decode("utf-8")

    assert result.old_label == "[実行中]"
    assert data == "﻿# [保留] タイトル\n\n本文\n\n# 参考\n"


def test_relabel_file_rewrites_first_h1_of_bom_document(tmp_path: Path):
    path = _write(tmp_path / "plan_a.md", "﻿# [実行中] タイトル\n\n# 参考\n")

    assert relabel_file(path, "[完了]", _cfg(tmp_path)) is True
    assert path.read_bytes().decode("utf-8") == "﻿# [完了] タイトル\n\n# 参考\n"


def test_current_h1_reads_bom_document():
    assert _current_h1("﻿# [実行中] タイトル\n\n# 参考\n") == ("実行中", "タイトル")


def test_revert_state_rewrite_restores_bom_document_h1(tmp_path: Path):
    path = _write(tmp_path / "plan_a.md", "﻿# [完了] タイトル\n\n# 参考\n")

    revert_state_rewrite({"src": str(path), "field": "h1", "before": "実行中", "after": "完了"})

    assert path.read_bytes().decode("utf-8") == "﻿# [実行中] タイトル\n\n# 参考\n"
