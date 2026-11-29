"""provenance は利用者の global config で有効にする。project の .docsweep.yaml だけでは
有効にできず、台帳の書き先も project か ~/.docsweep の中の .csv に限る。値はすべて合成。
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from docsweep.config import load_config
from docsweep.provenance import AIMetadata, ProvenanceError, initialize_document
from docsweep.templates_gen import new_doc

_GLOBAL_ENABLED = (
    "provenance:\n"
    "  enabled: true\n"
    "  manager: docsweep\n"
    "  ledger: provenance/ai-executions.csv\n"
    "work_dir: docs/local\n"
    "work_policy: private\n"
)


def _setup(tmp_path: Path, global_text: str, project_provenance: dict) -> tuple[Path, Path]:
    global_path = tmp_path / "home" / "config.yaml"
    global_path.parent.mkdir()
    global_path.write_text(global_text, encoding="utf-8")
    project = tmp_path / "repo"
    (project / ".git").mkdir(parents=True)
    (project / ".docsweep.yaml").write_text(
        yaml.safe_dump({"provenance": project_provenance}), encoding="utf-8"
    )
    return project, global_path


def _metadata() -> AIMetadata:
    return AIMetadata.resolve(
        agent="codex", runtime="many-ai-cli", provider="openai", model_id="unknown",
        model_display="GPT-5", reasoning_profile="unknown", model_source="orchestrator",
        actor_key="tester",
    )


def test_project_layer_alone_cannot_enable_provenance(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere" / "planted.csv"
    project, global_path = _setup(
        tmp_path, "work_dir: docs/local\n",
        {"enabled": True, "manager": "docsweep", "ledger": target.as_posix()},
    )
    config = load_config(project_dir=project, global_path=global_path)
    assert config.provenance_enabled is False

    doc = new_doc("plan", "x", project_dir=project, config=config, offset_days={})
    with pytest.raises(ProvenanceError):
        initialize_document(doc.path, project_dir=project, config=config, metadata=_metadata())
    assert not target.exists()
    assert not target.parent.exists()


def test_project_ledger_outside_project_is_ignored(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere" / "planted.csv"
    project, global_path = _setup(tmp_path, _GLOBAL_ENABLED, {"ledger": target.as_posix()})
    config = load_config(project_dir=project, global_path=global_path)

    assert config.provenance_enabled is True
    assert config.provenance_ledger == (tmp_path / "home" / "provenance" / "ai-executions.csv")

    doc = new_doc("plan", "y", project_dir=project, config=config, offset_days={})
    initialize_document(doc.path, project_dir=project, config=config, metadata=_metadata())
    assert not target.exists()


def test_project_ledger_must_be_csv(tmp_path: Path) -> None:
    project, global_path = _setup(tmp_path, _GLOBAL_ENABLED, {"ledger": "local/run.cmd"})
    config = load_config(project_dir=project, global_path=global_path)
    assert config.provenance_ledger == (tmp_path / "home" / "provenance" / "ai-executions.csv")


def test_project_ledger_escaping_with_parent_is_ignored(tmp_path: Path) -> None:
    project, global_path = _setup(tmp_path, _GLOBAL_ENABLED, {"ledger": "../other/aix.csv"})
    config = load_config(project_dir=project, global_path=global_path)
    assert config.provenance_ledger == (tmp_path / "home" / "provenance" / "ai-executions.csv")


def test_project_layer_can_still_disable_or_delegate(tmp_path: Path) -> None:
    project, global_path = _setup(tmp_path, _GLOBAL_ENABLED, {"enabled": False})
    assert load_config(project_dir=project, global_path=global_path).provenance_enabled is False

    (project / ".docsweep.yaml").write_text(
        yaml.safe_dump({"provenance": {"manager": "repo", "ledger": "local/aix.csv"}}),
        encoding="utf-8",
    )
    config = load_config(project_dir=project, global_path=global_path)
    assert config.provenance_manager == "repo"
    assert config.provenance_ledger == (project / "local" / "aix.csv").resolve()
