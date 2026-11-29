"""作業 queue の link を、project の外へ書くときの基点として信じてよいかを決める。

queue（既定 ``docs/local``）を junction / symlink で repo の外へ出す使い方は正規。一方、clone や
コピーで来たリポジトリは symlink を持ち込めるので、queue の link が外を指していても、利用者が
作ったものとは限らない。外を指す queue の実体を「書いてよい場所」に足すのは、次をすべて満たす
ときだけにする（満たさなければ足さない）。

- 実体が、ファイルシステムのルート・ホーム・project・スキャンルートのどれでもなく、それらの
  祖先でもない（祖先を指すと home 全体などが範囲に入る）。
- project から queue までの道筋に symlink があるなら、その実体が利用者自身の
  ``~/.docsweep/config.yaml`` の ``trusted_queue_dirs`` で宣言した場所の中にある。project の
  ``.docsweep.yaml`` の宣言は読まない。junction は git もコピーも作れないので、宣言は要らない。
- 最初の symlink が git に追跡されていない（clone で来たものではない）。project が git の作業
  ツリーの中にあり、git で確かめられないときは信じない。
- symlink も junction も無いのに実体が project の外にあるとき（ほかの種類の再解析点）は信じない。
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .config import Config

# Windows の junction（mount point）の再解析タグ。
_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003


def _absolute(path: Path) -> Path:
    return Path(os.path.abspath(os.path.normpath(os.fspath(path))))


def _home() -> Path | None:
    try:
        return Path.home().resolve()
    except (OSError, RuntimeError, KeyError):
        return None


def _is_junction(path: Path) -> bool:
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None:
        try:
            return bool(isjunction(path))
        except OSError:
            return False
    if os.name != "nt":
        return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return getattr(st, "st_reparse_tag", 0) == _IO_REPARSE_TAG_MOUNT_POINT


def _inside_git_work_tree(project_dir: Path) -> bool:
    """project が git のリポジトリの中か（目印だけの空の ``.git`` は数えない）。"""
    for candidate in (project_dir, *project_dir.parents):
        git = candidate / ".git"
        try:
            if git.is_file():
                return True  # worktree / submodule の ``gitdir:`` ファイル
            if git.is_dir():
                if (git / "HEAD").exists():
                    return True
        except OSError:
            return True  # 確かめられないときは git の中として扱う（信じない側）
    return False


def _git_command(project_dir: Path, *args: str) -> list[str]:
    """リポジトリの設定からコマンドを動かさない形で git を呼ぶ引数。

    pathspec は字面どおりに読ませる（``:(glob)`` などの書き方で判定をずらさせない）。
    """
    return [
        "git",
        "-c", "core.fsmonitor=false",
        "-c", f"core.hooksPath={os.devnull}",
        "--literal-pathspecs",
        "-C", str(project_dir),
        *args,
    ]


def _tracked_by_git(project_dir: Path, path: Path) -> bool | None:
    """``path`` が git に追跡されていれば True、されていなければ False。確かめられなければ None。

    出力がちょうど ``path`` 1 件でないとき（大文字小文字の違い・その下の別のパスなど）は
    None にする（呼び出し側は信じない側に倒す）。
    """
    rel = os.path.relpath(os.fspath(path), os.fspath(project_dir)).replace(os.sep, "/")
    env = dict(os.environ)
    env["GIT_LITERAL_PATHSPECS"] = "1"
    try:
        result = subprocess.run(
            _git_command(project_dir, "ls-files", "-z", "--", rel),
            capture_output=True,
            text=False,
            timeout=3,
            check=False,
            env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    if not result.stdout:
        return False
    entries = [e for e in result.stdout.split(b"\0") if e]
    if entries == [rel.encode("utf-8", "surrogateescape")]:
        return True
    return None


def _route_links(project_dir: Path, queue: Path) -> tuple[list[Path], bool]:
    """project から queue までの字面の道筋にある symlink の一覧と、junction があったか。"""
    rel = queue.relative_to(project_dir)
    current = project_dir
    symlinks: list[Path] = []
    junction = False
    for part in rel.parts:
        current = current / part
        if os.path.islink(current):
            symlinks.append(current)
        elif _is_junction(current):
            junction = True
    return symlinks, junction


def _covers(base: Path, path: Path) -> bool:
    return path == base or path.is_relative_to(base)


def _forbidden_target(real: Path, project_real: Path, scan_roots: Iterable[Path]) -> bool:
    """ルート・ホーム・project・スキャンルート、またはそれらの祖先を指すか。"""
    if real.parent == real:
        return True
    home = _home()
    if home is not None and _covers(real, home):
        return True
    if _covers(real, project_real):
        return True
    for root in scan_roots:
        try:
            root_real = Path(root).resolve()
        except (OSError, RuntimeError):
            return True
        if _covers(real, root_real):
            return True
    return False


def _declared(real: Path, declared_dirs: Iterable[Path]) -> bool:
    for value in declared_dirs:
        try:
            base = Path(os.path.expanduser(os.fspath(value))).resolve()
        except (OSError, RuntimeError):
            continue
        if base.parent == base:
            continue  # ルートそのものの宣言は採らない
        if _covers(base, real):
            return True
    return False


def queue_link_is_user_made(
    project_dir: Path, queue: Path, *, declared_dirs: Iterable[Path] = ()
) -> bool:
    """queue までの道筋にある link が、利用者が作ったものと言えるか。

    symlink が無ければ True（実体か junction）。symlink があれば、その実体が ``declared_dirs``
    の中にあり、最初の symlink が git に追跡されていないときだけ True。
    """
    project_abs = _absolute(project_dir)
    queue_abs = _absolute(queue)
    try:
        symlinks, _junction = _route_links(project_abs, queue_abs)
    except ValueError:
        return False
    if not symlinks:
        return True
    try:
        real = queue_abs.resolve()
    except (OSError, RuntimeError):
        return False
    if not _declared(real, declared_dirs):
        return False
    if not _inside_git_work_tree(project_abs):
        return True
    # 最初の symlink より先は git から見えないので、最初の 1 つだけを確かめる。
    return _tracked_by_git(project_abs, symlinks[0]) is False


def trusted_queue_target(
    project_dir: Path, queue: Path, config: Config | None = None
) -> Path | None:
    """queue の実体を、書いてよい場所として足せるならその実体を返す（だめなら None）。

    実体が project の中なら、その実体を返す（project の中なので足しても範囲は広がらない）。
    ``config`` が無いときは、スキャンルートと宣言した場所を空として扱う（symlink は信じない）。
    """
    scan_roots = list(config.roots) if config is not None else []
    declared_dirs = list(getattr(config, "trusted_queue_dirs", []) or []) if config is not None else []
    try:
        real = Path(queue).resolve()
        project_real = Path(project_dir).resolve()
    except (OSError, RuntimeError):
        return None
    if real == project_real or project_real.is_relative_to(real):
        return None
    if real.is_relative_to(project_real):
        return real
    if _forbidden_target(real, project_real, scan_roots):
        return None
    try:
        symlinks, junction = _route_links(_absolute(project_dir), _absolute(queue))
    except ValueError:
        return None
    if not symlinks and not junction:
        return None  # どの link で外へ出たか分からない
    if not queue_link_is_user_made(Path(project_dir), Path(queue), declared_dirs=declared_dirs):
        return None
    return real
