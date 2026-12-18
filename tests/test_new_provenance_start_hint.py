"""``docsweep new`` が plan を作った直後に、C1 を始める前に打つ ``provenance start`` の 1 行を出す。

計画を作ってすぐ start を打たずに実装へ進み、commit の後で start を打つと、終わりの確かめが
「start より前の commit」で止まる。作った直後の出力に、そのまま貼れる 1 行を置く。
"""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest

from docsweep.cli import main

MODEL_ENVS = ("DOCSWEEP_AI_MODEL_ID", "DOCSWEEP_AI_MODEL_DISPLAY", "DOCSWEEP_AI_MODEL_SOURCE")


@pytest.fixture(autouse=True)
def _no_model_env(monkeypatch):
    for name in MODEL_ENVS:
        monkeypatch.delenv(name, raising=False)


def _project(tmp_path: Path, *, provenance: bool = True) -> tuple[Path, Path]:
    global_path = tmp_path / "home" / "config.yaml"
    global_path.parent.mkdir(parents=True)
    global_path.write_text(
        "provenance:\n"
        f"  enabled: {'true' if provenance else 'false'}\n"
        "  manager: docsweep\n"
        "  ledger: provenance/ai-executions.csv\n"
        "  actor_key: synthetic\n",
        encoding="utf-8",
    )
    project = tmp_path / "repo"
    project.mkdir(parents=True)
    (project / ".git").mkdir()
    (project / ".docsweep.yaml").write_text("release_tracking:\n  mode: disabled\n", encoding="utf-8")
    return project, global_path


def _hint_command(out: str) -> list[str]:
    lines = out.splitlines()
    starts = [i for i, line in enumerate(lines) if "provenance start" in line]
    assert len(starts) == 1, out
    return shlex.split(lines[starts[0]].strip())


def test_plan_prints_start_command_with_the_given_ai_values(tmp_path: Path, capsys) -> None:
    project, global_path = _project(tmp_path)

    rc = main([
        "new", "plan", "hint-topic", "--no-due",
        "--project-dir", str(project), "--config", str(global_path),
        "--ai-agent", "synthetic-agent", "--ai-runtime", "synthetic-runtime",
        "--ai-model-id", "model-x", "--ai-model-display", "Model X", "--ai-model-source", "runtime",
    ])

    assert rc == 0
    argv = _hint_command(capsys.readouterr().out)
    assert argv[:3] == ["docsweep", "provenance", "start"]
    assert argv[argv.index("--path") + 1] == "docs/local/plan_hint-topic.md"
    assert argv[argv.index("--context") + 1] == "C1"
    assert argv[argv.index("--agent") + 1] == "synthetic-agent"
    assert argv[argv.index("--model-display") + 1] == "Model X"  # 空白を含む値も 1 つの引数のまま
    assert argv[argv.index("--model-source") + 1] == "runtime"
    assert "--provider" not in argv  # 渡していない値（unknown）は付けない


def test_printed_command_actually_starts_the_record(tmp_path: Path, capsys) -> None:
    project, global_path = _project(tmp_path)
    assert main([
        "new", "plan", "runnable", "--no-due",
        "--project-dir", str(project), "--config", str(global_path), "--ai-agent", "synthetic-agent",
    ]) == 0
    argv = _hint_command(capsys.readouterr().out)

    rc = main(argv[1:] + ["--config", str(global_path), "--json"])

    assert rc == 0
    assert '"status": "started"' in capsys.readouterr().out


def test_no_hint_for_bugfix_or_without_provenance(tmp_path: Path, capsys) -> None:
    project, global_path = _project(tmp_path)
    assert main(["new", "bugfix", "a-bug", "--project-dir", str(project), "--config", str(global_path)]) == 0
    assert "provenance start" not in capsys.readouterr().out

    off_project, off_global = _project(tmp_path / "off", provenance=False)
    assert main(["new", "plan", "no-ledger", "--no-due", "--project-dir", str(off_project), "--config", str(off_global)]) == 0
    assert "provenance start" not in capsys.readouterr().out


def test_split_prints_the_first_child_as_the_example(tmp_path: Path, capsys) -> None:
    project, global_path = _project(tmp_path)

    rc = main([
        "new", "plan", "parent-topic", "--no-due", "--split", "2",
        "--project-dir", str(project), "--config", str(global_path),
    ])

    assert rc == 0
    argv = _hint_command(capsys.readouterr().out)
    assert argv[argv.index("--path") + 1].startswith("docs/local/plan_parent-topic_c1")
