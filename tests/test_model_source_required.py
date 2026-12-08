"""モデルの ID か表示名を渡したのに出どころ（model_source）が無いとき、黙って捨てずに止める。

出どころが ``unavailable`` だと ``AIMetadata.resolve`` は ID と表示名を ``unknown`` に戻す。
``docsweep new --ai-model-id <id>`` のように出どころを付け忘れると、渡した値が警告だけで
捨てられ、作成 AI の記録が ``unknown`` のまま残っていた。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from docsweep.cli import main
from docsweep.provenance import AIMetadata, ProvenanceError
from docsweep.services.frontmatter import read_frontmatter

MODEL_ENVS = ("DOCSWEEP_AI_MODEL_ID", "DOCSWEEP_AI_MODEL_DISPLAY", "DOCSWEEP_AI_MODEL_SOURCE")


class _TTY:
    def isatty(self) -> bool:
        return True


@pytest.fixture(autouse=True)
def _no_model_env(monkeypatch):
    for name in MODEL_ENVS:
        monkeypatch.delenv(name, raising=False)


def _project(tmp_path: Path) -> tuple[Path, Path]:
    global_path = tmp_path / "home" / "config.yaml"
    global_path.parent.mkdir()
    global_path.write_text(
        "provenance:\n"
        "  enabled: true\n"
        "  manager: docsweep\n"
        "  ledger: provenance/ai-executions.csv\n"
        "  actor_key: synthetic\n",
        encoding="utf-8",
    )
    project = tmp_path / "repo"
    project.mkdir()
    (project / ".git").mkdir()
    (project / ".docsweep.yaml").write_text("release_tracking:\n  mode: disabled\n", encoding="utf-8")
    return project, global_path


def test_resolve_stops_when_a_model_value_has_no_source() -> None:
    with pytest.raises(ProvenanceError, match="model_id"):
        AIMetadata.resolve(model_id="model-x", model_display="Model X")
    with pytest.raises(ProvenanceError, match="model_display"):
        AIMetadata.resolve(model_display="Model X", model_source="unavailable")


def test_resolve_stops_for_an_environment_model_without_source(monkeypatch) -> None:
    monkeypatch.setenv("DOCSWEEP_AI_MODEL_ID", "model-x")
    with pytest.raises(ProvenanceError, match="model_id"):
        AIMetadata.resolve()
    monkeypatch.setenv("DOCSWEEP_AI_MODEL_SOURCE", "runtime")
    assert AIMetadata.resolve().model_id == "model-x"


def test_resolve_keeps_recording_unknown_when_nothing_is_given() -> None:
    metadata = AIMetadata.resolve(agent="synthetic-agent")
    assert (metadata.model_id, metadata.model_display, metadata.model_source) == (
        "unknown",
        "unknown",
        "unavailable",
    )
    explicit = AIMetadata.resolve(model_id="unknown", model_display="unknown", model_source="unavailable")
    assert explicit.model_id == "unknown"


def test_new_stops_before_writing_anything(tmp_path: Path, monkeypatch, capsys) -> None:
    project, global_path = _project(tmp_path)
    (project / ".docsweep.yaml").unlink()
    # 最初の実行の対話（release tracking の設定）より前に止まり、設定も md も書かない
    monkeypatch.setattr(sys, "stdin", _TTY())
    monkeypatch.setattr("builtins.input", lambda _prompt: pytest.fail("prompted before the check"))

    rc = main([
        "new", "plan", "no-source", "--no-due",
        "--project-dir", str(project), "--config", str(global_path),
        "--ai-model-id", "model-x", "--ai-model-display", "Model X",
    ])

    err = capsys.readouterr().err
    assert rc == 2
    assert "--ai-model-source" in err
    assert not (project / ".docsweep.yaml").exists()
    assert not list(project.rglob("plan_no-source*.md"))


def test_new_records_the_model_when_the_source_is_given(tmp_path: Path, capsys) -> None:
    project, global_path = _project(tmp_path)

    rc = main([
        "new", "plan", "with-source", "--no-due",
        "--project-dir", str(project), "--config", str(global_path),
        "--ai-agent", "synthetic-agent",
        "--ai-model-id", "model-x", "--ai-model-display", "Model X", "--ai-model-source", "runtime",
    ])

    capsys.readouterr()
    assert rc == 0
    doc = project / "docs" / "local" / "plan_with-source.md"
    meta = read_frontmatter(doc) or {}
    assert meta["ai_author_model_id"] == "model-x"
    assert meta["ai_author_model_display"] == "Model X"
    assert meta["ai_author_model_source"] == "runtime"


def test_provenance_start_stops_without_the_source(tmp_path: Path, capsys) -> None:
    project, global_path = _project(tmp_path)
    common = ["--project-dir", str(project), "--config", str(global_path)]
    assert main(["new", "plan", "target", "--no-due", *common, "--ai-agent", "synthetic-agent"]) == 0
    doc = project / "docs" / "local" / "plan_target.md"
    start = ["provenance", "start", *common, "--path", str(doc), "--context", "C1", "--role", "implementation",
             "--agent", "synthetic-agent"]
    capsys.readouterr()
    refs_before = (read_frontmatter(doc) or {}).get("ai_execution_refs")

    rc = main([*start, "--model-id", "model-x"])

    err = capsys.readouterr().err
    assert rc == 2
    assert "--model-source" in err
    assert "model_id" in err
    assert (read_frontmatter(doc) or {}).get("ai_execution_refs") == refs_before
    # 出どころを付ければ、同じ md・同じ C で始められる（止めたのは出どころの欠けだけ）
    assert main([*start, "--model-id", "model-x", "--model-source", "runtime"]) == 0
