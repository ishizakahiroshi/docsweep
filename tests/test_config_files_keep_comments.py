"""設定ファイルの 1 項目を書く操作が、利用者のコメントとほかの行を残すことの固定。"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from docsweep import config as config_module
from docsweep.cli import main
from docsweep.cli.commands.write import _persist_release_tracking_choice
from docsweep.config import get_user_setting, set_user_setting

GLOBAL = """# 自分のメモ
roots:  # 見る範囲
- /srv/dev

user:
  # 名前のメモ
  email: a@example.com  # 連絡先
lang: ja
"""


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_config_user_name_changes_only_its_own_line(tmp_path: Path, newline: str) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(GLOBAL, encoding="utf-8", newline=newline)
    set_user_setting("user.name", "tester", global_path=path)
    expected = GLOBAL.replace("# 連絡先\n", "# 連絡先\n  name: tester\n")
    assert path.read_bytes().decode("utf-8") == expected.replace("\n", newline)
    set_user_setting("user.name", "other", global_path=path)
    assert get_user_setting("user.name", global_path=path) == "other"
    set_user_setting("user.name", None, global_path=path)
    assert path.read_bytes().decode("utf-8") == GLOBAL.replace("\n", newline)


def test_config_user_section_is_added_and_removed(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("# メモ\nroots:\n- /srv/dev", encoding="utf-8")
    set_user_setting("user.name", "tester", global_path=path)
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# メモ\nroots:\n- /srv/dev\n")
    assert yaml.safe_load(text)["user"] == {"name": "tester"}
    set_user_setting("user.name", None, global_path=path)
    assert path.read_text(encoding="utf-8") == "# メモ\nroots:\n- /srv/dev\n"


def test_config_user_name_on_an_inline_mapping(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("# メモ\nuser: {email: a@example.com}\n", encoding="utf-8")
    set_user_setting("user.name", "tester", global_path=path)
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# メモ\n")
    assert yaml.safe_load(text) == {"user": {"email": "a@example.com", "name": "tester"}}


@pytest.mark.parametrize("mode", ["disabled", "enabled"])
def test_first_release_question_keeps_project_comments(tmp_path: Path, mode: str) -> None:
    path = tmp_path / ".docsweep.yaml"
    original = "# 大事なメモ\nwork_dir: docs/local  # queue\n"
    path.write_text(original, encoding="utf-8", newline="\n")
    extra = {"default_target": "v1.2.0", "archive_dir": "docs/local/archive"}
    _persist_release_tracking_choice(tmp_path, mode=mode, **(extra if mode == "enabled" else {}))
    text = path.read_text(encoding="utf-8")
    assert text.startswith(original)
    assert yaml.safe_load(text)["release_tracking"]["mode"] == mode


def test_unknown_profile_is_one_line_and_exit_code_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("roots: []\n", encoding="utf-8")
    monkeypatch.setattr(config_module, "GLOBAL_CONFIG_PATH", path)
    assert main(["triage", "--profile", "nosuch"]) == 2
    assert "nosuch" in capsys.readouterr().err


def test_broken_config_is_reported_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("profiles:\n  a:\n    - x\n  - y\n", encoding="utf-8")
    monkeypatch.setattr(config_module, "GLOBAL_CONFIG_PATH", path)
    assert main(["triage"]) == 2
    assert "config.yaml" in capsys.readouterr().err


def test_config_user_name_writes_through_a_symlinked_config(tmp_path: Path) -> None:
    """設定ファイルを別の場所の実体への symlink にしていても、link を残して実体を書き換える。"""
    real = tmp_path / "dotfiles" / "config.yaml"
    real.parent.mkdir()
    real.write_text(GLOBAL, encoding="utf-8", newline="\n")
    link = tmp_path / "home" / "config.yaml"
    link.parent.mkdir()
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("symlink を作れない環境")
    assert set_user_setting("user.name", "tester", global_path=link) == link
    assert link.is_symlink()
    assert real.read_text(encoding="utf-8") == GLOBAL.replace(
        "# 連絡先\n", "# 連絡先\n  name: tester\n"
    )
