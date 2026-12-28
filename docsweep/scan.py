"""再帰スキャン: 除外ルール（.gitignore 準拠＋独自 ignore グロブ＋archive 自身は常に除外）。

完全な .gitignore セマンティクスではなく、行パターンを相対 POSIX パス／basename に
fnmatch する best-effort 実装（v0.1.0）。プロジェクト＝スキャンルート直下のディレクトリ。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from fnmatch import fnmatch
from pathlib import Path

from .config import (
    Config,
    TypeDef,
    archive_partition_for_project,
    archive_route_for_project,
    project_work_settings,
    release_tracking_for_project,
    resolve_work_dir,
)
from .detect import Detection, detect_status, extract_summary
from .i18n import t
from .models import FileRecord
from .secrets_guard import high_confidence_hits, scan_secrets

# 常に除外するディレクトリ名。
# docsweep 自身の生成物（INDEX.md / moves.jsonl）を再スキャンしないよう .docsweep も除外。
ALWAYS_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".ruff_cache", ".pytest_cache", ".docsweep"}


@dataclass
class ScannedDoc:
    record: FileRecord
    detection: Detection
    type_def: TypeDef | None
    text: str


# frontmatter 矛盾 warning のプロセス内 dedup（(path, message) 単位で 1 回だけ stderr へ）。
_WARNED_ONCE: set[tuple[str, str]] = set()
_RELEASE_ARCHIVE_BUCKET_RE = re.compile(
    r"^(?:v)?\d+(?:\.\d+)?(?:\.x)?$|^\d{4}-Q[1-4]$",
    re.IGNORECASE,
)


def _read_gitignore(root: Path) -> list[str]:
    gi = root / ".gitignore"
    if not gi.is_file():
        return []
    patterns: list[str] = []
    for line in gi.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("!"):
            continue
        patterns.append(line.rstrip("/"))
    return patterns


def _is_ignored(rel_posix: str, name: str, patterns: list[str]) -> bool:
    for pat in patterns:
        p = pat.lstrip("/")
        if fnmatch(name, p) or fnmatch(rel_posix, p) or fnmatch(rel_posix, f"{p}/*") or fnmatch(rel_posix, f"*/{p}/*"):
            return True
    return False


def _age_days(mtime: float) -> int:
    now = datetime.now(timezone.utc).timestamp()
    return max(0, int((now - mtime) // 86400))


def _is_work_queue_path(
    path: Path,
    root: Path,
    config: Config,
    cache: dict[Path, Path],
    aliases: dict[Path, Path] | None = None,
) -> bool:
    """.gitignore 済みでも、設定済み private queue は brief/triage の対象に残す。"""
    try:
        project_root = detect_project_root(
            path if path.is_dir() else path.parent, root, config.project_markers, cache, aliases
        )
        queue = resolve_work_dir(project_root, project_work_settings(project_root, config)[0])
        path_abs = path.resolve()
        queue_abs = queue.resolve()
        return (
            path_abs == queue_abs
            or path_abs.is_relative_to(queue_abs)
            or queue_abs.is_relative_to(path_abs)
        )
    except (OSError, ValueError):
        return False


def _is_followable_queue_link(
    path: Path,
    root: Path,
    config: Config,
    cache: dict[Path, Path],
    aliases: dict[Path, Path] | None = None,
) -> bool:
    """ディレクトリ symlink のうち、中へ降りてよいのは設定済み queue の link そのものだけ。

    os.walk は既定で symlink の中へ降りないが、Windows の junction は symlink 扱いされないので
    降りる。queue を repo の外へ逃がす構成を Linux / macOS の symlink でも同じに扱うため、
    queue の link だけを辿る（workspace migration・closeout と同じ範囲）。ほかの symlink まで
    辿ると、link のループや repo の外の大きな木を拾うので辿らない。
    """
    try:
        project_root = detect_project_root(
            path.parent, root, config.project_markers, cache, aliases
        )
        queue = resolve_work_dir(project_root, project_work_settings(project_root, config)[0])
        if os.path.normcase(os.path.abspath(queue)) != os.path.normcase(os.path.abspath(path)):
            return False
        # 自分の祖先を指す link は、辿ると同じ木を際限なく回る。
        target = path.resolve()
        parent = path.parent.resolve()
        return not (parent == target or parent.is_relative_to(target))
    except (OSError, RuntimeError, ValueError):
        return False


def _dir_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _project_archive_dirs(project_root: Path, config: Config) -> tuple[set[str], set[str]]:
    """プロジェクト自身の設定で決まる archive の場所を返す（降りないフォルダ, 版の箱が並ぶ親）。

    archive 先はプロジェクトごとに違うので、起動時に読んだ設定の名前だけで除くと、移した文書を
    次の走査でまた拾う。別のプロジェクトの同じ名前のフォルダを落とさないよう、実際のパスで持つ。
    作業 queue を含む場所（``archive_dir: docs`` など）は除かない。queue ごと見えなくなるため。
    移す段階で拒む場所（``../other/docs/local`` のように project の外を指す設定）も除かない。
    clone した他人の設定ひとつで、別のプロジェクトの文書が一覧から消えるため。
    """
    from .engine import check_archive_route

    try:
        route = archive_route_for_project(project_root, config)
        if route.source.startswith("explicit_"):
            check_archive_route(project_root, route, config)
        archive_dir = route.archive_dir
        queue = resolve_work_dir(project_root, project_work_settings(project_root, config)[0])
        by_release = (
            release_tracking_for_project(config, project_root).enabled
            and archive_partition_for_project(config, project_root) == "release"
        )
    except (OSError, ValueError):
        return set(), set()  # 壊れた設定は、文書を移す段階で失敗として出る
    versioned = bool(
        _RELEASE_ARCHIVE_BUCKET_RE.fullmatch(archive_dir.replace("\\", "/").rstrip("/").split("/")[-1])
    )
    target = project_root / archive_dir
    if versioned and by_release:
        target = target.parent
    skip: set[str] = set()
    box_parents: set[str] = set()
    # queue を link で外へ出しているときは、字面と実体のどちらかが中にあれば queue を含む場所。
    queues = (queue, queue.resolve())
    for base in (target, target.resolve()):
        base = Path(os.path.abspath(base))
        if not any(queue_dir.is_relative_to(base) for queue_dir in queues):
            skip.add(_dir_key(base))
        if versioned and not by_release:
            box_parents.add(_dir_key(base.parent))
    return skip, box_parents


def named_project_bases(config: Config) -> list[Path]:
    """``--project-dir`` で名指しされたフォルダと、その作業 queue の実体。名指しが無ければ空。"""
    named = config.only_project
    if named is None:
        return []
    bases = [named.resolve()]
    try:
        queue = resolve_work_dir(named, project_work_settings(named, config)[0]).resolve()
    except (OSError, RuntimeError, ValueError):
        return bases
    if not queue.is_relative_to(bases[0]):
        bases.append(queue)
    return bases


def is_in_bases(value: str | Path, bases: list[Path]) -> bool:
    try:
        path = Path(value).resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    return any(path.is_relative_to(base) for base in bases)


def limit_to_project(config: Config, project_dir: Path, *, explicit_roots: bool) -> None:
    """``--project-dir`` で名指しされたフォルダだけを対象にする。

    スキャンルートは変えない（移動の記録と INDEX の場所が変わり、``--project-dir`` の無い ``undo`` で
    戻せなくなるため）。設定の roots に入っていないフォルダだけは、それ自身をルートにする。
    ``--root`` などで無関係な場所も明示されたときは、明示されたほうを対象にし、``--project-dir`` は
    設定を読む場所としてだけ使う。
    """
    config.only_project = Path(os.path.abspath(project_dir))
    if explicit_roots:
        if _scan_starts(config):
            return
        bases = named_project_bases(config)
        if not any(base.is_relative_to(Path(root).resolve()) for root in config.roots for base in bases):
            config.only_project = None
            return
    elif any(start.is_relative_to(config.only_project.resolve()) for _root, start in _scan_starts(config)):
        return
    config.roots = [config.only_project.resolve()]


def _scan_starts(config: Config) -> list[tuple[Path, Path]]:
    """``(スキャンルート, 歩き始める場所)``。名指しされたフォルダと重ならないルートは入れない。

    queue を共有フォルダへ link で出していて、その共有フォルダもルートに入っているときは、名指しされた
    フォルダのほうから入る。実体の側から入ると、別のプロジェクトの文書と読んで archive 先を誤る。
    """
    roots = [Path(root).resolve() for root in config.roots]
    bases = named_project_bases(config)
    if not bases:
        return [(root, root) for root in roots]
    named = bases[0]
    starts = [
        (root, root if root.is_relative_to(named) else named)
        for root in roots
        if root.is_relative_to(named) or named.is_relative_to(root)
    ]
    return starts or [(root, root) for root in roots if is_in_bases(root, bases)]


def _archive_names(config: Config) -> set[str]:
    """走査で中へ降りない archive フォルダの名前。"""
    # 枝刈り対象 archive ディレクトリ名。グローバル＋全 type 別 archive_dir の「末尾セグメント」を
    # 集合化する。ネスト指定（例 "docs/archive"）は末尾 "archive" だけを刈り、中間の "docs"
    # ツリー全体を誤って消さない。各プロジェクトの archive/ は任意の深さに出るため basename 判定。
    # 「archive」という名前は、設定がどうであっても除く（archive 先を変えたあとの古い archive も拾わない）。
    archive_names = {"archive"}
    # project の設定を起動時に読んだ場合も、その保管先は _project_archive_dirs のパスで除く。
    global_dir = config.archive_dir if config.archive_dir_from_global or not config.archive_dir_explicit else None
    for ad in (global_dir, *(type_def.archive_dir for type_def in config.types)):
        if ad:
            seg = ad.strip("/").split("/")
            if seg and seg[-1]:
                archive_names.add(seg[-1])
                # A legacy release config may point at archive/v0.9.x while
                # older buckets remain beside it.  In release mode the stable
                # parent is the real archive root, so prune that parent too.
                if (
                    len(seg) > 1
                    and (config.archive_partition == "release" or config.release_tracking.enabled)
                    and _RELEASE_ARCHIVE_BUCKET_RE.fullmatch(seg[-1])
                ):
                    archive_names.add(seg[-2])
    return archive_names


def _archive_filter(project_root: Path, config: Config) -> Callable[[Path], bool]:
    """単一プロジェクトの走査で、保管先の入口を scan_root と同じ規則で除く。"""
    names = _archive_names(config)
    archive_paths, box_parents = _project_archive_dirs(project_root, config)

    def is_archive(path: Path) -> bool:
        return (
            path.name in names or _dir_key(path) in archive_paths
            or (_dir_key(path.parent) in box_parents and bool(_RELEASE_ARCHIVE_BUCKET_RE.fullmatch(path.name)))
        )

    return is_archive


def _is_in_archive(folder: Path, project_root: Path, root: Path, config: Config) -> bool:
    """``folder`` が ``project_root`` の archive か、その中か（``scan_root`` の枝刈りと同じ規則）。"""
    is_archive = _archive_filter(project_root, config)
    for path in (folder, *folder.parents):
        if path in (project_root, root):
            return False
        if is_archive(path):
            return True
    return False


def _is_skipped_by_scan(folder: Path, root: Path, config: Config) -> bool:
    """``root`` から歩いたとき、``folder`` の手前で枝刈りされて届かないか（``scan_root`` と同じ規則）。"""
    skip_names = ALWAYS_SKIP_DIRS | _archive_names(config)
    patterns = list(config.ignore)
    if config.use_gitignore:
        patterns += _read_gitignore(root)
    parts = folder.relative_to(root).parts
    return any(
        name in skip_names
        or (
            _is_ignored("/".join(parts[:depth]), name, patterns)
            and not _is_work_queue_path(root.joinpath(*parts[:depth]), root, config, {})
        )
        for depth, name in enumerate(parts, 1)
    ) or any(
        _is_in_archive(folder, parent, root, config) for parent in folder.parents
        if parent.is_relative_to(root) and any((parent / m).exists() for m in config.project_markers)
    )


def scan_root(
    root: Path,
    config: Config,
    *,
    start: Path | None = None,
    aliases: dict[Path, Path] | None = None,
) -> list[ScannedDoc]:
    """1 つのスキャンルート配下を走査し ScannedDoc のリストを返す。

    ``start`` を渡すと、その中だけを歩く（プロジェクトの判定は ``root`` を渡したときと同じ）。
    ``aliases`` を省くと、``root`` の下の全プロジェクトの queue の実体を調べる。
    """
    root = root.resolve()
    if not root.is_dir():
        return []

    archive_names = _archive_names(config)
    base_patterns = list(config.ignore)
    if config.use_gitignore:
        base_patterns += _read_gitignore(root)

    docs: list[ScannedDoc] = []
    proj_cache: dict[Path, Path] = {}
    if aliases is None:
        aliases = work_dir_aliases(root, config)
    # archive の中のフォルダから歩いても、archive 済みの文書は対象にしない。
    if start is not None and start != root and _is_in_archive(
        start, detect_project_root(start, root, config.project_markers, proj_cache, aliases), root, config
    ):
        return []
    archive_paths: set[str] = set()
    box_parents: set[str] = set()

    def _add_project(project_root: Path) -> None:
        skip, parents = _project_archive_dirs(project_root, config)
        archive_paths.update(skip)
        box_parents.update(parents)

    # queue の実体（link の先）は、宣言したプロジェクトより先に歩くことがある。
    for declared in aliases.values():
        _add_project(declared)
    markers = set(config.project_markers)
    # 途中から歩くときは通らない、上のフォルダのプロジェクトの archive 先も除く。
    for parent in (start or root).parents:
        if not parent.is_relative_to(root):
            break
        if any((parent / marker).exists() for marker in markers):
            _add_project(parent)
    # followlinks=True でも、下の枝刈りで queue 以外の symlink を落とすので、降りる symlink は queue だけ。
    for dirpath, dirnames, filenames in os.walk(start or root, followlinks=True):
        cur = Path(dirpath)
        rel_dir = cur.relative_to(root).as_posix()
        if not markers.isdisjoint(dirnames) or not markers.isdisjoint(filenames):
            _add_project(cur)
        in_box_parent = bool(box_parents) and _dir_key(cur) in box_parents

        # ディレクトリ枝刈り（archive・常時除外・queue 以外の symlink・ignore）。
        pruned: list[str] = []
        for d in dirnames:
            if d in ALWAYS_SKIP_DIRS or d in archive_names:
                continue
            child_rel = f"{rel_dir}/{d}".lstrip("/") if rel_dir != "." else d
            child_path = cur / d
            if archive_paths and _dir_key(child_path) in archive_paths:
                continue
            # 版の箱（v0.2.x）を archive 先にしているとき、隣の古い版の箱も archive 済み。
            if in_box_parent and _RELEASE_ARCHIVE_BUCKET_RE.fullmatch(d):
                continue
            if os.path.islink(child_path) and not _is_followable_queue_link(
                child_path, root, config, proj_cache, aliases
            ):
                continue
            if _is_ignored(child_rel, d, base_patterns) and not _is_work_queue_path(
                child_path, root, config, proj_cache, aliases
            ):
                continue
            pruned.append(d)
        dirnames[:] = pruned

        for fn in filenames:
            # .md / .html を対象拡張子とする。type 判定は filename pattern（config.match_type）
            # で行うため、命名規約に合わない .md/.html（LICENSE・README・LP 等）は自然に除外される。
            if not (fn.endswith(".md") or fn.endswith(".html") or fn.endswith(".htm")):
                continue
            fpath = cur / fn
            rel = fpath.relative_to(root).as_posix()
            if _is_ignored(rel, fn, base_patterns) and not _is_work_queue_path(
                fpath, root, config, proj_cache, aliases
            ):
                continue
            type_def = config.match_type(fn)
            # 命名規約（plan_*.md / mockup_*.html 等の type パターン）に一致しないファイルは
            # docsweep の管理対象外。拾わない（プロジェクトの LP や README を巻き込まない）。
            if type_def is None:
                continue
            project_root = detect_project_root(
                cur, root, config.project_markers, proj_cache, aliases
            )
            doc = _build_doc(fpath, root, config, type_def, project_root)
            if doc is not None:
                docs.append(doc)
    return docs


def _iter_project_roots(root: Path, config: Config) -> list[Path]:
    """スキャンルート配下の「project marker を持つディレクトリ」を列挙する。

    ファイルは読まずディレクトリだけを辿る（marker の ``exists()`` 判定のみ）。
    入れ子リポジトリがあるため、marker を見つけても配下の走査は止めない。
    """
    found: list[Path] = []
    for dirpath, dirnames, _filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in ALWAYS_SKIP_DIRS]
        cur = Path(dirpath)
        if any((cur / m).exists() for m in config.project_markers):
            found.append(cur)
    return found


def build_work_dir_aliases(root: Path, config: Config) -> dict[Path, Path]:
    """「work_dir の実体パス → それを宣言したプロジェクトルート」の対応を作る。

    ``docs/local`` を junction / symlink でリポジトリ外へ逃がしている構成では、
    実体パスから上へ辿っても元のリポジトリには戻れない。marker が 1 つも見つからないと
    ``detect_project_root`` はスキャンルート直下の先頭セグメントへフォールバックするため、
    **別プロジェクトの持ち物として黙って登録されてしまう**（cwd 判定は実体ディレクトリを
    見るので別名になり、``brief`` が警告なしで 0 件を返す）。

    work_dir は「そのプロジェクトの作業キュー」と宣言済みの設定なので、実体側から
    プロジェクトへ引き戻す対応表をここで作り、判定の入口で優先する。
    """
    aliases: dict[Path, Path] = {}
    conflicts: set[Path] = set()
    for proj in _iter_project_roots(root, config):
        try:
            work_dir_name = project_work_settings(proj, config)[0]
            work_dir = resolve_work_dir(proj, work_dir_name)
        except (OSError, ValueError):
            continue
        try:
            if not work_dir.exists():
                continue
            real = work_dir.resolve()
            proj_real = proj.resolve()
        except OSError:
            continue
        if real == work_dir:
            continue  # junction / symlink ではない（実体がそのまま）
        try:
            real.relative_to(proj_real)
            continue  # 実体がプロジェクト内に収まっているなら引き戻す必要がない
        except ValueError:
            pass
        prev = aliases.get(real)
        if prev is not None and prev != proj:
            # 同じ実体を 2 つのプロジェクトが work_dir として宣言している。
            # どちらが正しいか機械には決められないので、黙って片方を採らず両方外す。
            conflicts.add(real)
            continue
        aliases[real] = proj
    for real in conflicts:
        aliases.pop(real, None)
    return aliases


# (root, project_markers, グローバル work_dir) 単位の alias キャッシュ。
# sync_index は 1 ファイルごとに detect_project_for_path を呼ぶため、毎回列挙すると走査が二乗になる。
_ALIAS_CACHE: dict[tuple[str, tuple[str, ...], str], dict[Path, Path]] = {}


def clear_work_dir_alias_cache() -> None:
    """alias キャッシュを捨てる（テスト・設定変更後の再計算用）。"""
    _ALIAS_CACHE.clear()


def work_dir_aliases(root: Path, config: Config) -> dict[Path, Path]:
    """``build_work_dir_aliases`` のキャッシュ付き入口。"""
    key = (root.as_posix(), tuple(config.project_markers), str(config.work_dir))
    cached = _ALIAS_CACHE.get(key)
    if cached is None:
        cached = build_work_dir_aliases(root, config)
        _ALIAS_CACHE[key] = cached
    return cached


def linked_work_queues(root: Path, config: Config) -> list[Path]:
    """``root`` の下にある、中へ降りてよい queue のディレクトリ symlink（字面のパス）を返す。

    ``Path.rglob`` の ``**`` も os.walk と同じく既定で symlink の中へ降りない。archive を
    ``rglob`` で探す処理（export・resurrect）は、この一覧の中を別に探す。判定は scan と同じ
    ``_is_followable_queue_link``。junction は symlink 扱いされず既定で辿られるので含めない。
    """
    cache: dict[Path, Path] = {}
    aliases = work_dir_aliases(root, config)
    links: list[Path] = []
    for project_root in _iter_project_roots(root, config):
        try:
            queue = resolve_work_dir(project_root, project_work_settings(project_root, config)[0])
        except (OSError, ValueError):
            continue
        if os.path.islink(queue) and _is_followable_queue_link(queue, root, config, cache, aliases):
            links.append(queue)
    return links


def _alias_project(aliases: dict[Path, Path] | None, start_dir: Path) -> Path | None:
    """``start_dir`` が work_dir の実体配下なら、宣言元プロジェクトを返す。"""
    if not aliases:
        return None
    best_key: Path | None = None
    best_proj: Path | None = None
    for real, proj in aliases.items():
        if start_dir == real or start_dir.is_relative_to(real):
            if best_key is None or len(real.parts) > len(best_key.parts):
                best_key, best_proj = real, proj
    return best_proj


def detect_project_root(
    start_dir: Path,
    root: Path,
    markers: list[str],
    cache: dict[Path, Path],
    aliases: dict[Path, Path] | None = None,
) -> Path:
    """プロジェクト境界を判定する。

    まず work_dir の実体パス（junction / symlink 解決後）に一致すれば、その work_dir を
    宣言したプロジェクトへ引き戻す。一致しなければファイルのフォルダから上へ辿り、
    ``markers``（既定 .git/.docsweep.yaml/package.json/pyproject.toml）のいずれかを持つ
    最寄りの祖先をプロジェクトとする。スキャンルートより上へは辿らない。見つからなければ
    ルート直下の先頭セグメントへフォールバック。

    フォルダ構成（docs/local 等）を一切決め打ちせず、開発者が既に定義済みの実体で判定する。
    """
    if start_dir in cache:
        return cache[start_dir]

    aliased = _alias_project(aliases, start_dir)
    if aliased is not None:
        cache[start_dir] = aliased
        return aliased

    chain: list[Path] = []
    cur = start_dir
    found: Path | None = None
    while True:
        chain.append(cur)
        if any((cur / m).exists() for m in markers):
            found = cur
            break
        if cur == root:
            break
        parent = cur.parent
        if parent == cur:
            break
        cur = parent

    if found is None:
        rel = start_dir.relative_to(root)
        found = (root / rel.parts[0]) if rel.parts else root

    for d in chain:
        cache[d] = found
    return found


def detect_project_for_path(
    path: Path, config: Config, *, scope_roots: list[Path] | None = None,
) -> Path | None:
    """``path`` が属する設定済みプロジェクトルートを返す。

    索引作成時と brief/activity の cwd 判定で同じ project_id を使うための共通入口。
    設定されたスキャン範囲外は ``None`` とし、無関係な親リポジトリを project と誤認しない。
    """
    candidate = path.resolve()
    roots: list[Path] = []
    for raw_root in scope_roots if scope_roots is not None else config.roots:
        root = Path(raw_root).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            continue
        roots.append(root)
    if not roots:
        return None

    # 入れ子の root がある場合は、もっとも近い（長い）方を境界にする。
    root = max(roots, key=lambda p: len(p.parts))
    start_dir = candidate if candidate.is_dir() else candidate.parent
    return detect_project_root(
        start_dir, root, config.project_markers, {}, work_dir_aliases(root, config)
    )


def _build_doc(
    fpath: Path, root: Path, config: Config, type_def: TypeDef | None, project_root: Path
) -> ScannedDoc | None:
    try:
        text = fpath.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    sm = config.state_model
    det = detect_status(text=text, filename=fpath.name, sm=sm, _type=type_def)

    summary = None
    if type_def is not None and type_def.summary_section:
        summary = extract_summary(text, type_def.summary_section)

    stat = fpath.stat()
    age = _age_days(stat.st_mtime)
    state = sm.by_key(det.state_key) if det.state_key else None
    sensitive = bool(high_confidence_hits(scan_secrets(text)))

    # 型矛盾は warn として stderr へ出す（自動上書きしない）。
    # plan_okf-adoption_2026-06-29.md C1 の方針: 矛盾を可視化するが直さない。
    # 同一 (path, warning) はプロセス内 1 回だけ出す。Web UI (serve) は描画のたびに
    # run_scan を呼ぶため、毎回出すと同じ warning がログを埋める（2026-07-03 実測）。
    # 矛盾自体は needs_fix フラグとして UI にも出続けるので、抑制しても見落とさない。
    if det.frontmatter_warnings:
        import sys
        for w in det.frontmatter_warnings:
            key = (fpath.resolve().as_posix(), w)
            if key in _WARNED_ONCE:
                continue
            _WARNED_ONCE.add(key)
            print(f"warning: {fpath}: {w}", file=sys.stderr)

    record = FileRecord(
        path=fpath.resolve().as_posix(),
        project=project_root.name,
        project_root=project_root.resolve().as_posix(),
        type=type_def.name if type_def else None,
        state=det.state_key,
        state_label=det.state_label,
        state_source=det.source,
        title=det.title,
        summary=summary,
        mtime=stat.st_mtime,
        age_days=age,
        archivable=bool(state and state.archive),
        auto_movable=bool(state and state.auto_move),
        due=det.due,
        due_parse_error=det.due_parse_error,
        target_release=det.target_release,
        released_in=det.released_in,
        tags=list(det.tags),
        owner=det.owner,
        review_status=det.review_status,
        related=list(det.related),
        docsweep_parent=det.docsweep_parent,
        last_reviewed=det.last_reviewed,
        docsweep_policy=det.docsweep_policy,
        docsweep_state=det.docsweep_state,
        okf_status=det.okf_status,
        sensitive=sensitive,
    )
    return ScannedDoc(record=record, detection=det, type_def=type_def, text=text)


def scan(config: Config) -> list[ScannedDoc]:
    docs: list[ScannedDoc] = []
    seen: set[str] = set()
    for root, start in _scan_starts(config):
        for d in scan_root(root, config, start=start):
            if d.record.path in seen:
                continue
            seen.add(d.record.path)
            docs.append(d)
    _disambiguate_project_ids(docs)
    return docs


# ===================================================================
# C1 (wings): SQLite 索引への差分同期
# ===================================================================


@dataclass
class SyncStats:
    """sync_index の戻り値。run/JSON 出力にそのまま使える形式。"""

    projects: int = 0
    files_total: int = 0
    files_added: int = 0
    files_updated: int = 0
    files_unchanged: int = 0
    files_deleted: int = 0
    # C4 (bloat-mitigation): --prune-projects で削除された孤児 projects の件数。
    # フラグ無し時は常に 0（一時的な search_paths 変更で誤削除しない安全側のため）。
    projects_removed: int = 0


def _project_remote_url(project_root: Path) -> str | None:
    """``git remote get-url origin`` の URL を返す（取れなければ None）。

    ``projects.remote_url`` を埋めるためだけの補助。通常の **project_id の採番には
    使わない** — 索引の project 単位は ``FileRecord.project``（= ``project_root.name``）
    に揃え、同名 root の衝突時だけ root hash を付ける。

    ``.git`` を持たないディレクトリでは git を呼ばない。呼ぶと ``git -C`` が上位へ
    遡って親リポジトリの remote を拾い、monorepo 内のサブプロジェクトに親の URL が
    付いてしまう。
    """
    if not (project_root / ".git").exists():
        return None

    import subprocess

    try:
        result = subprocess.run(
            ["git", "-C", str(project_root), "remote", "get-url", "origin"],
            capture_output=True, text=True, timeout=3,
        )
        if result.returncode == 0:
            return result.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _project_root_key(root: Path) -> str:
    """project root の比較・hash 用の OS 依存しない正規形を返す。"""
    try:
        resolved = root.resolve()
    except OSError:
        resolved = Path(os.path.abspath(os.fspath(root)))
    return os.path.normcase(os.path.normpath(resolved.as_posix()))


def _disambiguated_project_id(
    basename: str,
    root_key: str,
    occupied: set[str],
    reserved: set[str],
) -> str:
    """同名 root 用の、順序に依存しない project_id を作る。"""
    digest = hashlib.sha256(root_key.encode("utf-8")).hexdigest()
    for width in (12, 16, 24, 32, 64):
        candidate = f"{basename}@{digest[:width]}"
        if candidate not in occupied and candidate not in reserved:
            return candidate
    # SHA-256 の full digest が既存 ID と衝突する可能性は現実上ないが、完全に
    # 想定外の DB でも同じ root を上書きしないよう最後の suffix を確保する。
    counter = 2
    candidate = f"{basename}@{digest}"
    while candidate in occupied or candidate in reserved:
        candidate = f"{basename}@{digest}-{counter}"
        counter += 1
    return candidate


def _assign_project_ids(
    root_groups: dict[str, tuple[str, Path, list[ScannedDoc]]],
    existing_projects: dict[str, str] | None = None,
) -> dict[str, str]:
    """root ごとの文書群へ project_id を割り当てる。

    basename が一意なら従来どおり basename を維持する。同名 root がある時は、
    既存 DB の ``root_path`` に対応する ID を優先し、初回は root の正規形を
    lexicographic に並べて bare basename の担当を決める。したがって入力 root の
    順序や os.walk の順序で identity が変わらない。
    """
    existing_projects = existing_projects or {}
    existing_by_root: dict[str, list[str]] = {}
    for existing_id, raw_root in existing_projects.items():
        if not raw_root:
            continue
        existing_by_root.setdefault(
            _project_root_key(Path(raw_root)), []
        ).append(existing_id)
    for ids in existing_by_root.values():
        ids.sort()

    by_basename: dict[str, list[str]] = {}
    for root_key, (basename, _root, _docs) in root_groups.items():
        by_basename.setdefault(basename, []).append(root_key)

    # 生成した suffix が別プロジェクトの通常 basename と同じになるのを避ける。
    reserved_bare = {
        basename for basename, root_keys in by_basename.items() if len(root_keys) == 1
    }
    assigned: dict[str, str] = {}
    occupied: set[str] = set()

    for basename in sorted(by_basename):
        root_keys = sorted(by_basename[basename])
        if len(root_keys) == 1:
            project_id = basename
            assigned[root_keys[0]] = project_id
            occupied.add(project_id)
            continue

        existing_ids_by_root = {
            root_key: [
                project_id for project_id in existing_by_root.get(root_key, [])
                if project_id == basename or project_id.startswith(f"{basename}@")
            ]
            for root_key in root_keys
        }
        bare_root = next(
            (
                root_key for root_key in root_keys
                if basename in existing_ids_by_root[root_key]
            ),
            root_keys[0],
        )

        for root_key in root_keys:
            candidates = existing_ids_by_root[root_key]
            assigned_id: str | None = None
            if root_key == bare_root and basename not in occupied:
                assigned_id = basename
            else:
                assigned_id = next(
                    (
                        candidate for candidate in candidates
                        if candidate != basename
                        and candidate not in occupied
                        and candidate not in reserved_bare
                    ),
                    None,
                )
                if assigned_id is None:
                    assigned_id = _disambiguated_project_id(
                        basename, root_key, occupied, reserved_bare
                    )
            assert assigned_id is not None
            assigned[root_key] = assigned_id
            occupied.add(assigned_id)
    return assigned


def _group_scanned_docs(
    docs: list[ScannedDoc],
    existing_projects: dict[str, str] | None = None,
) -> dict[str, tuple[Path, list[ScannedDoc]]]:
    """文書を project root 単位に束ね、必要なら project_id を再付番する。"""
    root_groups: dict[str, tuple[str, Path, list[ScannedDoc]]] = {}
    for doc in docs:
        rec = doc.record
        project_root = Path(rec.project_root).resolve()
        root_key = _project_root_key(project_root)
        entry = root_groups.get(root_key)
        if entry is None:
            root_groups[root_key] = (
                rec.project or project_root.name,
                project_root,
                [doc],
            )
        else:
            entry[2].append(doc)

    project_ids = _assign_project_ids(root_groups, existing_projects)
    groups: dict[str, tuple[Path, list[ScannedDoc]]] = {}
    for root_key, (_basename, project_root, project_docs) in root_groups.items():
        project_id = project_ids[root_key]
        for doc in project_docs:
            doc.record.project = project_id
        groups[project_id] = (project_root, project_docs)
    return groups


def _disambiguate_project_ids(docs: list[ScannedDoc]) -> None:
    """索引を使わない scan fallback にも同じ同名 root 分離を適用する。"""
    _group_scanned_docs(docs)


def _expand_search_paths(config: Config) -> list[Path]:
    """``projects.search_paths`` のグロブパターンを展開し実在ディレクトリのみ返す。

    search_paths 未設定なら ``roots`` をフォールバックとして使う（後方互換）。
    """
    import glob

    raw: list[str] = list(config.search_paths) if config.search_paths else []
    expanded: list[Path] = []
    seen: set[Path] = set()

    for pat in raw:
        # 環境変数 / ~ を展開してからグロブ展開
        pattern = os.path.expandvars(os.path.expanduser(str(pat)))
        for hit in glob.glob(pattern):
            cand = Path(hit).resolve()
            if cand.is_dir() and cand not in seen:
                seen.add(cand)
                expanded.append(cand)

    # フォールバック: search_paths 未設定なら roots を使う
    if not expanded:
        for r in config.roots:
            cand = Path(r).resolve()
            if cand.is_dir() and cand not in seen:
                seen.add(cand)
                expanded.append(cand)

    # exclude グロブで除外
    if config.search_exclude:
        filtered: list[Path] = []
        for candidate in expanded:
            posix = candidate.as_posix()
            if any(fnmatch(posix, pat) for pat in config.search_exclude):
                continue
            filtered.append(candidate)
        expanded = filtered

    return expanded


def _body_sha(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def _rel_for_index(abs_path: str, root: Path) -> str:
    """索引に入れる rel_path を求める（``root`` は原則プロジェクトルート）。

    ``FileRecord.path`` は ``fpath.resolve()`` 済みなので、root 配下に junction /
    symlink があるとリンク先の実体パス（root の外）に解決される。例えば
    ``D:/dev/kb`` が別ドライブ配下への junction だと ``relative_to(D:/dev)`` は (doxguard: allow D:/dev ) (secrets-scan: allow)
    ValueError になり、以前は sync_index がその場で落ちて索引が不完全なまま
    残っていた。

    root 相対が取れない場合は実体の絶対パスをそのまま識別子に使う。
    ``UNIQUE(project_id, rel_path)`` の一意性は保たれ、表示や移送に使う絶対パスは
    別列 ``abs_path`` が持つため実害はない。同名 basename のリポが 2 つ同じ
    project_id に落ちた場合も、片方はこのフォールバックで絶対パス識別子になり
    互いを上書きしない。
    """
    p = Path(abs_path)
    try:
        return p.relative_to(root).as_posix()
    except ValueError:
        return p.as_posix()


def _is_within(path: Path, roots: list[Path]) -> bool:
    """``path`` が ``roots`` のいずれかの配下（または一致）かを返す。

    「今回のスキャンがそのプロジェクトを実際にカバーしたか」の判定に使う。
    カバーされていたのに 1 件も見つからなければ、そのプロジェクトの索引行は
    すべて消えたものとして削除できる。判定できない場合は False（＝消さない安全側）。
    """
    for r in roots:
        try:
            path.relative_to(r)
            return True
        except ValueError:
            continue
    return False


def _write_project_rows(
    conn: sqlite3.Connection,
    project_id: str,
    project_root: Path,
    docs: list[ScannedDoc],
    *,
    stats: SyncStats,
    now_iso: str,
    full: bool = False,
) -> set[str]:
    """1 つのプロジェクトの文書を索引へ書く。索引にあるのに ``docs`` に無かった rel_path を返す。"""
    from . import index as db

    db.upsert_project(
        conn, project_id, project_root.as_posix(),
        _project_remote_url(project_root), now_iso,
    )
    stats.projects += 1

    existing = db.known_files(conn, project_id)
    seen_rel: set[str] = set()

    for doc in docs:
        rec = doc.record
        rel_path = _rel_for_index(rec.path, project_root)
        seen_rel.add(rel_path)
        stats.files_total += 1

        mtime = rec.mtime
        flags = json.dumps(rec.flags, ensure_ascii=False)
        allowed_actions = json.dumps(rec.allowed_actions, ensure_ascii=False)
        # 差分判定: 本文と mtime が不変でも、時間依存の classify 結果は更新する。
        prev = existing.get(rel_path)
        # リポジトリごと移すと、本文も mtime も同じまま場所だけが変わる。
        prev_moved = prev is not None and prev[4] != rec.path
        if (
            not full and not prev_moved
            and prev and prev[0] is not None and abs(prev[0] - mtime) < 1e-6
        ):
            if prev[2] != flags or prev[3] != allowed_actions:
                conn.execute(
                    "UPDATE files SET flags=?, allowed_actions=? WHERE project_id=? AND rel_path=?",
                    (flags, allowed_actions, project_id, rel_path),
                )
            stats.files_unchanged += 1
            continue

        sha = _body_sha(doc.text)
        if not full and not prev_moved and prev and prev[1] == sha:
            # mtime 変わっても body 未変化（touch のみ等）→ mtime と classify 結果だけ更新
            conn.execute(
                "UPDATE files SET mtime=?, flags=?, allowed_actions=? WHERE project_id=? AND rel_path=?",
                (mtime, flags, allowed_actions, project_id, rel_path),
            )
            stats.files_unchanged += 1
            continue

        file_id = db.upsert_file(
            conn,
            project_id=project_id,
            rel_path=rel_path,
            type_=rec.type,
            status=rec.state,
            review_status=rec.review_status,
            owner=rec.owner,
            last_reviewed=rec.last_reviewed,
            claimed_at=None,
            mtime=mtime,
            body_sha=sha,
            title=rec.title,
            summary=rec.summary,
            state_label=rec.state_label,
            state_source=rec.state_source,
            flags=flags,
            allowed_actions=allowed_actions,
            due=rec.due,
            due_parse_error=rec.due_parse_error,
            target_release=rec.target_release,
            released_in=rec.released_in,
            archivable=rec.archivable,
            auto_movable=rec.auto_movable,
            project_root=rec.project_root,
            abs_path=rec.path,
        )
        db.replace_tags(conn, file_id, list(rec.tags or []))
        db.replace_related(conn, file_id, list(rec.related or []))

        if prev is None:
            stats.files_added += 1
        else:
            stats.files_updated += 1

    return set(existing) - seen_rel


def sync_index(
    config: Config,
    *,
    full: bool = False,
    db_path_override: Path | None = None,
    prune_projects: bool = False,
) -> SyncStats:
    """``search_paths`` 配下を走査し SQLite 索引へ差分同期する。

    索引の project 単位は **スキャンルートではなくプロジェクトルート（リポジトリ）**。
    ``projects.project_id`` には通常 ``FileRecord.project``（= ``project_root.name``）を、
    同じ basename の root が複数ある時だけ root hash 付きの安定 ID を入れる。
    ``projects.root_path`` には ``project_root`` を入れ、``files.rel_path`` は
    project_root 相対にする。理由は 2 つ:

    1. 索引経由の ``WHERE project_id = ?`` と、索引なしフォールバックの
       ``r.project == project`` が同じ意味論になる。以前は前者がスキャンルート単位
       だったため、索引が有効だと ``--project <リポ名>`` がエラーも警告も無く 0 件を
       返していた（「残作業なし」と誤読する事故）。
    2. basename が同じスキャンルート（``D:/dev`` と ``C:/Users/x/dev``）が同じ (doxguard: allow D:/dev doxguard: allow C:/Users/ doxguard: allow /Users/x/ ) (secrets-scan: allow)
       project_id に潰れ、``known_files`` → 未検出分削除の流れで互いの登録を消し合う
       事故が消える（差分同期が毎回全件書き直しになり、処理順次第で索引が空になり得た）。

    Args:
        config: ロード済み Config
        full: True で全件再構築（DB の files を一旦 truncate してから挿入）
        db_path_override: テスト用に DB パスを上書き
        prune_projects: True で「DB にあるが今回の走査で見つからなかった projects」を
            CASCADE 削除する。既定 False（一時的な search_paths 変更で誤削除しないよう保護）。

    Returns:
        SyncStats — 同期件数の集計
    """
    from . import index as db
    from .engine import classify

    stats = SyncStats()
    roots = _expand_search_paths(config)

    # --- 1. 走査（DB を触る前に完了させる）--------------------------------------
    # project_root ごとにまとめ直す。DB 書き込みより前に全走査を終えるのは、
    # full=True の ``DELETE FROM files`` 直後に走査で落ちると索引が空のまま残るため
    # （junction で ValueError を投げて実際に壊した実績がある）。
    scanned_docs: list[ScannedDoc] = []
    seen_abs: set[str] = set()
    for root in roots:
        for doc in scan_root(root, config):
            rec = doc.record
            if rec.path in seen_abs:
                continue  # スキャンルートが入れ子でも同じファイルを二重登録しない
            seen_abs.add(rec.path)
            # classify を呼んで flags / allowed_actions を FileRecord に充填
            classify(doc, config)
            project_root = detect_project_for_path(Path(rec.path), config, scope_roots=roots)
            if project_root is None:
                project_root = Path(rec.project_root) if rec.project_root else root
            scanned_docs.append(doc)

    now_iso = datetime.now(timezone.utc).isoformat()

    with db.connect(db_path_override) as conn:
        existing_projects: dict[str, str] = {
            r["project_id"]: (r["root_path"] or "")
            for r in conn.execute("SELECT project_id, root_path FROM projects").fetchall()
        }
        groups = _group_scanned_docs(scanned_docs, existing_projects)
        current_ids = set(groups)
        # connect() は autocommit なので、rebuild の DELETE と再投入を明示的に
        # 同じ transaction に載せる。途中例外時は rollback され、旧索引を保持する。
        conn.execute("BEGIN")
        try:
            if full:
                # 全再構築: files を空にする（tags/related は ON DELETE CASCADE で連鎖）
                conn.execute("DELETE FROM files")

            # --prune-projects は今回の search_paths が実際にカバーする project だけを対象に
            # する。範囲外の project は一時的な絞り込みかもしれないため消さない。
            pruned_ids: set[str] = set()
            if prune_projects:
                for orphan, root_path in existing_projects.items():
                    if orphan in current_ids or not root_path or not _is_within(Path(root_path), roots):
                        continue
                    file_count = conn.execute(
                        "SELECT COUNT(*) FROM files WHERE project_id=?", (orphan,)
                    ).fetchone()[0]
                    conn.execute("DELETE FROM projects WHERE project_id=?", (orphan,))
                    pruned_ids.add(orphan)
                    stats.projects_removed += 1
                    stats.files_deleted += int(file_count)

            for project_id, (project_root, docs) in groups.items():
                stale = _write_project_rows(
                    conn, project_id, project_root, docs, stats=stats, now_iso=now_iso, full=full
                )
                # DB にあるが今回見つからなかったファイル = 削除済み
                for stale_rel in stale:
                    db.delete_file(conn, project_id, stale_rel)
                    stats.files_deleted += 1

            # 旧採番の行だけを行単位で掃除する。0 件スキャンを理由に有効な project の
            # 全ファイルを消すのは、ロックや一時 I/O エラーでの誤削除につながるため行わない。
            cleaned: list[tuple[str, int]] = []
            for project_id, root_path in existing_projects.items():
                if project_id in current_ids or project_id in pruned_ids or not root_path:
                    continue
                if not _is_within(Path(root_path), roots):
                    continue
                removed = 0
                for stale_rel, prev in db.known_files(conn, project_id).items():
                    abs_path = prev[4]
                    if not abs_path:
                        continue
                    actual_root = detect_project_for_path(Path(abs_path), config, scope_roots=roots)
                    if (
                        actual_root is None
                        or _project_root_key(actual_root) == _project_root_key(Path(root_path))
                    ):
                        continue
                    db.delete_file(conn, project_id, stale_rel)
                    removed += 1
                if removed:
                    stats.files_deleted += removed
                    cleaned.append((project_id, removed))

            conn.commit()
        except Exception:
            conn.rollback()
            raise

    # 実際に掃除した時だけ 1 行出す。空になった project 行が残っているだけの状態で
    # 毎回鳴らすと、常時 stderr を汚すだけで行動につながらない。
    if cleaned:
        detail = ", ".join(
            t("scan.stale_rows_item", project=pid, count=n) for pid, n in sorted(cleaned)
        )
        print(t("scan.stale_rows_removed", detail=detail), file=sys.stderr)

    return stats


def refresh_index(config: Config, project_roots: Iterable[Path]) -> None:
    """``new`` / ``sweep`` / ``undo`` で書いたプロジェクトの分だけ、索引を今の文書に合わせる。

    索引を使っていない（まだ作っていない）ときは何もしない。索引の更新に失敗しても、文書を作る・移す
    ことは済んでいるので、警告だけを出す。
    """
    from . import index as db

    if not db.db_path().is_file():
        return
    try:
        _refresh_index(config, list(dict.fromkeys(Path(root).resolve() for root in project_roots)))
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        print(t("scan.refresh_failed", error=exc), file=sys.stderr)


def _queue_owner(folder: Path, roots: list[Path], config: Config) -> Path:
    """``folder`` の作業 queue の文書を、index-sync がどのフォルダの物として索引に入れるか。

    queue を共有フォルダへ link で出していて、その共有フォルダのほうが先のスキャンルートなら、
    共有フォルダの側のプロジェクトとして入る（``sync_index`` は先に見つけたほうを採る）。
    """
    try:
        queue = resolve_work_dir(folder, project_work_settings(folder, config)[0]).resolve()
    except (OSError, RuntimeError, ValueError):
        return folder
    if queue.is_relative_to(folder):
        return folder
    for root in roots:
        if folder.is_relative_to(root):
            return folder
        if queue.is_relative_to(root):
            return detect_project_root(queue, root, config.project_markers, {}).resolve()
    return folder


def _refresh_index(config: Config, folders: list[Path]) -> None:
    from . import index as db
    from .engine import classify

    roots = _expand_search_paths(config)
    # 持ち主の分を先に入れる。後の ``folder`` の分では、持ち主のある文書を除く。
    folders = list(dict.fromkeys(
        path for folder in folders for path in (_queue_owner(folder, roots, config), folder)
    ))
    with db.connect() as conn:
        for folder in folders:
            existing = {
                row["project_id"]: row["root_path"] or ""
                for row in conn.execute("SELECT project_id, root_path FROM projects")
            }
            covering = [root for root in roots if folder.is_relative_to(root)]
            root = max(covering, key=lambda path: len(path.parts)) if covering else folder
            project_root = detect_project_root(folder, root, config.project_markers, {}).resolve()
            key = _project_root_key(project_root)
            # 設定のルートの外でも、``index-sync --root`` で索引に入れたプロジェクトは更新する。
            indexed = any(raw and _project_root_key(Path(raw)) == key for raw in existing.values())
            if not covering and not indexed:
                continue
            # index-sync が降りないフォルダ（node_modules や archive の中など）のプロジェクトを足すと、
            # 索引にだけ残り、次の index-sync でも消えない。
            if not indexed and _is_skipped_by_scan(project_root, root, config):
                continue
            rows = conn.execute(
                "SELECT f.project_id, f.abs_path, p.root_path FROM files f JOIN projects p USING (project_id)"
            ).fetchall()
            # このルートをまだ索引に入れていないとき、1 つのプロジェクトだけを足すと、一覧は
            # 「索引にあるルート」と見て、ほかのプロジェクトを出さなくなる。
            if not any(row["root_path"] and _is_within(Path(row["root_path"]), [root]) for row in rows):
                continue
            # queue の実体を調べるのはこのプロジェクトの中だけ（root 全体を歩くと、new が遅くなる）。
            # 外のプロジェクトの queue の実体が中にあるときは、索引に入っている持ち主を信じる。
            docs = [
                doc for doc in scan_root(
                    root, config, start=project_root, aliases=work_dir_aliases(project_root, config)
                )
                if _project_root_key(Path(doc.record.project_root)) == key
            ]
            project_id = _indexed_project_id(project_root, key, existing)
            owned = {row["abs_path"] for row in rows if row["project_id"] != project_id}
            docs = [doc for doc in docs if doc.record.path not in owned]
            if not docs and project_id not in existing:
                continue
            for doc in docs:
                classify(doc, config)
            conn.execute("BEGIN IMMEDIATE")
            try:
                known = db.known_files(conn, project_id)
                stale = _write_project_rows(
                    conn, project_id, project_root, docs, stats=SyncStats(),
                    now_iso=datetime.now(timezone.utc).isoformat(),
                )
                for rel_path in stale:
                    # 見つからなかっただけの文書は残す（消すのは index-sync に任せる）。
                    abs_path = known[rel_path][4]
                    if abs_path and not Path(abs_path).exists():
                        db.delete_file(conn, project_id, rel_path)
                conn.commit()
            except Exception:
                conn.rollback()
                raise


def _indexed_project_id(project_root: Path, key: str, existing: dict[str, str]) -> str:
    """索引にある ID。無ければ、``index-sync`` と同じ付け方で、ほかの場所と重ならない ID を作る。"""
    name = project_root.name
    same_root = [pid for pid, raw in sorted(existing.items()) if raw and _project_root_key(Path(raw)) == key]
    if same_root:
        # 大文字小文字だけを変えたフォルダなど、古い ID の行も残っているときは、今の名前のほうを使う。
        return name if name in same_root else same_root[0]
    if name not in existing or not Path(existing[name]).exists():
        return name  # 新しいプロジェクトか、フォルダごと移したプロジェクト
    return _disambiguated_project_id(name, key, set(existing), set())
