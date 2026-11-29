"""作業 queue の link を、project の外へ書くときの基点として信じてよいかを決める。

queue（既定 ``docs/local``）を junction / symlink で repo の外へ出す使い方は正規。一方、clone した
リポジトリは symlink を commit できるので、queue の link が外を指していても、利用者が作った
ものとは限らない。外を指す queue の実体を「書いてよい場所」に足すのは、次をすべて満たすとき
だけにする。

- 実体が project 自身やその祖先ではない（祖先を指すと home 全体などが範囲に入る）。
- project から queue までの途中で最初に出会う symlink が、git に追跡されていない
  （clone で来たものではない）。junction は git が作れないので確かめない。
- project が git の作業ツリーの中にあり、git で追跡を確かめられないときは信じない。
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


def _absolute(path: Path) -> Path:
    return Path(os.path.abspath(os.path.normpath(os.fspath(path))))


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


def _tracked_by_git(project_dir: Path, path: Path) -> bool | None:
    """``path`` が git に追跡されていれば True。確かめられなければ None。"""
    rel = os.path.relpath(os.fspath(path), os.fspath(project_dir)).replace(os.sep, "/")
    try:
        result = subprocess.run(
            ["git", "-C", str(project_dir), "ls-files", "-z", "--", rel],
            capture_output=True,
            text=False,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return bool(result.stdout)


def _first_symlink(project_dir: Path, queue: Path) -> Path | None:
    """project から queue までの字面の道筋で、最初に出会う symlink（無ければ None）。"""
    rel = queue.relative_to(project_dir)
    current = project_dir
    for part in rel.parts:
        current = current / part
        if os.path.islink(current):
            return current
    return None


def queue_link_is_user_made(project_dir: Path, queue: Path) -> bool:
    """queue までの道筋にある symlink が、clone で来たものではないと言えるか。"""
    project_abs = _absolute(project_dir)
    queue_abs = _absolute(queue)
    try:
        link = _first_symlink(project_abs, queue_abs)
    except ValueError:
        return False
    if link is None:
        return True  # symlink が無い（実体か junction）
    if not _inside_git_work_tree(project_abs):
        return True  # git の外なら clone で来た link ではない
    # 最初の symlink より先は git から見えないので、最初の 1 つだけを確かめる。
    return _tracked_by_git(project_abs, link) is False


def trusted_queue_target(project_dir: Path, queue: Path) -> Path | None:
    """queue の実体を、書いてよい場所として足せるならその実体を返す（だめなら None）。

    実体が project の中なら、その実体を返す（project の中なので足しても範囲は広がらない）。
    """
    try:
        real = Path(queue).resolve()
        project_real = Path(project_dir).resolve()
    except (OSError, RuntimeError):
        return None
    if real == project_real or project_real.is_relative_to(real):
        return None
    if real.is_relative_to(project_real):
        return real
    if not queue_link_is_user_made(Path(project_dir), Path(queue)):
        return None
    return real
