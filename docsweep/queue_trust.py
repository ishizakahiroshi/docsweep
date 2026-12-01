"""作業 queue の link を、project の外へ書くときの基点として信じてよいかを決める。

queue（既定 ``docs/local``）を junction / symlink で repo の外へ出す使い方は正規。一方、clone や
コピーで来たリポジトリは symlink を持ち込めるので、queue の link が外を指していても、利用者が
作ったものとは限らない。外を指す queue の実体を「書いてよい場所」に足すのは、次をすべて満たす
ときだけにする（満たさなければ足さない）。

- 実体が、ファイルシステムのルート・ホーム・project・スキャンルートのどれでもなく、それらの
  祖先でもない（祖先を指すと home 全体などが範囲に入る）。
- project から queue までの道筋に symlink があるなら、その実体が利用者自身の
  ``~/.docsweep/config.yaml`` の ``trusted_queue_dirs`` で宣言した場所の中にある。project の
  ``.docsweep.yaml`` の宣言は読まない。
- 道筋が junction だけなら、宣言なしで信じるのは、queue が利用者の決めた場所（global config の
  ``work_dir``、無ければ既定の ``docs/local``）で、道筋に ``node_modules`` などの道具の置き場
  （scan が降りないフォルダ）が無いときだけ。git やコピーは junction を作れないが、npm / pnpm は
  リポジトリの ``package.json`` から ``node_modules`` の下に外を指す junction を作り、project の
  ``.docsweep.yaml`` の ``work_dir`` はその junction を queue に指せる。それ以外の junction は
  symlink と同じく宣言が要る。
- 最初の symlink が git に追跡されていない（clone で来たものではない）。project が git の作業
  ツリーの中にあり、git で確かめられないときは信じない。git には、ディスク上の実際の名前を
  大文字小文字を区別しない形で尋ねる（設定の字面と index の名前の大文字小文字が違っても当てる）。
- symlink も junction も無いのに実体が project の外にあるとき（ほかの種類の再解析点）は信じない。
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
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


# pathspec の読み方を変える環境変数（git を呼ぶときは外す。pathspec ごとの magic で決める）。
_PATHSPEC_ENV = (
    "GIT_LITERAL_PATHSPECS",
    "GIT_GLOB_PATHSPECS",
    "GIT_NOGLOB_PATHSPECS",
    "GIT_ICASE_PATHSPECS",
)


def _git_command(project_dir: Path, *args: str) -> list[str]:
    """リポジトリの設定からコマンドを動かさない形で git を呼ぶ引数。

    pathspec は :func:`_literal_pathspec` で字面どおりに読ませる（``[ab]`` などで判定をずらさせない）。
    """
    return [
        "git",
        "-c", "core.fsmonitor=false",
        "-c", f"core.hooksPath={os.devnull}",
        "-C", str(project_dir),
        *args,
    ]


def _literal_pathspec(rel: str) -> str:
    """字面どおり（glob を効かせず）、大文字小文字を区別せずに当てる pathspec。

    git の ``--literal-pathspecs`` は icase と併用できないので、pathspec ごとの magic で指定する。
    """
    return f":(literal,icase){rel}"


def _on_disk_rel(project_dir: Path, path: Path) -> str | None:
    """``path`` の project からの相対パスを、ディスク上の実際の名前で返す。

    各要素を親フォルダの一覧から（大文字小文字を区別せずに）探す。一覧に無い名前（8.3 の短い
    名前など、別名でしか届かないもの）や、候補が 2 つ以上あるときは None にする。
    """
    rel = os.path.relpath(os.fspath(path), os.fspath(project_dir))
    current = project_dir
    names: list[str] = []
    for part in Path(rel).parts:
        if part in ("", ".", ".."):
            return None
        try:
            with os.scandir(current) as it:
                entries = [entry.name for entry in it]
        except OSError:
            return None
        if part in entries:
            name = part
        else:
            matches = [e for e in entries if e.casefold() == part.casefold()]
            if len(matches) != 1:
                return None
            name = matches[0]
        names.append(name)
        current = current / name
    return "/".join(names) if names else None


def _tracked_by_git(project_dir: Path, path: Path) -> bool | None:
    """``path`` が git に追跡されていれば True、されていなければ False。確かめられなければ None。

    git にはディスク上の実際の名前を、大文字小文字を区別しない pathspec で尋ねる。出力が
    ちょうど ``path`` 1 件（大文字小文字は問わない）でないとき（その下の別のパスなど）は
    None にする（呼び出し側は信じない側に倒す）。
    """
    rel = _on_disk_rel(project_dir, path)
    if rel is None:
        return None
    env = {k: v for k, v in os.environ.items() if k.upper() not in _PATHSPEC_ENV}
    try:
        result = subprocess.run(
            _git_command(project_dir, "ls-files", "-z", "--", _literal_pathspec(rel)),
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
    entries = [e.decode("utf-8", "surrogateescape") for e in result.stdout.split(b"\0") if e]
    if len(entries) == 1 and entries[0].casefold() == rel.casefold():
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
    if not symlinks and not _junction_trusted_without_declaration(project_dir, queue, config):
        # 道具（npm など）が作った junction や、project の設定が選んだ queue の junction は、
        # symlink と同じく利用者の宣言があるときだけ信じる。
        return real if _declared(real, declared_dirs) else None
    if not queue_link_is_user_made(Path(project_dir), Path(queue), declared_dirs=declared_dirs):
        return None
    return real


@dataclass(frozen=True)
class LinkedQueueDoc:
    """スキャンルートの外へつないだ queue の中の文書と、その queue を宣言した project。"""

    project: Path  # 宣言元の project（スキャンが見つけた字面のパス）
    queue: Path  # project から見た queue の字面のパス（例: ``<project>/docs/local``）
    queue_real: Path  # queue の実体

    def logical(self, real: Path) -> Path:
        """実体のパスを、project から見た字面のパスへ置き換える。"""
        return self.queue / Path(real).relative_to(self.queue_real)


def _under_any_root(real: Path, config: Config) -> bool:
    for root in config.roots:
        try:
            root_real = Path(root).resolve()
        except (OSError, RuntimeError):
            continue
        if _covers(root_real, real):
            return True
    return False


def declared_linked_queue_doc(path: Path, config: Config | None) -> LinkedQueueDoc | None:
    """``path`` が、スキャンルートの外へつないだ信じてよい queue の中なら、その対応を返す。

    看板（Web）と MCP は、スキャンルートの中の文書だけを開いて書き換える。queue を junction /
    symlink でスキャンルートの外のフォルダへつないでいると、その文書は看板に出るのに開けない。
    そこで、次をすべて満たすときだけ、その文書も扱えるようにする（満たさなければ None）。

    - ``path`` の実体がスキャンルートの外にある（中なら今までどおりの判定に任せる）。
    - スキャンルートの中の project が、その実体を自分の queue（``work_dir``）として宣言している。
    - queue の実体が、利用者自身の ``~/.docsweep/config.yaml`` の ``trusted_queue_dirs`` で宣言した
      場所の中にある（junction でも宣言が要る。Web サーバーが書ける場所を、利用者が書いた先に限る）。
    - :func:`trusted_queue_target` がその実体を信じる（git に追跡された symlink、ルート・ホーム・
      project・スキャンルートやその祖先を指す link は信じない。undo・archive と同じ信じ方）。
    """
    if config is None:
        return None
    declared_dirs = list(getattr(config, "trusted_queue_dirs", []) or [])
    if not declared_dirs:
        return None
    try:
        real = Path(os.path.realpath(os.fspath(path)))
    except (OSError, ValueError):
        return None
    if _under_any_root(real, config):
        return None
    from .config import project_work_settings, resolve_work_dir
    from .scan import work_dir_aliases

    best: LinkedQueueDoc | None = None
    for root in config.roots:
        try:
            root_real = Path(root).resolve()
        except (OSError, RuntimeError):
            continue
        for queue_real, project in work_dir_aliases(root_real, config).items():
            if not _covers(queue_real, real):
                continue
            if best is not None and len(queue_real.parts) <= len(best.queue_real.parts):
                continue
            if not _declared(queue_real, declared_dirs):
                continue
            try:
                queue = resolve_work_dir(project, project_work_settings(project, config)[0])
            except (OSError, ValueError):
                continue
            if trusted_queue_target(project, queue, config) != queue_real:
                continue
            best = LinkedQueueDoc(project=project, queue=queue, queue_real=queue_real)
    return best


def _user_work_dir(config: Config | None) -> str:
    """利用者が決めた queue の場所（global config の ``work_dir``、無ければ既定）。"""
    from .config import DEFAULT_WORK_DIR

    if config is None:
        return DEFAULT_WORK_DIR
    base = getattr(config, "work_dir_base", None)
    if base is None:
        base = config.work_dir
    return str(base or DEFAULT_WORK_DIR)


def _junction_trusted_without_declaration(
    project_dir: Path, queue: Path, config: Config | None
) -> bool:
    """junction だけの道筋を、宣言なしで信じてよいか。

    queue が利用者の決めた場所（project の ``.docsweep.yaml`` では動かせない場所）で、道筋に
    scan が降りない道具の置き場（``node_modules`` など）が無いときだけ True。
    """
    from .config import resolve_work_dir
    from .scan import ALWAYS_SKIP_DIRS

    project_abs = _absolute(project_dir)
    queue_abs = _absolute(queue)
    try:
        expected = resolve_work_dir(project_abs, _user_work_dir(config))
    except ValueError:
        return False
    if os.path.normcase(os.fspath(expected)) != os.path.normcase(os.fspath(queue_abs)):
        return False
    try:
        parts = queue_abs.relative_to(project_abs).parts
    except ValueError:
        return False
    skip = {name.casefold() for name in ALWAYS_SKIP_DIRS}
    return not any(part.casefold() in skip for part in parts)
