"""作業中の文書の判定と、同名文書の保管先を合成した queue で確かめる。"""

import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from docsweep.cli.commands.move import _plan_moves
from docsweep.closeout import check_closeout
from docsweep.config import load_config
from docsweep.engine import apply_action, auto_sweep, promote_state, run_scan
from docsweep.fix_conflict import fix_conflicts
from docsweep.interactive import KEY_DONE, KEY_WATCHING, apply_decision
from docsweep.move_refs import ProjectPaths
from docsweep.reports import build_triage
from docsweep.services.archive import archive_done, undo_last_batch
from docsweep.services.due import update_due
from docsweep.services.status import update_status
from docsweep.states import StateModel

PLAN = "# [実行中] 作業\n## 完了条件\n- [x] 完了\n## 検証\n- [x] pytest 成功\n"


class TestScanArchive(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.queue = self.root / "docs" / "local"
        env = patch.dict("os.environ", {"DOCSWEEP_INDEX_DB": str(self.root / "index.db")})
        env.start()
        self.addCleanup(env.stop)
        self.cfg = self.configure("")

    def configure(self, settings):
        (self.root / ".docsweep.yaml").write_text(settings, encoding="utf-8")
        return load_config(
            project_dir=self.root,
            explicit_roots=[str(self.root)],
            global_path=self.root / "empty.yaml",
        )

    def put(self, name, text):
        path = self.queue / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_partial_progress_is_not_a_version(self):
        for i, token in enumerate(("1/2 Done", "2/3 完了", "1件未 完了", "1-of-3 Done")):
            self.put(f"plan_{i}.md", f"# [{token}] Work\n")
        self.assertEqual(len(run_scan(self.cfg).needs_fix()), 4)
        self.assertFalse(auto_sweep(self.cfg, dry_run=True))
        for token in ("v1.2.3-rc.1 Done", "2026/11/02 完了", "2026-11 完了"):
            self.assertEqual(StateModel().match(token).key, "done")

    def test_only_the_heading_line_supplies_a_label(self):
        self.put("plan_blank.md", "# \n[Done] example\n")
        self.assertFalse(auto_sweep(self.cfg, dry_run=True))

    def test_shorter_or_annotated_fence_does_not_end_an_example(self):
        for marker in ("~~~", "~~~~md"):
            self.put("plan_sample.md", f"~~~~md\n{marker}\n# [Done] sample\n~~~~\n" + PLAN)
            self.assertEqual(run_scan(self.cfg).records[0].state, "in-progress")

    def test_blank_state_keeps_legacy_status_and_conflict(self):
        self.put("plan_old.md", '---\ndocsweep_state: ""\nstatus: in-progress\n---\n# [Done] old\n')
        (doc,) = run_scan(self.cfg).docs
        self.assertEqual(
            (doc.record.state, doc.detection.state_field), ("in-progress", "legacy status")
        )
        self.assertIn("conflict", doc.record.flags)
        self.assertEqual(len(build_triage(self.cfg)["needs_fix"]), 1)
        self.assertFalse(archive_done(config=self.cfg, auto=True, dry_run=True).moved)

    def test_blank_state_updates_the_legacy_field(self):
        self.put(
            "plan_old.md", '---\ndocsweep_state: "  "\nstatus: in-progress\n---\n# [Done] old\n'
        )
        self.assertEqual(
            [r.fixed for r in fix_conflicts(self.cfg, prefer="frontmatter").items], [True]
        )
        (doc,) = run_scan(self.cfg).docs
        self.assertFalse(apply_decision(doc, KEY_WATCHING, self.cfg).error)
        det = run_scan(self.cfg).docs[0].detection
        self.assertEqual((det.okf_status, det.frontmatter_warnings), ("watching", []))

    def test_undo_restores_an_empty_state_line(self):
        for index, suffix in enumerate(("", " ", ' ""')):
            path = self.put(
                f"plan_blank_{index}.md",
                f"---\nstatus: draft\ndocsweep_state:{suffix}\n---\n# [様子見] test\n",
            )
            original = path.read_bytes()
            self.assertEqual(len(promote_state(self.cfg)), 1)
            undo_last_batch(config=self.cfg)
            self.assertEqual(path.read_bytes(), original)
            path.write_bytes(original.replace("[様子見]".encode(), "[完了]".encode()))

    def test_watching_without_h1_label_keeps_its_due(self):
        path = self.put(
            "plan_watch.md", "---\ndocsweep_state: watching\ndue: 2020-02-29\n---\n# title\n"
        )
        update_status(path, "watching", project_root=self.root, config=self.cfg, file_type="plan")
        self.assertEqual(run_scan(self.cfg).records[0].due, "2020-02-29")

    def test_unresolved_state_is_not_counted_as_overdue_work(self):
        self.put("plan_unknown.md", "---\ndue: 2020-02-29\n---\n# [開発中] 作業\n")
        counts = build_triage(self.cfg)["counts"]
        self.assertEqual((counts["needs_fix"], counts["overdue_todo"]), (1, 0))

    def test_empty_due_is_missing(self):
        for i, due in enumerate(("", '""', '"  "')):
            self.put(f"plan_{i}.md", f"---\ndue: {due}\n---\n" + PLAN)
        self.assertEqual(build_triage(self.cfg)["counts"]["missing_due"], 3)

    def test_invalid_date_keeps_policy_and_other_documents(self):
        bad = self.put(
            "plan_bad.md",
            "---\ndue: 2025-02-29\ndocsweep_policy: never_archive\n"
            "docsweep_state: done\n---\n# [完了] bad\n",
        )
        good = self.put("plan_good.md", "# [完了] ok\n")
        records = {r.path: r for r in run_scan(self.cfg).records}
        self.assertIn("due_parse_error", records[bad.as_posix()].flags)
        self.assertEqual([m.src for m in auto_sweep(self.cfg, dry_run=True)], [good.as_posix()])
        update_due(bad, "2028-02-29", project_root=self.root)
        self.assertIn("2028-02-29", {r.due for r in run_scan(self.cfg).records})

    def test_watching_due_today_is_counted_once(self):
        self.put("plan_watch.md", f"---\ndue: {date.today()}\n---\n# [様子見] 確認\n")
        counts = build_triage(self.cfg)["counts"]
        self.assertEqual((counts["overdue_graduate"], counts["today"]), (1, 0))

    def test_unchecked_item_in_subsection_blocks_closeout(self):
        parent = self.put("plan_main.md", PLAN.replace("## 検証", "### 追加\n- [ ] 残り\n## 検証"))
        result = check_closeout(parent, config=self.cfg)
        self.assertIn("unchecked_checkbox", {b["code"] for b in result.blockers})

    def test_ignored_queue_includes_children_in_sibling_folders(self):
        (self.root / ".gitignore").write_text("docs/local/\n", encoding="utf-8")
        parent = self.put("a/plan_main.md", PLAN)
        self.put(
            "b/plan_child.md",
            "---\ndocsweep_parent: docs/local/a/plan_main.md\n---\n" + PLAN.replace("[x]", "[ ]"),
        )
        result = check_closeout(parent, config=self.cfg)
        self.assertEqual((len(result.children), result.verdict), (1, "not_ready"))

    def test_same_folder_name_is_not_the_archive(self):
        cfg = self.configure("archive_dir: docs/finished\n")
        target = self.put("plan_move.md", "# [Done] target\n")
        child = self.put("finished/plan_x.md", PLAN + "[link](../plan_move.md)\n")
        self.assertEqual(len(run_scan(cfg).docs), 2)
        moves, errors = _plan_moves([str(child)], str(self.queue), ProjectPaths(self.root, cfg))
        self.assertEqual((len(moves), errors), (1, []))
        (moved,) = auto_sweep(cfg)
        self.assertEqual(moved.src, target.as_posix())
        self.assertIn("[link](../../finished/plan_move.md)", child.read_text(encoding="utf-8"))
        self.assertEqual([r.path for r in run_scan(cfg).records], [child.as_posix()])

    def test_service_respects_archive_and_auto_move_settings(self):
        path = self.put("plan_done.md", "# [Done] finished\n")
        for allowed in (False, True):
            cfg = self.configure(
                "states:\n  - key: done\n    labels: {en: Done}\n"
                f"    archive: {allowed}\n    auto_move: false\n"
            )
            self.assertFalse(archive_done(config=cfg, auto=True, dry_run=True).moved)
            named = archive_done(config=cfg, paths=[str(path)], dry_run=True)
            self.assertEqual(bool(named.moved), allowed)

    def test_manual_archive_checks_the_target_state(self):
        path = self.put("plan_watch.md", "# [Watching] test\n")
        with self.assertRaises(ValueError):
            promote_state(self.cfg, to_state="in-progress")
        cfg = self.configure(
            "states:\n  - key: watching\n    labels: {en: Watching}\n"
            "  - key: done\n    labels: {en: Done}\n    archive: false\n"
        )
        (doc,) = run_scan(cfg).docs
        with self.assertRaises(ValueError):
            apply_action(doc, "promote", cfg)
        self.assertFalse(apply_decision(doc, KEY_DONE, cfg).archived)
        change = update_status(path, "done", project_root=self.root, config=cfg, file_type="plan")
        self.assertFalse(change.archive_triggered)
        self.assertTrue(path.exists())

    def test_preview_rejects_a_promotion_without_a_heading(self):
        path = self.put("plan_watch.md", "---\nstatus: watching\ndue: 2020-02-29\n---\n本文だけ\n")
        (doc,) = run_scan(self.cfg).docs
        for dry in (True, False):
            batch = promote_state(self.cfg, due_expired_only=True, dry_run=dry)
            self.assertEqual((len(batch), len(batch.failed)), (0, 1))
            with self.assertRaises(ValueError):
                apply_action(doc, "discard", self.cfg, dry_run=dry)
        self.assertTrue(path.exists())

    def test_preview_reserves_each_destination_in_the_batch(self):
        for folder in ("a", "b"):
            self.put(f"{folder}/plan_x.md", f"# [Done] {folder}\n")
        old = self.put("archive/plan_x.md", "original")
        preview = auto_sweep(self.cfg, dry_run=True)
        service = archive_done(config=self.cfg, auto=True, dry_run=True)
        self.assertEqual(list(old.parent.iterdir()), [old])
        actual = auto_sweep(self.cfg)
        self.assertEqual({Path(m.dst).name for m in actual}, {"plan_x_2.md", "plan_x_3.md"})
        for batch in (preview, service.moved):
            self.assertEqual([(m.src, m.dst) for m in batch], [(m.src, m.dst) for m in actual])
        self.assertEqual(old.read_text(encoding="utf-8"), "original")

    def test_due_promotion_preview_distinguishes_same_names(self):
        for folder in ("a", "b"):
            self.put(f"{folder}/plan_x.md", "---\ndue: 2020-01-01\n---\n# [様子見] 確認\n")
        preview = promote_state(self.cfg, due_expired_only=True, dry_run=True)
        self.assertEqual(len({m.dst for m in preview}), 2)
