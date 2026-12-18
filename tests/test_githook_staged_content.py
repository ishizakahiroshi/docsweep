"""配布する pre-commit hook とインストーラの正しさ。

- hook は作業ツリーではなく commit される中身（index の blob）を検査し、改名・複製した文書も対象にする
- work_dir / work_policy を docsweep 本体と同じ順（プロジェクト → グローバル → 既定）で解き、
  分からない policy は private として扱う。PyYAML の無い環境の代替パーサは行末コメントを値に含めない
- related のファイル名探索は、参照元のフォルダと、祖先（repo の root まで）の直下と archive/ に限る
- install-hooks は core.hooksPath 設定済みなら置かずに止まり、linked worktree では共通の hooks へ置く

値はすべて合成。秘密に見える文字列は実行時に組み立てる。
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "templates" / ".githooks" / "docsweep-check.py"
INSTALL_SH = ROOT / "templates" / "install-hooks.sh"
INSTALL_PS1 = ROOT / "templates" / "install-hooks.ps1"


def _token() -> str:
    return "gh" + "p_" + ("q" * 36)


def _env(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["DOCSWEEP_LANG"] = "en"
    env.pop("DOCSWEEP_ALLOW_SENSITIVE", None)
    return env


class Repo:
    def __init__(self, tmp_path: Path) -> None:
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.path = tmp_path / "repo"
        self.path.mkdir()
        self.no_hooks = tmp_path / "no-hooks"
        self.no_hooks.mkdir()
        self.env = _env(self.home)
        self.git("init", "-q")

    def git(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                "git",
                "-c", f"core.hooksPath={self.no_hooks}",
                "-c", "user.name=Synthetic",
                "-c", "user.email=synthetic@example.invalid",
                "-c", "commit.gpgsign=false",
                *args,
            ],
            cwd=cwd or self.path, env=self.env, check=True, capture_output=True,
        )

    def write(self, rel: str, text: str) -> Path:
        path = self.path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def hook(self) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(HOOK)],
            cwd=self.path, env=self.env, capture_output=True, text=True, encoding="utf-8",
        )


VALID = "---\ntype: plan\nstatus: draft\n---\n# [計画] x\n"


# ---- U6-B1: index の中身を読み、改名・複製も対象にする ----


def test_secret_removed_only_from_working_tree_is_still_blocked(tmp_path):
    repo = Repo(tmp_path)
    repo.write(".docsweep.yaml", "work_policy: shared\n")
    repo.write("notes.md", f"key: {_token()}\n")
    repo.git("add", "-A")
    repo.write("notes.md", "key: removed\n")  # add し直さない

    r = repo.hook()

    assert r.returncode == 1, r.stderr
    assert "github_pat" in r.stderr
    assert _token() not in r.stderr


def test_renamed_document_with_a_secret_is_checked(tmp_path):
    repo = Repo(tmp_path)
    repo.write(".docsweep.yaml", "work_policy: shared\n")
    repo.write("docs/plan_old.md", VALID + "\n" + "body line\n" * 20)
    repo.git("add", "-A")
    repo.git("commit", "-q", "-m", "init")
    repo.git("mv", "docs/plan_old.md", "docs/plan_new.md")
    repo.write("docs/plan_new.md", VALID + "\n" + "body line\n" * 20 + f"key: {_token()}\n")
    repo.git("add", "-A")

    r = repo.hook()

    assert r.returncode == 1, r.stderr
    assert "github_pat" in r.stderr


def test_moving_a_document_into_the_private_queue_is_blocked(tmp_path):
    repo = Repo(tmp_path)
    repo.write("docs/plan_move.md", VALID + "\n" + "body line\n" * 20)
    repo.git("add", "-A")
    repo.git("commit", "-q", "-m", "init")
    (repo.path / "docs" / "local").mkdir(parents=True)
    repo.git("mv", "docs/plan_move.md", "docs/local/plan_move.md")

    r = repo.hook()

    assert r.returncode == 1, r.stderr
    assert "private work_dir" in r.stderr


def test_frontmatter_is_checked_from_the_index(tmp_path):
    repo = Repo(tmp_path)
    repo.write("docs/plan_bad.md", "---\ntype: plan\nstatus: notavalue\n---\n# [計画] x\n")
    repo.git("add", "-A")
    repo.write("docs/plan_bad.md", VALID)  # 作業ツリーだけ直す

    r = repo.hook()

    assert r.returncode == 1, r.stderr
    assert "status=" in r.stderr


def test_frontmatter_of_a_renamed_plan_is_checked(tmp_path):
    repo = Repo(tmp_path)
    repo.write("docs/plan_a.md", VALID + "\n" + "body line\n" * 20)
    repo.git("add", "-A")
    repo.git("commit", "-q", "-m", "init")
    repo.git("mv", "docs/plan_a.md", "docs/plan_b.md")
    repo.write(
        "docs/plan_b.md",
        "---\ntype: plan\nstatus: notavalue\n---\n# [計画] x\n\n" + "body line\n" * 20,
    )
    repo.git("add", "-A")

    r = repo.hook()

    assert r.returncode == 1, r.stderr
    assert "status=" in r.stderr


def test_clean_staged_document_passes(tmp_path):
    repo = Repo(tmp_path)
    repo.write("docs/plan_ok.md", VALID)
    repo.git("add", "-A")

    r = repo.hook()

    assert r.returncode == 0, r.stderr


# ---- U6-B2: work_dir / work_policy の解き方を本体とそろえる ----


def test_global_work_dir_is_used_when_the_project_has_no_setting(tmp_path):
    repo = Repo(tmp_path)
    (repo.home / ".docsweep").mkdir()
    (repo.home / ".docsweep" / "config.yaml").write_text("work_dir: docs/ai\n", encoding="utf-8")
    repo.write("docs/ai/plan_x.md", VALID)
    repo.git("add", "-A")

    r = repo.hook()

    assert r.returncode == 1, r.stderr
    assert "private work_dir" in r.stderr


def test_misspelled_work_policy_is_treated_as_private(tmp_path):
    repo = Repo(tmp_path)
    repo.write(".docsweep.yaml", "work_policy: privat\n")
    repo.write("docs/local/plan_x.md", VALID)
    repo.git("add", "-A")

    r = repo.hook()

    assert r.returncode == 1, r.stderr
    assert "private work_dir" in r.stderr


def _load_hook_module():
    spec = importlib.util.spec_from_file_location("docsweep_check_under_test", HOOK)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_staged_blobs_are_read_with_one_git_process(tmp_path, monkeypatch):
    repo = Repo(tmp_path)
    repo.write(".docsweep.yaml", "work_policy: shared\n")
    for i in range(6):
        repo.write(f"src/file_{i}.txt", f"synthetic content {i}\n")
        repo.write(f"docs/plan_{i}.md", VALID)
    repo.write("src/leak.txt", f"key: {_token()}\n")
    repo.git("add", "-A")

    module = _load_hook_module()
    for key, value in repo.env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.chdir(repo.path)
    cat_file_calls: list[list[str]] = []
    real_popen = subprocess.Popen

    class Popen(real_popen):  # run / check_output も中で Popen を使う
        def __init__(self, argv, *args, **kwargs):
            if isinstance(argv, (list, tuple)) and "cat-file" in argv:
                cat_file_calls.append(list(argv))
            super().__init__(argv, *args, **kwargs)

    monkeypatch.setattr(module.subprocess, "Popen", Popen)

    code = module.main([])

    assert code == 1  # 秘密の入ったファイルは止まる
    assert len(cat_file_calls) == 1, cat_file_calls


def test_staged_blobs_are_not_all_held_in_memory_at_once(tmp_path, monkeypatch):
    import tracemalloc

    repo = Repo(tmp_path)
    repo.write(".docsweep.yaml", "work_policy: shared\n")
    blob_size = 1024 * 1024
    count = 8
    (repo.path / "data").mkdir()
    for i in range(count):
        line = f"synthetic large line {i} ".ljust(63, "x").encode("ascii") + b"\n"
        (repo.path / "data" / f"large_{i}.txt").write_bytes(line * (blob_size // 64))
    repo.git("-c", "core.autocrlf=false", "add", "-A")

    module = _load_hook_module()
    for key, value in repo.env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.chdir(repo.path)

    tracemalloc.start()
    try:
        errors, _warnings = module._check_staged_privacy()
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
        getattr(module, "_BLOBS", None) and module._BLOBS.close()

    assert errors == []
    # 8 件 × 1 MB を全部溜めると 8 MB 以上（文字列にした分も足すと 16 MB 以上）になる。
    # 1 件ずつ読んで捨てるなら、1 件分の数倍（読んだ bytes と文字列など）で収まる。
    assert peak < 4 * blob_size, peak


def test_blob_reader_keeps_its_place_after_binary_and_missing_objects(tmp_path, monkeypatch):
    repo = Repo(tmp_path)
    tricky = b"\x00\x01binary\n" + b"0" * 40 + b" blob 5\nfake\n\xff\xfe"  # 末尾に改行なし
    (repo.path / "tricky.bin").write_bytes(tricky)
    (repo.path / "plain.txt").write_bytes(b"synthetic plain\r\nsecond line\n")
    repo.git("-c", "core.autocrlf=false", "add", "-A")
    oids = {
        name: subprocess.run(
            ["git", "rev-parse", f":{name}"], cwd=repo.path, env=repo.env,
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        for name in ("tricky.bin", "plain.txt")
    }

    module = _load_hook_module()
    monkeypatch.chdir(repo.path)
    try:
        assert module._blob_text("0" * 40) is None  # 無い object
        assert module._blob_text("not an object id\n" + oids["plain.txt"]) is None
        assert module._blob_text(oids["tricky.bin"]) == tricky.decode("utf-8", errors="replace")
        assert module._blob_text(oids["plain.txt"]) == "synthetic plain\r\nsecond line\n"
        assert module._blob_text("f" * 40) is None
        assert module._blob_text(oids["plain.txt"]) == "synthetic plain\r\nsecond line\n"
    finally:
        getattr(module, "_BLOBS", None) and module._BLOBS.close()


def test_unreadable_blob_is_not_passed(tmp_path, monkeypatch):
    repo = Repo(tmp_path)
    module = _load_hook_module()
    monkeypatch.chdir(repo.path)

    try:
        assert module._blob_text("0" * 40) is None
    finally:
        getattr(module, "_BLOBS", None) and module._BLOBS.close()


def test_fallback_parser_drops_trailing_comments(monkeypatch):
    module = _load_hook_module()
    monkeypatch.setitem(sys.modules, "yaml", None)  # PyYAML の無い環境

    data = module._parse_yaml_minimal(
        "work_policy: private   # private requires Git ignore\n"
        'work_dir: "docs/#queue"  # quoted hash stays\n'
        "due:\n"
        "  work_policy: shared\n"
    )

    assert data["work_policy"] == "private"
    assert data["work_dir"] == "docs/#queue"
    assert data["due"] is None  # 字下げした入れ子の行はトップレベルのキーにしない


# ---- U6-B5: related のファイル名探索の範囲 ----


def _related_plan(path: Path, ref: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntype: plan\nstatus: draft\nrelated: [{ref}]\n---\n# [計画] x\n",
        encoding="utf-8",
    )


def _run_hook_on(path: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ, DOCSWEEP_LANG="en")
    return subprocess.run(
        [sys.executable, str(HOOK), str(path)],
        cwd=path.parent, env=env, capture_output=True, text=True, encoding="utf-8",
    )


def test_related_search_does_not_reach_sibling_folders_of_the_parent(tmp_path):
    ws = tmp_path / "ws"
    (ws / "other_repo" / "notes").mkdir(parents=True)
    (ws / "other_repo" / "notes" / "plan_typo.md").write_text("# x\n", encoding="utf-8")
    plan = ws / "repo" / "docs" / "plan_x.md"
    _related_plan(plan, "plan_typo.md")

    r = _run_hook_on(plan)

    assert r.returncode == 1, r.stderr
    assert "related" in r.stderr


def test_related_name_is_not_treated_as_a_glob(tmp_path):
    plan = tmp_path / "repo" / "docs" / "local" / "plan_x.md"
    _related_plan(plan, "'*.md'")

    r = _run_hook_on(plan)

    assert r.returncode == 1, r.stderr
    assert "related" in r.stderr


def test_related_found_in_an_ancestor_archive_and_queue_root(tmp_path):
    local = tmp_path / "repo" / "docs" / "local"
    (local / "archive" / "v1").mkdir(parents=True)
    (local / "archive" / "v1" / "plan_done.md").write_text("# x\n", encoding="utf-8")
    (local / "plan_live.md").write_text("# x\n", encoding="utf-8")

    archived = local / "archive" / "v2" / "plan_a.md"
    _related_plan(archived, "plan_live.md")
    assert _run_hook_on(archived).returncode == 0

    nested = local / "sub" / "plan_b.md"
    _related_plan(nested, "plan_done.md")
    assert _run_hook_on(nested).returncode == 0


# ---- U6-B3: install-hooks の置き場所 ----


def _git_bash() -> str | None:
    if sys.platform != "win32":
        return shutil.which("bash")
    try:
        exec_path = subprocess.run(
            ["git", "--exec-path"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    for parent in Path(exec_path).parents:
        candidate = parent / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def _pwsh() -> str | None:
    return shutil.which("pwsh")


def _installers() -> list[tuple[str, list[str]]]:
    found: list[tuple[str, list[str]]] = []
    bash = _git_bash()
    if bash:
        found.append(("sh", [bash, INSTALL_SH.as_posix()]))
    pwsh = _pwsh()
    if pwsh:
        found.append(("ps1", [pwsh, "-NoProfile", "-NonInteractive", "-File", str(INSTALL_PS1)]))
    return found


_INSTALLERS = _installers()
_INSTALLER_IDS = [kind for kind, _cmd in _INSTALLERS]


def test_install_sh_braces_variables_followed_by_non_ascii():
    """``$VAR）`` のように変数のすぐ後に全角文字が続くと、macOS の /bin/bash は続く文字の
    1 バイト目を変数名に含めて読み、set -u で止まる。どの OS の CI でも見つかるよう字面で見る。
    """
    unbraced = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*[^\x00-\x7f]")
    lines = INSTALL_SH.read_text(encoding="utf-8").splitlines()
    bad = [f"{number}: {line}" for number, line in enumerate(lines, 1) if unbraced.search(line)]
    assert bad == []


@pytest.mark.skipif(not _INSTALLERS, reason="neither Git Bash nor pwsh is available")
@pytest.mark.parametrize("cmd", [c for _k, c in _INSTALLERS], ids=_INSTALLER_IDS)
def test_installer_stops_when_core_hooks_path_is_set(tmp_path, cmd):
    repo = Repo(tmp_path)
    subprocess.run(
        ["git", "config", "core.hooksPath", ".githooks"],
        cwd=repo.path, env=repo.env, check=True, capture_output=True,
    )

    r = subprocess.run(cmd, cwd=repo.path, env=repo.env, capture_output=True, text=True, encoding="utf-8")

    assert r.returncode != 0, r.stdout + r.stderr
    assert "core.hooksPath" in (r.stdout + r.stderr)
    assert not (repo.path / ".git" / "hooks" / "pre-commit").exists()
    assert not (repo.path / ".githooks" / "pre-commit").exists()


@pytest.mark.skipif(not _INSTALLERS, reason="neither Git Bash nor pwsh is available")
@pytest.mark.parametrize("cmd", [c for _k, c in _INSTALLERS], ids=_INSTALLER_IDS)
def test_installer_in_a_linked_worktree_uses_the_common_hooks_dir(tmp_path, cmd):
    repo = Repo(tmp_path)
    repo.write("README.md", "x\n")
    repo.git("add", "-A")
    repo.git("commit", "-q", "-m", "init")
    linked = tmp_path / "linked"
    repo.git("worktree", "add", "-q", str(linked))

    r = subprocess.run(cmd, cwd=linked, env=repo.env, capture_output=True, text=True, encoding="utf-8")

    assert r.returncode == 0, r.stdout + r.stderr
    assert (repo.path / ".git" / "hooks" / "pre-commit").is_file()
    assert (repo.path / ".git" / "hooks" / "docsweep-check.i18n.json").is_file()
    assert not list((repo.path / ".git" / "worktrees").glob("*/hooks/pre-commit"))
