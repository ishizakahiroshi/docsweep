"""Exercise brief's localized guidance through the actual CLI entry point."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1]


class TestBriefGuidance(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        home = Path(scratch.name) / "home"
        home.mkdir()
        self.repo = Path(scratch.name) / "sample"
        (self.repo / ".git").mkdir(parents=True)
        self.config = Path(scratch.name) / "config.yaml"
        self.env = {
            **os.environ,
            "HOME": str(home),
            "USERPROFILE": str(home),
            "PYTHONPATH": str(SOURCE),
            "PYTHONUTF8": "1",
            "DOCSWEEP_METRICS": "0",
            "DOCSWEEP_HINTS": "0",
        }

    def brief(self, *args, registered=True):
        roots = [self.repo.as_posix()] if registered else []
        self.config.write_text(f"roots: {json.dumps(roots)}\nlang: ja\n", encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-B", "-m", "docsweep", "brief", "--config", str(self.config), *args],
            cwd=self.repo,
            env=self.env,
            check=True,
            capture_output=True,
            encoding="utf-8",
            timeout=20,
        ).stdout

    def write_document(self, state):
        queue = self.repo / "docs" / "local"
        queue.mkdir(parents=True, exist_ok=True)
        path = queue / f"plan_{state}.md"
        path.write_text(
            f"---\ntype: plan\ndocsweep_state: {state}\n---\n"
            f"# Synthetic {state}\n\n## 概要\nSample document.\n",
            encoding="utf-8",
        )
        return path

    def test_unregistered_scope_even_when_a_document_exists(self):
        self.write_document("planned")
        human = self.brief(registered=False)
        self.assertIn("対象プロジェクトが見つかりません", human)
        self.assertIn("brief --root", human)
        self.assertNotIn("new plan", human)
        self.assertEqual(json.loads(self.brief("--json", registered=False))["projects"], [])

    def test_registered_empty_project_and_language_switch(self):
        self.assertIn("検索範囲に作業文書がありません", self.brief())
        self.assertIn("No work documents found in scope", self.brief("--lang", "en"))
        self.assertIn("new plan pilot-note", self.brief())
        self.assertIn("new plan pilot-note", self.brief("--all"))
        self.assertEqual(json.loads(self.brief("--json"))["projects"], [{
            "project": "sample",
            "today_pick": None,
            "co_running": [],
            "watchouts": [],
            "yesterday_done": [],
            "open_count": 0,
            "stale_count": 0,
        }])

    def test_finished_then_pending_preserves_existing_json_and_actionable_pick(self):
        self.write_document("done")
        self.assertIn("作業文書はすべて終了済み", self.brief())
        self.assertIn("All work documents are closed", self.brief("--lang", "en"))
        self.write_document("pending")
        self.assertIn("未完了の作業文書はすべて保留中", self.brief())
        self.assertIn("All unfinished work documents are pending", self.brief("--lang", "en"))
        pending = self.brief()
        self.assertIn("保留中の候補", pending)
        self.assertIn("docs/local/plan_pending.md", pending)
        self.assertEqual(json.loads(self.brief("--json"))["projects"][0]["today_pick"]["state"], "pending")
        self.write_document("planned")
        human = self.brief()
        self.assertNotIn("すべて保留中", human)
        self.assertIn("今日の 1 個", human)


if __name__ == "__main__":
    unittest.main()
