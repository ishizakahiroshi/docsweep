"""Read-only parent/child closeout inspection fixtures."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import date, timedelta
from pathlib import Path

import pytest

from docsweep import cli as cli_mod
from docsweep.closeout import check_closeout
from docsweep.config import load_config
from docsweep.doc_vocab import placeholder
from docsweep.templates_gen import new_split_plans


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    return path


def _fm(*, state: str = "in-progress", related: str = "[]", parent: str | None = None) -> str:
    parent_line = f"docsweep_parent: {parent}\n" if parent else ""
    return (
        "---\n"
        "type: plan\n"
        "status: draft\n"
        f"docsweep_state: {state}\n"
        f"{parent_line}"
        "review_status: draft\n"
        f"related: {related}\n"
        "---\n"
    )


def _body(title: str, *, state: str = "in-progress", related: str = "[]", parent: str | None = None,
          unchecked: bool = False, plain: bool = False, conflict: bool = False,
          acceptance: bool = True) -> str:
    mark = "[ ]" if unchecked else "[x]"
    completion = f"- {mark} 実装を完了"
    if plain:
        completion = "- 実装を完了した"
    h1_state = {
        "planned": "計画",
        "in-progress": "実行中",
        "watching": "様子見",
        "done": "完了",
        "pending": "保留",
        "discarded": "廃止",
    }.get(state, "計画")
    fm_state = "watching" if conflict else state
    text = (
        _fm(state=fm_state, related=related, parent=parent)
        + f"# [{h1_state}] {title}\n\n"
        + "## 完了条件\n\n"
        + completion
        + "\n\n## 検証\n\n"
        + f"- {mark} 自動確認: pytest -q 成功\n"
    )
    if acceptance:
        text += "\n## 受入条件\n\n- [x] 手動確認: 完了\n"
    return text


def _cfg(project: Path):
    return load_config(explicit_roots=[project.as_posix()], global_path=project / "missing.yaml")


def test_closeout_legacy_related_infers_only_filename_matching_child(tmp_path: Path):
    project = tmp_path / "repo"
    (project / ".git").mkdir(parents=True)
    local = project / "docs" / "local"
    parent = _write(local / "plan_alpha.md", _body("alpha"))
    child = _write(
        local / "plan_alpha_c1_backend.md",
        _body("child", related="[plan_alpha.md]"),
    )
    non_child = _write(
        local / "plan_other.md",
        _body("other", related="[plan_alpha.md]"),
    )

    result = check_closeout(parent, project_dir=project, config=_cfg(project))

    assert result.verdict == "ready"
    assert [Path(item["path"]).name for item in result.children] == [child.name]
    assert any(w["code"] == "generic_related_not_child" for w in result.warnings)
    assert result.parent["docsweep_state"] == "in-progress"
    assert result.parent["mtime"] == parent.stat().st_mtime
    assert result.parent["details"]["linkcheck"]["progress_hint"] == "no_section"
    assert non_child.exists()


def test_closeout_explicit_parent_and_new_split_write_parent_extension(tmp_path: Path):
    project = tmp_path / "repo"
    created = new_split_plans("alpha", n=2, project_dir=project, offset_days={})
    parent = created[0].path
    for doc in created:
        # 生成された「完了条件」「検証」の <TODO> を埋め、受入条件を足す（人が書き終えた状態）
        doc.path.write_text(
            doc.path.read_text(encoding="utf-8")
            .replace(placeholder("plan_completion", "ja"), "- 実装を完了した")
            .replace(placeholder("plan_verification", "ja"), "- [x] 自動確認: pytest -q 成功")
            + "\n## 受入条件\n\n- [x] 手動確認: 完了\n",
            encoding="utf-8",
            newline="",
        )
    result = check_closeout(parent, project_dir=project, config=_cfg(project))

    assert result.verdict == "manual_review_required"
    assert len(result.children) == 2
    assert {item["relation"] for item in result.children} == {"explicit"}
    for item in result.children:
        assert item["docsweep_parent"] == "docs/local/plan_alpha.md"
    assert all(check["reason"] == "prose_not_machine_proof" for check in result.manual_checks)


def test_closeout_ignores_the_unfilled_generated_sections_when_filled_ones_follow(tmp_path: Path):
    """生成された <TODO> の節を埋めずに、同じ見出しを末尾へ書き足した plan も通る。"""
    project = tmp_path / "repo"
    created = new_split_plans("alpha", n=2, project_dir=project, offset_days={})
    for doc in created:
        doc.path.write_text(
            doc.path.read_text(encoding="utf-8")
            + "\n## 完了条件\n\n- 実装を完了した\n"
            + "\n## 検証\n\n- [x] 自動確認: pytest -q 成功\n"
            + "\n## 受入条件\n\n- [x] 手動確認: 完了\n",
            encoding="utf-8",
            newline="",
        )

    result = check_closeout(created[0].path, project_dir=project, config=_cfg(project))

    assert result.verdict == "manual_review_required"
    assert result.blockers == []


def test_closeout_still_blocks_a_plan_whose_generated_sections_are_unfilled(tmp_path: Path):
    project = tmp_path / "repo"
    created = new_split_plans("alpha", n=1, project_dir=project, offset_days={})

    result = check_closeout(created[1].path, project_dir=project, config=_cfg(project))

    assert result.verdict == "not_ready"
    assert {blocker["code"] for blocker in result.blockers} == {"evidence_missing"}


def test_closeout_reports_conflict_and_unchecked_as_blockers(tmp_path: Path):
    project = tmp_path / "repo"
    parent = _write(
        project / "docs" / "local" / "plan_parent.md",
        _body("parent", unchecked=True),
    )
    _write(
        project / "docs" / "local" / "plan_parent_c1_x.md",
        _body("child", related="[plan_parent.md]", conflict=True),
    )

    result = check_closeout(parent, project_dir=project, config=_cfg(project))
    codes = {item["code"] for item in result.blockers}
    assert result.verdict == "not_ready"
    assert "unchecked_checkbox" in codes
    assert "state_conflict" in codes


def test_closeout_done_reports_missing_acceptance_as_manual_check(tmp_path: Path):
    """受入条件の欠落は done でも blocker にしない（人が判断する manual check へ降格）。

    blocker にすると、規約より前に書かれた plan が機械的に closeout できず、
    「節を足すこと自体が gate 通過のための作業」になる。
    """
    project = tmp_path / "repo"
    parent = _write(
        project / "docs" / "local" / "plan_parent.md",
        _body("parent", acceptance=False),
    )
    result = check_closeout(parent, project_dir=project, config=_cfg(project), target_state="done")
    assert result.verdict == "manual_review_required"
    assert not any(item.get("section") == "acceptance" for item in result.blockers)
    assert not any(item["code"] == "missing_section" for item in result.blockers)
    assert any(item["reason"] == "missing_acceptance_section" and item["section"] == "受入条件"
               for item in result.manual_checks)


def test_closeout_done_with_acceptance_section_has_no_missing_manual_check(tmp_path: Path):
    project = tmp_path / "repo"
    parent = _write(
        project / "docs" / "local" / "plan_parent.md",
        _body("parent", acceptance=True),
    )
    result = check_closeout(parent, project_dir=project, config=_cfg(project), target_state="done")
    assert not any(item["reason"] == "missing_acceptance_section"
                   for item in result.manual_checks)


def test_closeout_watching_does_not_require_acceptance_section(tmp_path: Path):
    project = tmp_path / "repo"
    parent = _write(
        project / "docs" / "local" / "plan_parent.md",
        _body("parent", acceptance=False),
    )
    result = check_closeout(parent, project_dir=project, config=_cfg(project), target_state="watching")
    assert result.verdict == "ready"
    assert not any(item.get("section") == "acceptance" for item in result.blockers)


def test_closeout_detects_explicit_cycle_and_state_order(tmp_path: Path):
    project = tmp_path / "repo"
    parent = _write(
        project / "docs" / "local" / "plan_parent.md",
        _body("parent", state="watching", parent="docs/local/plan_parent_c1_x.md"),
    )
    child = _write(
        project / "docs" / "local" / "plan_parent_c1_x.md",
        _body("child", state="in-progress", parent="docs/local/plan_parent.md"),
    )
    result = check_closeout(parent, project_dir=project, config=_cfg(project))
    codes = {item["code"] for item in result.blockers}
    assert {"cycle", "state_order_conflict"}.issubset(codes)
    assert child.as_posix() in {item["path"] for item in result.children}


def test_closeout_ignores_configured_obsidian_artifacts_but_keeps_ignored_local(tmp_path: Path):
    project = tmp_path / "repo"
    parent = _write(project / "docs" / "local" / "plan_parent.md", _body("parent"))
    _write(
        project / "docs" / "local" / "plan_parent_c1_x.md",
        _body("child", related="[plan_parent.md]"),
    )
    _write(
        project / "docs" / "obsidian" / "plan_parent_c2_report.md",
        _body("artifact", related="[plan_parent.md]"),
    )
    cfg = _cfg(project)
    cfg.ignore = ["docs/obsidian"]
    result = check_closeout(parent, project_dir=project, config=cfg)
    assert [item["name"] for item in result.children] == ["plan_parent_c1_x.md"]


def test_closeout_preserves_crlf_japanese_and_reports_dirty_overlap(tmp_path: Path):
    project = tmp_path / "repo"
    parent = project / "docs" / "local" / "plan_parent.md"
    body = _body("日本語", acceptance=True) + "\n## 変更予定ファイル\n\n- docs/changed.py\n"
    _write(parent, body.replace("\n", "\r\n"))
    changed = _write(project / "docs" / "changed.py", "changed\n")
    subprocess.run(["git", "init"], cwd=project, check=True, capture_output=True)
    result = check_closeout(parent, project_dir=project, config=_cfg(project))
    assert result.parent["h1"] == "[実行中] 日本語"
    assert any(check["reason"] == "planned_file_is_dirty" for check in result.manual_checks)
    assert changed.as_posix().endswith("docs/changed.py")


def _git(project: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(project), "-c", "core.quotePath=true", *args],
        check=True, capture_output=True,
    )


def test_closeout_reports_dirty_planned_file_with_non_ascii_name(tmp_path: Path):
    """git の既定（core.quotePath=true）で引用されるパスも、変更予定ファイルと突き合わせる。"""
    project = tmp_path / "repo"
    parent = project / "docs" / "local" / "plan_parent.md"
    _write(parent, _body("日本語のパス") + "\n## 変更予定ファイル\n\n- docs/仕様.md\n")
    _write(project / "docs" / "仕様.md", "changed\n")
    subprocess.run(["git", "init"], cwd=project, check=True, capture_output=True)
    _git(project, "config", "core.quotePath", "true")

    result = check_closeout(parent, project_dir=project, config=_cfg(project))

    assert "docs/仕様.md" in result.git["dirty_overlap"]
    assert any(check["reason"] == "planned_file_is_dirty" for check in result.manual_checks)
    assert result.verdict == "manual_review_required"


def test_closeout_reads_both_paths_of_a_renamed_non_ascii_file(tmp_path: Path):
    project = tmp_path / "repo"
    parent = project / "docs" / "local" / "plan_parent.md"
    _write(parent, _body("改名") + "\n## 変更予定ファイル\n\n- docs/新しい名前.md\n")
    _write(project / "docs" / "古い名前.md", "body\n")
    subprocess.run(["git", "init"], cwd=project, check=True, capture_output=True)
    _git(project, "config", "core.quotePath", "true")
    hooks = tmp_path / "no-hooks"
    hooks.mkdir()
    _git(project, "add", "docs/古い名前.md")
    _git(
        project, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
        "-c", f"core.hooksPath={hooks.as_posix()}", "-c", "commit.gpgsign=false",
        "commit", "-q", "-m", "init",
    )
    _git(project, "mv", "docs/古い名前.md", "docs/新しい名前.md")

    result = check_closeout(parent, project_dir=project, config=_cfg(project))

    assert {"docs/新しい名前.md", "docs/古い名前.md"} <= set(result.git["dirty"])
    assert "docs/新しい名前.md" in result.git["dirty_overlap"]


def test_closeout_follows_docs_local_junction_when_supported(tmp_path: Path):
    project = tmp_path / "repo"
    target = tmp_path / "local-notes"
    target.mkdir(parents=True)
    local = project / "docs" / "local"
    local.parent.mkdir(parents=True)
    try:
        os.symlink(target, local, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"directory junction/symlink is unavailable: {exc}")
    parent = _write(local / "plan_parent.md", _body("junction parent"))
    _write(
        local / "plan_parent_c1_x.md",
        _body("junction child", parent="docs/local/plan_parent.md"),
    )
    result = check_closeout(parent, project_dir=project, config=_cfg(project))
    assert len(result.children) == 1
    assert result.children[0]["relation"] == "explicit"


def test_closeout_is_read_only_and_cli_json_has_exit_contract(tmp_path: Path, capsys):
    project = tmp_path / "repo"
    parent = _write(project / "docs" / "local" / "plan_parent.md", _body("parent"))
    before = hashlib.sha256(parent.read_bytes()).hexdigest()
    before_mtime = parent.stat().st_mtime_ns

    rc = cli_mod.main([
        "closeout-check", "--path", str(parent), "--project-dir", str(project), "--json",
    ])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert payload["verdict"] == "ready"
    assert hashlib.sha256(parent.read_bytes()).hexdigest() == before
    assert parent.stat().st_mtime_ns == before_mtime


def test_closeout_keeps_delegated_h4_evidence_classification(tmp_path: Path):
    project = tmp_path / "repo"
    _write(project / "docsweep" / "linkcheck.py", "# fixture\n")
    parent = _write(
        project / "docs" / "local" / "plan_delegated.md",
        "---\n"
        "type: plan\n"
        "status: draft\n"
        "docsweep_state: planned\n"
        "docsweep_delegation: external\n"
        "related: []\n"
        "---\n"
        "# [計画] delegated\n\n"
        "## context配分\n\n"
        "| C | 種別 | 内容 | 備考/注意点 |\n"
        "|---|---|---|---|\n"
        "| C1 | planned | 実装 | — |\n\n"
        "## 概要\n\n概要。\n\n"
        "## C 詳細\n\n"
        "### C1 実装\n\n"
        "#### 目的\n\n目的を一つに定める。\n\n"
        "#### 調査で確認した現在の実装\n\n現在の実装を確認した。\n\n"
        "#### 作業内容\n\n対象を変更する。\n\n"
        "#### 変更予定ファイル\n\n- `docsweep/linkcheck.py`\n\n"
        "#### 維持する仕様\n\n既存の仕様を維持する。\n\n"
        "#### スコープ外\n\n関連しない変更は扱わない。\n\n"
        "#### 検証方法\n\n- pytest tests/test_linkcheck.py -q 成功\n\n"
        "#### 完了条件\n\n- C1 の完了結果を確認する。\n"
    )

    result = check_closeout(parent, project_dir=project, config=_cfg(project))

    assert result.parent["details"]["sections"]["changed_files"] == ["変更予定ファイル"]
    assert result.parent["details"]["linkcheck"]["declared_files"] == [
        {
            "path": "docsweep/linkcheck.py",
            "resolved_path": (project / "docsweep" / "linkcheck.py").as_posix(),
            "exists": True,
            "inside_project": True,
        }
    ]


def test_closeout_cli_manual_and_blocker_exit_codes(tmp_path: Path, capsys):
    project = tmp_path / "repo"
    manual = _write(
        project / "docs" / "local" / "plan_manual.md",
        _body("manual", plain=True),
    )
    rc_manual = cli_mod.main([
        "closeout-check", "--path", str(manual), "--project-dir", str(project), "--json",
    ])
    manual_payload = json.loads(capsys.readouterr().out)
    assert rc_manual == 1
    assert manual_payload["verdict"] == "manual_review_required"

    blocker = _write(
        project / "docs" / "local" / "plan_blocker.md",
        _body("blocker", unchecked=True),
    )
    rc_blocker = cli_mod.main([
        "closeout-check", "--path", str(blocker), "--project-dir", str(project), "--json",
    ])
    blocker_payload = json.loads(capsys.readouterr().out)
    assert rc_blocker == 2
    assert blocker_payload["verdict"] == "not_ready"


def test_closeout_unresolved_parent_is_not_empty_success(tmp_path: Path):
    project = tmp_path / "repo"
    parent = _write(project / "docs" / "local" / "plan_parent.md", _body("parent"))
    _write(
        project / "docs" / "local" / "plan_parent_c1_x.md",
        _body("child", parent="docs/local/missing-parent.md"),
    )
    result = check_closeout(parent, project_dir=project, config=_cfg(project))
    assert result.verdict == "not_ready"
    assert any(item["code"] == "unresolved_parent" for item in result.blockers)


def test_closeout_parent_reference_must_be_repo_relative(tmp_path: Path):
    project = tmp_path / "repo"
    parent = _write(project / "docs" / "local" / "plan_parent.md", _body("parent"))
    _write(
        project / "docs" / "local" / "plan_parent_c1_x.md",
        _body("child", parent="../plan_parent.md"),
    )
    result = check_closeout(parent, project_dir=project, config=_cfg(project))
    assert result.verdict == "not_ready"
    assert any(item["code"] == "outside_parent" for item in result.blockers)


def test_apply_relabel_explicit_ignored_plan_updates_h1_and_frontmatter(tmp_path: Path, capsys):
    project = tmp_path / "repo"
    (project / ".git").mkdir(parents=True)
    _write(project / ".gitignore", "docs/local/\n")
    plan = _write(project / "docs" / "local" / "plan_parent.md", _body("parent"))

    rc = cli_mod.main([
        "apply", "--root", str(project), "--path", str(plan),
        "--action", "relabel", "--to", "watching",
    ])
    capsys.readouterr()

    assert rc == 0
    text = plan.read_text(encoding="utf-8")
    assert "docsweep_state: watching" in text
    assert "# [様子見] parent" in text
    assert not (project / "archive" / plan.name).exists()


def test_apply_relabel_watching_days_overrides_due_once(tmp_path: Path, capsys):
    project = tmp_path / "repo"
    (project / ".git").mkdir(parents=True)
    _write(project / ".gitignore", "docs/local/\n")
    plan = _write(project / "docs" / "local" / "plan_parent.md", _body("parent"))

    rc = cli_mod.main([
        "apply", "--root", str(project), "--path", str(plan),
        "--action", "relabel", "--to", "watching", "--watching-days", "5",
    ])
    capsys.readouterr()

    expected = (date.today() + timedelta(days=5)).isoformat()
    assert rc == 0
    text = plan.read_text(encoding="utf-8")
    assert "docsweep_state: watching" in text
    assert f"due: {expected}" in text
    assert not (project / "archive" / plan.name).exists()


def test_apply_relabel_done_does_not_implicitly_archive(tmp_path: Path, capsys):
    project = tmp_path / "repo"
    _write(project / ".gitignore", "docs/local/\n")
    plan = _write(project / "docs" / "local" / "plan_parent.md", _body("parent"))

    rc = cli_mod.main([
        "apply", "--root", str(project), "--path", str(plan),
        "--action", "relabel", "--to", "done",
    ])
    capsys.readouterr()

    assert rc == 0
    assert plan.exists()
    assert "docsweep_state: done" in plan.read_text(encoding="utf-8")
    assert "# [完了] parent" in plan.read_text(encoding="utf-8")
    assert not (project / "archive" / plan.name).exists()


# --- 検証行 classifier の判定契約（bugfix_closeout-evidence-classifier... C1） -----
#
# 旧実装は失敗語の出現だけを最初に見ていたため、`pytest: 0 failed` や `エラーなし`
# という **成功の証跡** が failed になり、closeout-check の blocker になっていた。
# 逆に `未検出` `空集合` `0件` は claimed のままで、そちらは manual review へ回すのが
# 正しい。両者は別の問題なので、曖昧な散文を自動 pass へ緩めてはいけない。

_ZERO_FAILURE_SUMMARIES = [
    "pytest: 0 failed",
    "pytest -q: failed: 0",
    "ruff: 0 errors",
    "mypy: errors: 0",
    "pytest 失敗0件",
    "pytest 実行: エラーなし",
    "pytest: no failures",
]

_POSITIVE_FAILURES = [
    "pytest: 1 failed",
    "mypy: errors: 2",
    "pytest 失敗 3 件",
    "pytest が failed",
    "エラーが出た",
    "ruff: failure",
]

_NOT_RUN = [
    "0 failed because tests were not run",
    "未検証",
    "not tested",
    "pytest 未実施",
]

# 「無い」ことを言っているようで、何を測ったのか機械には決められない散文。
_AMBIGUOUS_PROSE = [
    "未検出",
    "空集合",
    "0件",
    "npm audit: vulnerability 0",
    "error 0",
]


@pytest.mark.parametrize("line", _ZERO_FAILURE_SUMMARIES)
def test_zero_failure_summary_is_not_a_failure(line: str) -> None:
    from docsweep.closeout import _classify_verification

    assert _classify_verification("検証", line) == "passed"


@pytest.mark.parametrize("line", _POSITIVE_FAILURES)
def test_positive_or_unqualified_failure_still_blocks(line: str) -> None:
    from docsweep.closeout import _classify_verification

    assert _classify_verification("検証", line) == "failed"


@pytest.mark.parametrize("line", _NOT_RUN)
def test_explicit_not_run_wins_over_a_zero_count(line: str) -> None:
    from docsweep.closeout import _classify_verification

    assert _classify_verification("検証", line) == "not_run"


@pytest.mark.parametrize("line", _AMBIGUOUS_PROSE)
def test_ambiguous_prose_is_not_promoted_to_passed(line: str) -> None:
    from docsweep.closeout import _classify_verification

    assert _classify_verification("検証", line) == "claimed"


def test_zero_failure_prose_outside_a_verification_section_is_not_auto_passed() -> None:
    """ゼロ失敗 summary を成功にできるのは検証 section の機械結果だけ。"""
    from docsweep.closeout import _classify_verification

    assert _classify_verification("備忘", "pytest: 0 failed") == "claimed"


# 失敗の「不在」を述べた散文。助詞が ``は`` 以外でも、語尾が「〜ない」系でも救済する。
# 2026-09-11 に docsweep 自身の plan_promote-expired-watching.md で、これらが
# ``failed`` と分類されて closeout を止めた。正直に「エラーが無い」と書くほど
# 締められなくなるため、記録品質を下げる方向へ圧力がかかっていた。
_ABSENCE_PROSE = [
    "「移送対象に起因する警告やエラーが無い」→ 条件を満たす",
    "dry-run の時点ではエラーは出ておらず、予告と結果の食い違いは実行して初めて判明した。",
    "エラーが無かった",
    "エラーも無い",
    "失敗が無い",
    "失敗は生じていない",
    "エラーは出ていない",
    "エラーが出なかった",
]


@pytest.mark.parametrize("line", _ABSENCE_PROSE)
def test_absence_of_failure_is_not_classified_as_failure(line: str) -> None:
    """失敗の不在を述べた文を失敗の明示として扱わない。"""
    from docsweep.closeout import _classify_verification

    assert _classify_verification("検証", line) != "failed"


@pytest.mark.parametrize("line", _ABSENCE_PROSE)
def test_absence_prose_is_not_auto_promoted_to_passed(line: str) -> None:
    """救済しても自動 pass へは昇格させない。人が読む manual review に落とす。"""
    from docsweep.closeout import _classify_verification

    assert _classify_verification("検証", line) == "claimed"


@pytest.mark.parametrize(
    "line",
    [
        "エラーが出た",
        "エラーが発生している",
        "失敗が 2 件残っている",
        "移送でエラーになった",
    ],
)
def test_present_tense_failure_still_blocks(line: str) -> None:
    """否定形の救済を広げても、実際に失敗したと述べた文は失敗のままにする。"""
    from docsweep.closeout import _classify_verification

    assert _classify_verification("検証", line) == "failed"


# 失敗語を含むだけで「失敗した」とは言っていない文。仕様説明の名詞としての「エラー」。
# 2026-08-27 と 2026-09-07 に実際に blocker になった 2 例をそのまま入れてある。
_FAILURE_WORD_WITHOUT_ASSERTION = [
    "`<TODO>` が残っているとき hook がエラーを返す。",
    "エラー文面での再実行禁止・復帰通知案内への改修、単体テスト TestX を追加。",
    "エラー時のリトライ回数を 3 回に変更した",
    "失敗時のロールバック手順を README へ書いた",
]

# 実際に失敗したと主張している文。ここは blocker のまま維持する。
_ASSERTED_FAILURES = [
    "pytest: 3 failed",
    "テストが失敗した",
    "ビルドがエラーになった",
    "失敗 2 件が残っている",
    "CI が落ちた",
    "failed: connection refused",
]


@pytest.mark.parametrize("line", _FAILURE_WORD_WITHOUT_ASSERTION)
def test_failure_word_without_assertion_is_not_asserted(line: str) -> None:
    """語の出現だけでは失敗の主張とみなさない。"""
    from docsweep.closeout import _is_asserted_failure

    assert _is_asserted_failure(line) is False


@pytest.mark.parametrize("line", _ASSERTED_FAILURES)
def test_asserted_failure_is_still_detected(line: str) -> None:
    """確信度の導入で、本物の失敗報告を取りこぼさない。"""
    from docsweep.closeout import _is_asserted_failure

    assert _is_asserted_failure(line) is True


def test_todo_inside_a_code_span_is_treated_as_a_quotation() -> None:
    """バッククォート内の TODO は期待挙動の引用であって未完了の印ではない。"""
    from docsweep.closeout import _is_quoted_todo

    assert _is_quoted_todo("`<TODO>` が残っているとき hook がエラーを返す。") is True


def test_bare_todo_is_not_a_quotation() -> None:
    """裸の TODO は引用ではない。blocker のまま維持する。"""
    from docsweep.closeout import _is_quoted_todo

    assert _is_quoted_todo("<TODO: 未調査>") is False
    assert _is_quoted_todo("`docsweep new` の TODO を埋める") is False


def test_spec_prose_does_not_block_closeout(tmp_path: Path) -> None:
    """仕様説明の語を含む plan が not_ready にならず、人の確認には残る。"""
    project = tmp_path / "proj"
    queue = project / "docs" / "local"
    queue.mkdir(parents=True)
    (project / ".git").mkdir()
    plan = queue / "plan_spec_prose.md"
    plan.write_text(
        "---\ntype: plan\ndocsweep_state: watching\n---\n"
        "# [様子見] 仕様説明の語を含む plan\n\n"
        "## 完了条件\n\n"
        "- `<TODO>` が残っているとき hook がエラーを返す。\n\n"
        "## 検証\n\n"
        "- エラー文面での再実行禁止への改修を入れ、pytest 12 件が通過した。\n",
        encoding="utf-8",
    )

    result = check_closeout(plan, project_dir=project, config=_cfg(project))

    assert result.verdict != "not_ready"
    reasons = {check["reason"] for check in result.manual_checks}
    assert "todo_inside_code_span" in reasons


def test_archived_parent_is_resolved_by_basename_with_a_warning(tmp_path: Path) -> None:
    """親を archive へ移しても子の docsweep_parent が旧パスのままなら救済する。

    2026-09-11 に docsweep 自身で 6 本発生した。親子とも archive/v0.5.x へ揃って
    入っているのに、子の参照だけが移送前の docs/local を指したままで、
    closeout-check が unresolved_parent を立て続けていた。

    解決はするが、参照が古い事実は警告として残す（黙って直しもしない）。
    """
    project = tmp_path / "repo"
    (project / ".git").mkdir(parents=True)
    archive = project / "docs" / "local" / "archive" / "v0.5.x"
    parent = _write(archive / "plan_alpha.md", _body("alpha"))
    _write(
        archive / "plan_alpha_c1_backend.md",
        _body("child", related="[]") .replace(
            "---\n", "---\ndocsweep_parent: docs/local/plan_alpha.md\n", 1
        ),
    )

    result = check_closeout(parent, project_dir=project, config=_cfg(project))

    assert not [b for b in result.blockers if b["code"] == "unresolved_parent"]
    moved = [w for w in result.warnings if w["code"] == "parent_moved"]
    assert len(moved) == 1
    assert "plan_alpha.md" in moved[0]["message"]


def test_ambiguous_basename_is_not_guessed(tmp_path: Path) -> None:
    """走査対象の中に同じ basename が 2 件あるときは推測で 1 件に絞らない。

    救済は「ちょうど 1 件のときだけ」。2 件以上なら候補をそのまま返し、
    呼び出し側の ambiguous_parent へ倒す。

    なお救済が見るのは **その実行で走査された文書だけ** である。archive の別バージョンの
    ように走査対象から外れたディレクトリにある同名文書は候補に入らない。
    救済範囲が走査範囲に従属する点は仕様として受け入れている。
    """
    project = tmp_path / "repo"
    (project / ".git").mkdir(parents=True)
    anchor = project / "docs" / "local" / "archive" / "v0.5.x"
    parent = _write(anchor / "plan_alpha.md", _body("alpha"))
    _write(anchor / "nested" / "plan_alpha.md", _body("alpha duplicate"))
    _write(
        anchor / "plan_alpha_c1_backend.md",
        _body("child", related="[]").replace(
            "---\n", "---\ndocsweep_parent: docs/local/plan_alpha.md\n", 1
        ),
    )

    result = check_closeout(parent, project_dir=project, config=_cfg(project))

    # 1 件に絞れないので救済しない。
    assert not [w for w in result.warnings if w["code"] == "parent_moved"]
    assert [b["code"] for b in result.blockers if b["code"] == "ambiguous_parent"]


def test_failure_word_inside_an_identifier_is_not_a_failure() -> None:
    """``continue-on-error`` のような識別子の一部を失敗と読まない。"""
    from docsweep.closeout import _classify_verification

    line = "`continue-on-error` なし、fixture 2 本で exit 挙動を検証する構成を機械確認した"
    assert _classify_verification("検証", line) == "claimed"


def test_zero_failure_summary_no_longer_blocks_closeout(tmp_path: Path) -> None:
    """行単位の分類だけでなく、closeout-check の blocker が消えることまで見る。"""
    project = tmp_path / "proj"
    local = project / "docs" / "local"
    local.mkdir(parents=True)
    (project / ".git").mkdir()
    plan = _write(
        local / "plan_zero_failures.md",
        "---\ntype: plan\nstatus: draft\ndocsweep_state: in-progress\n---\n\n"
        "# [実行中] ゼロ失敗 summary の扱い\n\n"
        "## 完了条件\n\n- [x] 実装した\n\n"
        "## 検証\n\n- [x] pytest: 0 failed\n- [x] ruff: 0 errors\n",
    )

    result = check_closeout(plan, project_dir=project, config=_cfg(project))

    codes = {b["code"] for b in result.blockers}
    assert "failed" not in codes
    assert "not_run" not in codes
    statuses = {e["status"] for e in result.parent["details"]["verification"]}
    assert statuses == {"passed"}
