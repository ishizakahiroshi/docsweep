"""Regression coverage for the path displayed by the brief CLI."""

import json
import os
import subprocess
import sys
from pathlib import Path

import yaml


def test_brief_prints_openable_today_pick_path(tmp_path):
    repo = tmp_path / "demo"
    subdir = repo / "subdir"
    subdir.mkdir(parents=True)
    (repo / ".git").mkdir()  # Project marker, no real repository needed.
    home = tmp_path / "home"
    home.mkdir()
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump({"roots": [str(repo)]}), encoding="utf-8")
    env = {
        **os.environ,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        "PYTHONIOENCODING": "utf-8",
    }

    def cli(cwd, *args):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "docsweep", *args, "--config", str(config)],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=True,
        )
        return result.stdout

    cli(subdir, "new", "plan", "pilot-note", "--lang", "ja")
    human = cli(repo, "brief", "--lang", "ja")
    line = next(line for line in human.splitlines() if line.endswith("  (demo)"))
    shown_path = line.strip().split(" ", 1)[1].removesuffix("  (demo)")
    assert shown_path == "docs/local/plan_pilot-note.md"
    assert (repo / shown_path).is_file()

    pick = json.loads(cli(repo, "brief", "--lang", "ja", "--json"))["projects"][0]["today_pick"]
    assert Path(pick["path"]).resolve() == (repo / shown_path).resolve()
    assert pick["rel"] == "plan_pilot-note.md"
    assert "total" in pick["score"]
