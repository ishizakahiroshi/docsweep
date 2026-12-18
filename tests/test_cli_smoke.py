"""T-06: 全 CLI サブコマンドの ``--help`` smoke（M-14 対応）。

53+ あるサブコマンドが少なくとも「パーサ組み立てに失敗しない」ことを保証する。
実挙動は各機能テスト（test_engine / test_activity 等）に譲る。

サブコマンド一覧は ``build_parser()`` から動的に抽出するので、追加/削除に自動追従する。
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from docsweep.cli import build_parser


def _subcommands() -> list[str]:
    """argparse の subparsers から実際に登録されているサブコマンド名を取り出す。"""
    parser = build_parser()
    sub_action = parser._subparsers._group_actions[0]  # type: ignore[attr-defined]
    return sorted(sub_action.choices.keys())


SUBCOMMANDS = _subcommands()


def test_subcommand_extraction_is_nonempty():
    """extraction 自体が動くこと（0 件回帰の早期検知）。"""
    assert len(SUBCOMMANDS) >= 40, f"サブコマンドが極端に減っている: {SUBCOMMANDS}"


@pytest.mark.parametrize("cmd", SUBCOMMANDS)
def test_cli_subcommand_help_exits_zero(cmd: str):
    """``python -m docsweep <cmd> --help`` が exit 0 で返る。

    パーサ組み立て時の import エラー・decorator ミス等はここで落ちる。
    """
    proc = subprocess.run(
        [sys.executable, "-m", "docsweep", cmd, "--help"],
        capture_output=True,
        timeout=10,
        text=True,
    )
    assert proc.returncode == 0, (
        f"docsweep {cmd} --help が exit {proc.returncode} で失敗。\n"
        f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    # --help は少なくとも usage 行を stdout に出す
    assert "usage" in proc.stdout.lower() or proc.stdout.strip(), (
        f"docsweep {cmd} --help が空 stdout: stderr={proc.stderr}"
    )


def test_cli_root_help_exits_zero():
    """トップレベル ``python -m docsweep --help`` も exit 0。"""
    # 子プロセスの表示言語は OS から決まるので、英語に固定して usage 行を確かめる
    env = {**os.environ, "DOCSWEEP_LANG": "en", "NO_COLOR": "1"}
    proc = subprocess.run(
        [sys.executable, "-m", "docsweep", "--help"],
        capture_output=True,
        timeout=10,
        text=True,
        env=env,
    )
    assert proc.returncode == 0
    assert "usage" in proc.stdout.lower()


@pytest.mark.parametrize("encoding", ["cp1252", "cp932"])
def test_japanese_help_on_a_non_utf8_pipe_does_not_crash(encoding: str):
    """``--help`` は parse_args の中で出るので、表現できない文字で traceback にしない。

    UTF-8 モードでない Python（Windows の 3.14 以前）は、パイプへ OS の文字コードで書く。
    日本語の help を cp1252 へ出すと、直す前は UnicodeEncodeError で exit 1 だった。
    """
    env = {
        **os.environ,
        "DOCSWEEP_LANG": "ja",
        "NO_COLOR": "1",
        "PYTHONIOENCODING": encoding,
        "PYTHONUTF8": "0",
    }
    proc = subprocess.run(
        [sys.executable, "-X", "utf8=0", "-m", "docsweep", "brief", "--help"],
        capture_output=True,
        timeout=10,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr.decode(encoding, errors="replace")
    assert b"Traceback" not in proc.stderr
    assert b"docsweep brief" in proc.stdout
