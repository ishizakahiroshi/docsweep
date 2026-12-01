"""publish.yml（PyPI 公開）の入口と順序を固定する。"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "publish.yml"


def _load() -> dict:
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _triggers(data: dict) -> dict:
    # PyYAML は YAML 1.1 の規則で `on` を真偽値 True として読む。
    on = data.get("on", data.get(True))
    assert isinstance(on, dict)
    return on


def test_publish_runs_only_from_version_tags() -> None:
    on = _triggers(_load())
    assert set(on) == {"push"}
    assert on["push"] == {"tags": ["v*"]}


def test_publish_job_is_tag_gated_and_uses_environment() -> None:
    jobs = _load()["jobs"]
    for name in ("build", "publish", "github-release"):
        assert "refs/tags/v" in str(jobs[name].get("if", "")), name
    assert jobs["publish"]["environment"] == "pypi"


def test_build_checks_tag_version_and_changelog_before_building() -> None:
    steps = _load()["jobs"]["build"]["steps"]
    runs = [str(s.get("run", "")) for s in steps]
    check = next(i for i, r in enumerate(runs) if "release_notes.py" in r)
    build = next(i for i, r in enumerate(runs) if "python -m build" in r)
    assert check < build
    assert "GITHUB_REF_NAME" in runs[check] and "pyproject.toml" in runs[check]


def test_actions_are_pinned_and_checkout_does_not_keep_credentials() -> None:
    data = _load()
    for job in data["jobs"].values():
        for step in job["steps"]:
            uses = step.get("uses")
            if not uses:
                continue
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", uses), uses
            if uses.startswith("actions/checkout@"):
                assert step.get("with", {}).get("persist-credentials") is False
