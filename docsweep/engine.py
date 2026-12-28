"""コアエンジン: 分類（flags/allowed_actions 付与）・triage・apply（移送/ラベル書換）。

「ラベルを立てる＝判断」は人/AI、「archive へ運ぶ＝作業」は自動、と分離する。
--auto の自動移送対象は done＋discarded（auto_move=True）のみ。watching は絶対に触らない。
期限到来した watching は、明示した ``promote --due-expired`` の候補にだけ含める。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path, PureWindowsPath

from .archive import _now_iso, append_move_log, archive_file, new_batch_id
from .atomic import ConflictError, write_atomic
from .config import (
    ArchiveRoute,
    Config,
    archive_layout_for_project,
    archive_partition_for_project,
    archive_route_for_project,
    project_work_settings,
    release_tracking_for_project,
    resolve_work_dir,
)
from . import archive_guard, move_refs
from .detect import _H1_LABEL_RE, find_h1
from .i18n import t
from .models import Action, Flag, FileRecord, MoveLogEntry
from .queue_trust import trusted_queue_target
from .release import (
    ReleaseTrackingError,
    release_bucket_for_record,
    release_archive_root,
    release_tag_exists,
)
from .scan import (
    ScannedDoc,
    _build_doc,
    detect_project_root,
    is_in_bases,
    named_project_bases,
    refresh_index,
    scan,
    work_dir_aliases,
)
from .services.status import (
    UpdateStatusResult,
    log_state_rewrite,
    revert_status_update,
    update_status,
    validate_state_transition,
)


def classify(doc: ScannedDoc, config: Config) -> None:
    """ScannedDoc.record に flags と allowed_actions を埋める（in-place）。"""
    rec = doc.record
    det = doc.detection
    flags: list[str] = []

    if det.parse_error or rec.state is None or det.conflict:
        flags.append(Flag.NEEDS_FIX.value)
    if det.conflict:
        flags.append(Flag.CONFLICT.value)

    # never_archive は archive 対象状態でも移送されない（policy による保持）。
    # archivable/auto_movable を False に落として下流の sweep/apply_action で自動的に外れる形にする。
    if rec.docsweep_policy == "never_archive":
        rec.archivable = False
        rec.auto_movable = False

    # stale 判定（type 別 stale_days）。
    type_def = doc.type_def
    if type_def is not None and rec.age_days >= type_def.stale_days:
        flags.append(Flag.STALE.value)
        # 陳腐化した未終端ラベル（計画/実行中/様子見）は要判断。
        # 2026-06-23 改修: active を in-progress に統合。
        if rec.state in {"planned", "in-progress", "watching"}:
            flags.append(Flag.NEEDS_DECISION.value)

    # due 超過フラグ（due だけでは archive しない — 第2軸は気づきと明示操作の絞り込み）。
    if rec.due_parse_error:
        flags.append(Flag.DUE_PARSE_ERROR.value)
    elif rec.due and rec.state not in {None, "done", "discarded"}:
        try:
            due_date = date.fromisoformat(rec.due)
            if rec.state == "watching":
                # 様子見は due 当日を含めて卒業判定どきとする。
                if date.today() >= due_date:
                    flags.append(Flag.OVERDUE_GRADUATE.value)
            elif date.today() > due_date:
                flags.append(Flag.OVERDUE_TODO.value)
        except ValueError:
            flags.append(Flag.DUE_PARSE_ERROR.value)

    rec.flags = flags
    rec.allowed_actions = _allowed_actions(rec)


def _allowed_actions(rec: FileRecord) -> list[str]:
    actions: list[str] = [Action.KEEP.value]
    state = rec.state
    # 2026-06-23 改修: active を in-progress に統合。
    if state in {"planned", "in-progress", "watching", "pending"}:
        actions.append(Action.DISCARD.value)
    if state in {"watching", "discarded"}:
        actions.append(Action.RESUME.value)
    if state == "watching":
        actions.append(Action.PROMOTE.value)
    if state is not None:
        actions.append(Action.RELABEL.value)
    return actions


@dataclass
class ScanResult:
    docs: list[ScannedDoc]
    errors: list[str] = field(default_factory=list)

    @property
    def records(self) -> list[FileRecord]:
        return [d.record for d in self.docs]

    def auto_movable(self) -> list[ScannedDoc]:
        """--auto の対象（auto_move=True かつ archivable）。watching は除外される。"""
        return [d for d in self.docs if d.record.auto_movable and d.record.archivable]

    def needs_decision(self) -> list[ScannedDoc]:
        return [d for d in self.docs if Flag.NEEDS_DECISION.value in d.record.flags]

    def needs_fix(self) -> list[ScannedDoc]:
        return [d for d in self.docs if Flag.NEEDS_FIX.value in d.record.flags]


class MoveBatchResult(list[MoveLogEntry]):
    """Backward-compatible move list with per-document failures attached.

    Existing callers iterate over the returned list, while batch commands
    also need to report a failed document without discarding successful moves
    or stopping at the first filesystem error.
    """

    def __init__(
        self,
        moved: list[MoveLogEntry] | None = None,
        *,
        failed: list[dict] | None = None,
        routes: list[dict] | None = None,
        ref_updates: list[dict] | None = None,
        ref_failed: list[dict] | None = None,
    ) -> None:
        super().__init__(moved or [])
        self.failed = list(failed or [])
        # 移送先とその選択根拠。dry-run だけで destination contract を判断できるように、
        # 「どこへ」だけでなく「なぜそこか」を返す。
        self.routes = list(routes or [])
        # 移送に伴って書き換えた（dry-run では書き換える予定の）他文書の参照。
        # 文書そのものの移送失敗（failed）とは分けて返す。
        self.ref_updates = list(ref_updates or [])
        self.ref_failed = list(ref_failed or [])
        # ``archive_refs.scope: repo`` で、移す前に止めた文書（理由つき）と、移した後の検証。
        # 検証は repo の範囲を使った project があるときだけ（無ければ None）。dry-run では
        # 旧パスの残りの見込み（``preview: True``）。
        self.held: list[dict] = []
        self.verify: dict | None = None


@dataclass
class _RepoPlan:
    """``scope: repo`` の project 1 つ分の、移す前に決めたこと。"""

    settings: archive_guard.ArchiveRefSettings
    skip: frozenset[str]
    before: dict[str, set[str]] = field(default_factory=dict)


def _guard_candidates(
    docs: list[ScannedDoc],
    config: Config,
    *,
    ref_scope: str | None,
    family: bool,
    failed: list[dict],
) -> tuple[set[str], list[dict], dict[str, _RepoPlan]]:
    """``scope: repo`` の project の候補を、移す前に止める仕組みへ通す（何も書かない）。

    返り値は (止めた文書のパス, 止めた理由の一覧, project_root → 決めたこと)。設定が
    壊れている project の候補は ``failed`` に入れて止める（既定の範囲へ倒さない）。
    """
    settings_by_root: dict[str, archive_guard.ArchiveRefSettings | None] = {}
    planned: dict[str, list[move_refs.Move]] = {}
    held_paths: set[str] = set()
    preview_dsts: set[Path] = set()
    for doc in docs:
        rec = doc.record
        if rec.project_root not in settings_by_root:
            try:
                settings_by_root[rec.project_root] = archive_guard.archive_ref_settings(
                    Path(rec.project_root), config, scope=ref_scope
                )
            except (OSError, ValueError) as exc:
                settings_by_root[rec.project_root] = None
                failed.append({"path": rec.project_root, "error": str(exc)})
        settings = settings_by_root[rec.project_root]
        if settings is None:
            held_paths.add(rec.path)
            continue
        if not settings.repo:
            continue
        try:
            project_dir, root = _project_dir_for(doc, config)
            dst = archive_file(
                src=Path(rec.path), project_dir=project_dir,
                archive_dir=_archive_dir_for(doc, config), root=root,
                project=rec.project, status=rec.state, dry_run=True, preview_dsts=preview_dsts,
            )
        except (OSError, UnicodeError, ValueError):
            continue  # 移す段階で同じ失敗を出す
        planned.setdefault(rec.project_root, []).append(move_refs.Move(Path(rec.path), dst))
    held: list[dict] = []
    plans: dict[str, _RepoPlan] = {}
    for project_root, moves in planned.items():
        settings = settings_by_root[project_root]
        assert settings is not None
        try:
            guard = archive_guard.guard_moves(
                moves, project_root=Path(project_root), config=config,
                settings=settings, family=family,
            )
        except (OSError, ValueError) as exc:
            for move in moves:
                held_paths.add(str(move.src))
                failed.append({"path": move.src.as_posix(), "error": str(exc)})
            continue
        allowed = {os.path.normcase(str(move.src)) for move in guard.allowed}
        for move in moves:
            if os.path.normcase(str(move.src)) not in allowed:
                held_paths.add(str(move.src))
        held.extend(item.to_dict() for item in guard.held)
        plans[project_root] = _RepoPlan(settings, guard.skip)
    return held_paths, held, plans


def _is_held(rec: FileRecord, held_paths: set[str]) -> bool:
    if not held_paths:
        return False
    keys = {os.path.normcase(os.path.abspath(path)) for path in held_paths}
    return os.path.normcase(os.path.abspath(rec.path)) in keys or os.path.normcase(
        str(Path(rec.path).resolve())
    ) in keys


def _snapshot(plans: dict[str, _RepoPlan], docs: list[ScannedDoc], config: Config,
              held_paths: set[str]) -> None:
    """移す直前の、届いていないリンクを記録する（移した後の検証の基準）。"""
    for project_root, plan in plans.items():
        moves = [
            move_refs.Move(Path(doc.record.path), Path(doc.record.path))
            for doc in docs
            if doc.record.project_root == project_root and not _is_held(doc.record, held_paths)
        ]
        plan.before = archive_guard.snapshot_links(
            moves, project_root=Path(project_root), config=config, settings=plan.settings
        )


def _verify(plans: dict[str, _RepoPlan],
            ref_moves: list[tuple[move_refs.Move, str, Path, str]], config: Config) -> dict | None:
    results: list[dict] = []
    for project_root, plan in plans.items():
        moves = [move for move, root, _log, _project in ref_moves if root == project_root]
        if not moves:
            continue
        results.append(
            archive_guard.verify_moves(
                moves, project_root=Path(project_root), config=config,
                settings=plan.settings, before=plan.before,
            )
        )
    return archive_guard.merge_verify(results)


def _preview_verify(plans: dict[str, _RepoPlan],
                    ref_moves: list[tuple[move_refs.Move, str, Path, str]],
                    config: Config) -> dict | None:
    """dry-run の、移した後の検証の見込み（``preview: True``。何も書かない）。"""
    results: list[dict] = []
    for project_root, plan in plans.items():
        moves = [move for move, root, _log, _project in ref_moves if root == project_root]
        if not moves:
            continue
        results.append(
            archive_guard.preview_verify(
                moves, project_root=Path(project_root), config=config,
                settings=plan.settings, skip=plan.skip,
            )
        )
    return archive_guard.merge_verify(results)


def _repo_scopes(plans: dict[str, _RepoPlan]) -> dict[str, move_refs.RepoScope]:
    return {root: plan.settings.repo_scope(plan.skip) for root, plan in plans.items()}


def run_scan(config: Config) -> ScanResult:
    docs = scan(config)
    for d in docs:
        classify(d, config)
    # UX W2 / P39: グローバル除外リスト
    try:
        from .excluded import filter_docs_by_excluded

        docs = filter_docs_by_excluded(docs)
    except Exception:
        # 除外設定が壊れているときに全件を表示するのは privacy fail-open。
        # 詳細な例外や設定内容は返さず、呼び出し側が扱える明示的なエラーだけ残す。
        return ScanResult(
            docs=[],
            errors=[t("engine.excluded_unverifiable")],
        )
    return ScanResult(docs=docs)


def doc_for_path(path: Path, config: Config) -> ScannedDoc | None:
    """Load one explicitly named document even when its directory is ignored.

    Explicit write commands must not turn an ignored ``docs/local`` plan into
    an apparent missing target.  The normal scanner still honors gitignore;
    this narrow helper is used only after the user supplied the exact path.
    """
    candidate = Path(path)
    if not candidate.is_file():
        return None
    type_def = config.match_type(candidate.name)
    if type_def is None:
        return None
    lexical = Path(os.path.abspath(os.path.normpath(os.fspath(candidate))))
    scope_root: Path | None = None
    for raw_root in config.roots:
        root = Path(raw_root)
        root_lexical = Path(os.path.abspath(os.path.normpath(os.fspath(root))))
        try:
            lexical.relative_to(root_lexical)
        except ValueError:
            continue
        if scope_root is None or len(root_lexical.parts) > len(scope_root.parts):
            scope_root = root_lexical
    if scope_root is None:
        return None
    project_root = detect_project_root(
        lexical.parent, scope_root, config.project_markers, {}
    )
    doc = _build_doc(candidate, scope_root, config, type_def, project_root)
    if doc is None:
        return None
    classify(doc, config)
    return doc


def _roots_of_records(records: list[FileRecord], roots: list[Path]) -> list[set[int]]:
    """各 record がどのスキャンルート（添字）の中かを返す。

    queue を link で root の外へ出しているプロジェクトは、文書の実体が root の外にあるので、
    プロジェクトの場所でも見る。``resolve()`` は遅いので、同じ場所は 1 回だけ引く。
    """
    resolved_roots = [Path(root).resolve() for root in roots]
    seen: dict[str, set[int]] = {}

    def covering(value: str) -> set[int]:
        if value not in seen:
            try:
                path = Path(value).resolve()
            except (OSError, RuntimeError, ValueError):
                seen[value] = set()
            else:
                seen[value] = {
                    index for index, root in enumerate(resolved_roots) if path.is_relative_to(root)
                }
        return seen[value]

    return [
        covering(rec.path) | (covering(rec.project_root) if rec.project_root else set())
        for rec in records
    ]


def _is_gone(path: Path) -> bool:
    """移した・消したと言い切れるときだけ True（一時的に読めないだけの文書は残す）。"""
    try:
        path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def scan_records(config: Config, *, project: str | None = None) -> list[FileRecord]:
    """読み取り系コマンド用の高速版 ``run_scan``。``FileRecord`` のリストだけ返す。

    優先順位:
      1. SQLite 索引（``~/.docsweep/index.db``）に登録済みなら索引から復元（高速）
      2. 索引が空 / 無い / 例外 → ``run_scan(config).records`` にフォールバック（既存挙動）

    索引は作った時点の写しなので、そのまま信じない範囲が 3 つある。もう無いファイルは出さない。
    索引に 1 件も無いスキャンルートと、``project`` か ``--project-dir`` で名指しされたのに索引に無い
    プロジェクトは、0 件と答えずに走査する。

    project: 指定するとその project_id の文書だけを返す。
    """
    try:
        from .index import load_records_from_index
        from .excluded import filter_records_by_excluded

        recs = load_records_from_index(config)
        if recs is not None and project and not any(r.project == project for r in recs):
            recs = None
        bases = named_project_bases(config)
        if recs is not None and bases:
            recs = [
                r for r in recs
                if is_in_bases(r.path, bases) or (r.project_root and is_in_bases(r.project_root, bases))
            ] or None
        if recs is not None:
            all_recs = recs
            covering = _roots_of_records(all_recs, list(config.roots))
            in_scope = {id(rec) for rec, roots in zip(all_recs, covering, strict=True) if roots}
            covered: set[int] = set().union(*covering)
            recs = filter_records_by_excluded(recs)
            # A shared/default index can contain records for another set of
            # roots.  Treat an entirely out-of-scope index as a cache miss so
            # commands such as fix-conflict fall back to the requested roots.
            scoped = [rec for rec in recs if id(rec) in in_scope]
            if recs and not scoped:
                recs = None
            else:
                missing = [
                    root for index, root in enumerate(config.roots) if index not in covered
                ]
                recs = [rec for rec in scoped if not _is_gone(Path(rec.path))]
                if missing:
                    known = {rec.path for rec in recs}
                    recs += [
                        rec for rec in run_scan(replace(config, roots=missing)).records
                        if rec.path not in known
                    ]
        if recs is not None:
            if project:
                recs = [rec for rec in recs if rec.project == project]
            _mark_sensitive_records(recs)
            return recs
    except Exception:
        # 索引が壊れていてもユーザー体験は止めない。run_scan へ落とす。
        pass
    result = run_scan(config)
    records = list(result.records)
    if project:
        records = [r for r in records if r.project == project]
    _mark_sensitive_records(records)
    return records


def _mark_sensitive_records(records: list[FileRecord]) -> None:
    """SQLite の旧 schema から復元した record にも本文 privacy を付ける。"""
    from .secrets_guard import high_confidence_hits, scan_secrets

    for record in records:
        try:
            text = Path(record.path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        record.sensitive = bool(high_confidence_hits(scan_secrets(text)))


def _project_dir_for(doc: ScannedDoc, config: Config) -> tuple[Path, Path]:
    """(project_dir, scan_root) を返す。project_dir は archive を置く基準＝検出済みプロジェクト境界。"""
    project_dir = Path(doc.record.project_root)
    for root in config.roots:
        root = root.resolve()
        try:
            project_dir.relative_to(root)
            return (project_dir, root)
        except ValueError:
            continue
    # フォールバック: スキャンルートが特定できなければプロジェクト境界自身を root 扱い。
    return (project_dir, project_dir)


def _configured_sweep_spelling(requested: Path, doc: ScannedDoc, config: Config) -> bool:
    """Accept only exact lexical variants of the resolved document in owned roots/queues."""
    physical = Path(doc.record.path).resolve()
    owner = Path(doc.record.project_root).resolve()
    owners = {owner}
    variants: set[str] = set()
    for root in config.roots:
        root = Path(root)
        resolved_root = root.resolve()
        if physical.is_relative_to(resolved_root):
            variants.add(os.path.normcase(os.path.abspath(root / physical.relative_to(resolved_root))))
        if owner.is_relative_to(resolved_root):
            owners.add(root / owner.relative_to(resolved_root))
        owners.update(
            project_root for project_root in work_dir_aliases(root, config).values()
            if project_root.resolve() == owner
        )
    for project_root in owners:
        queue = resolve_work_dir(project_root, project_work_settings(project_root, config)[0])
        real_queue = queue.resolve()
        if physical.is_relative_to(real_queue):
            # Construct from the physical suffix, never accept arbitrary links merely
            # because their lexical names are somewhere below the queue prefix.
            variants.add(os.path.normcase(os.path.abspath(queue / physical.relative_to(real_queue))))
    return os.path.normcase(os.path.abspath(requested)) in variants


def auto_sweep(
    config: Config, *, project: str | None = None, dry_run: bool = False,
    ref_scope: str | None = None,
    paths: list[str | Path] | None = None,
) -> MoveBatchResult:
    """--auto: auto_move 対象を各プロジェクトの archive/ へ移送。watching は触らない。

    ``project`` を指定すると、その名前のプロジェクトに属する対象だけを処理する
    （個別プロジェクトの gitignore で docs/local が除外される問題を回避するため、
    スキャンルートは config のまま・出力だけ後段で絞る）。

    ``ref_scope`` は参照を直す範囲（``queue`` / ``repo``。省くと ``archive_refs.scope``）。
    ``repo`` の project では、移す前に止める仕組みを通し、移した後に検証する。
    ``paths`` があれば候補だけを絞る。走査・参照探索・親子判定の範囲は変えない。
    指定のいずれかが不正なら、移送前にバッチ全体を止める。None / [] は従来の全候補。
    """
    result = run_scan(config)
    moved: list[MoveLogEntry] = []
    failed: list[dict] = [
        {"path": None, "error": error} for error in result.errors
    ]
    routes = _archive_routes(result, config, project=project)
    ref_moves: list[tuple[move_refs.Move, str, Path, str]] = []
    candidates = [
        doc for doc in result.auto_movable() if not project or doc.record.project == project
    ]
    if paths is not None and not isinstance(paths, (list, tuple)):
        failed.append({"path": None, "error": t(
            "engine.sweep_target_invalid", path=str(paths), reason="invalid_path_list",
        )})
        return MoveBatchResult([], failed=failed, routes=routes)
    if paths:
        # The scanner records resolved paths. Reject alternate link spellings instead
        # of letting aliases select an unexpected document or select one twice.
        available = {os.path.normcase(str(Path(d.record.path).resolve())): d for d in candidates}
        selected: set[str] = set()
        for value in paths:
            reason = None
            try:
                if not isinstance(value, (str, Path)) or not str(value).strip():
                    raise ValueError
                requested = Path(value)
                absolute = os.path.normcase(os.path.abspath(requested))
                key = os.path.normcase(str(requested.resolve(strict=True)))
                if key in selected:
                    reason = "duplicate_path"
                elif key not in available:
                    reason = "not_scanned_auto_movable_in_project"
                elif absolute != key and not _configured_sweep_spelling(requested, available[key], config):
                    reason = "alias_path"
                else:
                    selected.add(key)
            except (OSError, ValueError, RuntimeError):
                reason = "invalid_or_missing_path"
            if reason:
                failed.append({"path": str(value), "error": t(
                    "engine.sweep_target_invalid", path=str(value), reason=reason,
                )})
        if failed:
            return MoveBatchResult([], failed=failed, routes=routes)
        candidates = [d for key, d in available.items() if key in selected]
    # Keep one normal undo batch and the same complete repo/family guards.
    batch_id = None if dry_run else new_batch_id()
    held_paths, held, plans = _guard_candidates(
        candidates, config, ref_scope=ref_scope, family=True, failed=failed
    )
    if plans and not dry_run:
        _snapshot(plans, candidates, config, held_paths)
    preview_dsts: set[Path] = set()
    for doc in candidates:
        rec = doc.record
        if _is_held(rec, held_paths):
            continue
        try:
            project_dir, root = _project_dir_for(doc, config)
            archive_dir = _archive_dir_for(doc, config)
            dst = archive_file(
                src=Path(rec.path), project_dir=project_dir, archive_dir=archive_dir,
                root=root, project=rec.project, status=rec.state, dry_run=dry_run,
                batch_id=batch_id, preview_dsts=preview_dsts,
            )
        except (OSError, UnicodeError, ValueError) as exc:
            failed.append({"path": rec.path, "error": str(exc)})
            continue
        moved.append(MoveLogEntry(
            ts="(dry-run)" if dry_run else "", op="archive", project=rec.project,
            status=rec.state, src=rec.path, dst=dst.as_posix(), batch_id=batch_id,
        ))
        ref_moves.append((move_refs.Move(Path(rec.path), dst), rec.project_root, root, rec.project))
    refs = move_refs.rewrite_refs_by_project(
        ref_moves, config=config, batch_id=batch_id, dry_run=dry_run,
        repo_scopes=_repo_scopes(plans),
    )
    batch = MoveBatchResult(
        moved, failed=failed, routes=routes,
        ref_updates=[u.to_dict() for u in refs.updates], ref_failed=refs.failed,
    )
    batch.held = held
    batch.verify = (
        _preview_verify(plans, ref_moves, config) if dry_run else _verify(plans, ref_moves, config)
    )
    if not dry_run:
        refresh_index(config, {Path(project_root) for _move, project_root, _log, _project in ref_moves})
    return batch


def archive_doc(
    doc: ScannedDoc, config: Config, *, dry_run: bool = False, batch_id: str | None = None,
    strict_collision: bool = False, rewrite_refs: bool = True,
    preview_dsts: set[Path] | None = None,
) -> MoveLogEntry:
    """1 ファイルを（ラベル書換なしで）そのまま archive へ移送する。

    ``rewrite_refs=False`` は、複数の文書をまとめて移す呼び出し側が、最後に 1 回だけ
    参照を書き換えるためのもの（親と子を同じ操作で移したとき、子の参照も新しい場所へ向ける）。
    """
    rec = doc.record
    project_dir, root = _project_dir_for(doc, config)
    dst = archive_file(
        src=Path(rec.path), project_dir=project_dir, archive_dir=_archive_dir_for(doc, config),
        root=root, project=rec.project, status=rec.state, op="archive", dry_run=dry_run,
        batch_id=batch_id, strict_collision=strict_collision, preview_dsts=preview_dsts,
    )
    if rewrite_refs and not dry_run:
        move_refs.rewrite_refs(
            [move_refs.Move(Path(rec.path), dst)], project_root=Path(rec.project_root),
            config=config, root=root, project=rec.project, batch_id=batch_id,
        )
    return MoveLogEntry(
        ts="", op="archive", project=rec.project, status=rec.state,
        src=rec.path, dst=dst.as_posix(), batch_id=batch_id,
    )


def _check_archive_state(config: Config, key: str) -> None:
    """ラベルを変えて移す前に、移行先の状態が保管可能か確認する。"""
    target = config.state_model.by_key(key)
    if target is None:
        raise ValueError(t("engine.unknown_to_state", state=key))
    if not target.archive:
        raise ValueError(t("services_archive.skip_not_archivable", label=key))


def promote_state(
    config: Config, *, from_state: str = "watching", to_state: str = "done",
    project: str | None = None, dry_run: bool = False,
    due_expired_only: bool = False, ref_scope: str | None = None,
) -> MoveBatchResult:
    """状態を一括昇格して archive へ移送する。

    ``due_expired_only`` は ``watching`` のうち due 到来（当日を含む）だけを
    対象にする安全側の絞り込みで、通常の promote の後方互換挙動は維持する。
    ``ref_scope`` の意味は :func:`auto_sweep` と同じ（止めた文書はラベルも変えない）。
    """
    if due_expired_only and from_state != "watching":
        raise ValueError(t("engine.due_expired_requires_watching"))
    _check_archive_state(config, to_state)
    result = run_scan(config)
    moved: list[MoveLogEntry] = []
    failed: list[dict] = [
        {"path": None, "error": error} for error in result.errors
    ]
    ref_moves: list[tuple[move_refs.Move, str, Path, str]] = []
    # 1 回の promote を 1 バッチとして記録する（``docsweep undo`` で参照の書き換えごと戻す）。
    batch_id = None if dry_run else new_batch_id()
    candidates = [
        doc for doc in result.docs
        if doc.record.state == from_state
        and (not project or doc.record.project == project)
        and (not due_expired_only or _due_reached(doc.record))
        # docsweep_policy: never_archive は昇格しても archive しない（policy による保持）。
        and doc.record.docsweep_policy != "never_archive"
    ]
    held_paths, held, plans = _guard_candidates(
        candidates, config, ref_scope=ref_scope, family=True, failed=failed
    )
    if plans and not dry_run:
        _snapshot(plans, candidates, config, held_paths)
    preview_dsts: set[Path] = set()
    for doc in candidates:
        rec = doc.record
        if _is_held(rec, held_paths):
            continue
        status_change: UpdateStatusResult | None = None
        try:
            project_dir, root = _project_dir_for(doc, config)
            # 種別と状態の組み合わせは dry-run でも検証する。ここを本実行だけに置くと、
            # 下見が「移送できる」と予告した文書を本実行が拒否し、予告と結果が食い違う
            # （2026-09-11 実測: 予告 9 件に対し実移送 7 件。pending 種別は done へ遷移できない）。
            _check_doc_state(doc, to_state)
            # 移送先の検査はラベルを書き換える前に行う（移送先が拒まれた文書のラベルを
            # 変えたままにしない。変えたラベルは記録されず undo で戻せない）。
            archive_dir = _archive_dir_for(doc, config)
            if not dry_run:
                status_change = _update_doc_state(doc, to_state, config)
            dst = archive_file(
                src=Path(rec.path), project_dir=project_dir,
                archive_dir=archive_dir, root=root,
                project=rec.project, status=to_state, op="promote", dry_run=dry_run,
                batch_id=batch_id, preview_dsts=preview_dsts,
            )
        except (OSError, UnicodeError, ValueError) as exc:
            failed.append({"path": rec.path, "error": _failed_move_error(exc, status_change)})
            continue
        if status_change is not None:
            # undo で場所と一緒にラベルも戻す（戻さないと次の sweep でまた移る）。
            log_state_rewrite(root, rec.project, status_change, batch_id=batch_id)
        moved.append(MoveLogEntry(
            ts="(dry-run)" if dry_run else "", op="promote", project=rec.project,
            status=to_state, src=rec.path, dst=dst.as_posix(), batch_id=batch_id,
        ))
        ref_moves.append((move_refs.Move(Path(rec.path), dst), rec.project_root, root, rec.project))
    refs = move_refs.rewrite_refs_by_project(
        ref_moves, config=config, batch_id=batch_id, dry_run=dry_run,
        repo_scopes=_repo_scopes(plans),
    )
    batch = MoveBatchResult(
        moved, failed=failed,
        ref_updates=[u.to_dict() for u in refs.updates], ref_failed=refs.failed,
    )
    batch.held = held
    batch.verify = (
        _preview_verify(plans, ref_moves, config) if dry_run else _verify(plans, ref_moves, config)
    )
    return batch


def _failed_move_error(exc: Exception, status_change: UpdateStatusResult | None) -> str:
    """移せなかった文書のラベルを元へ戻し、失敗の理由を返す。

    ラベルだけが [完了] に変わって残ると、記録が無いので undo で戻せず、次の sweep で動いてしまう。
    """
    if status_change is None or not Path(status_change.path).is_file():
        return str(exc)
    try:
        revert_status_update(status_change)
    except (OSError, UnicodeError, ValueError) as revert_exc:
        return t("engine.label_not_restored", error=exc, reason=revert_exc)
    return str(exc)


def _due_reached(rec: FileRecord) -> bool:
    """due が正しい日付で、今日を含む到来日になっているかを返す。"""
    if rec.due_parse_error or not rec.due:
        return False
    try:
        return date.fromisoformat(rec.due) <= date.today()
    except ValueError:
        return False


def _archive_routes(
    result: ScanResult, config: Config, *, project: str | None = None
) -> list[dict]:
    """スキャンに出た project ごとの archive 先と選択根拠を返す。

    移送候補が 0 件でも返す。「今のこの project はどこへ archive するのか」を
    dry-run だけで確かめられるようにするため。
    """
    seen: dict[str, dict] = {}
    for doc in result.docs:
        rec = doc.record
        if project and rec.project != project:
            continue
        if rec.project in seen:
            continue
        route = archive_route_for_project(Path(rec.project_root), config)
        entry: dict[str, object] = {
            "project": rec.project,
            "project_root": rec.project_root,
            "archive_dir": route.archive_dir,
            "source": route.source,
            "archive_partition": archive_partition_for_project(
                config, Path(rec.project_root)
            ),
            "archive_layout": archive_layout_for_project(
                config, Path(rec.project_root)
            ),
        }
        tracking = release_tracking_for_project(config, Path(rec.project_root))
        entry["release_tracking"] = tracking.mode
        if tracking.enabled and entry["archive_partition"] == "release":
            entry["release_bucket"] = tracking.archive_group_by
        warnings: list[str] = []
        if route.legacy_root:
            entry["legacy_root"] = route.legacy_root
            warnings.append(
                t(
                    "engine.legacy_archive_root",
                    legacy=route.legacy_root,
                    archive_dir=route.archive_dir,
                )
            )
        queue_root = _root_is_queue(Path(rec.project_root), config)
        if queue_root is not None:
            entry["root_is_queue"] = True
            warnings.append(
                t(
                    "engine.root_is_queue",
                    project_root=rec.project_root,
                    work_dir=queue_root,
                    archive=f"{rec.project_root.rstrip('/')}/{route.archive_dir}",
                )
            )
        if warnings:
            entry["warning"] = " / ".join(warnings)
        seen[rec.project] = entry
    return list(seen.values())


def _root_is_queue(project_root: Path, config: Config) -> str | None:
    """project root が作業 queue 自身に見えるとき、その ``work_dir``（そうでなければ ``None``）。

    ``--root docs/local`` のように queue 自身をスキャンルートにすると、project の目印が無いので
    queue が project root になり、archive 先が ``docs/local/docs/local/archive`` と二重になる。
    目印が無く、root の末尾が ``work_dir`` と同じで、その下に ``work_dir`` が無いときに検出する。
    """
    try:
        work_dir = project_work_settings(project_root, config)[0]
    except (OSError, ValueError):
        return None
    named = config.only_project
    if named is not None and project_root != named.resolve():
        # queue を link で外へ出していると、実体の名前は ``work_dir`` と違う。``--project-dir`` で
        # 宣言元が分かるときは、その queue の実体と同じ場所かで見る。
        try:
            if resolve_work_dir(named, work_dir).resolve() == project_root.resolve():
                return work_dir
        except (OSError, RuntimeError, ValueError):
            pass
    parts = [part for part in work_dir.replace("\\", "/").split("/") if part and part != "."]
    if not parts or len(project_root.parts) < len(parts):
        return None
    tail = [part.casefold() for part in project_root.parts[-len(parts):]]
    if tail != [part.casefold() for part in parts]:
        return None
    if any((project_root / marker).exists() for marker in config.project_markers):
        return None
    try:
        if resolve_work_dir(project_root, work_dir).is_dir():
            return None
    except ValueError:
        return None
    return work_dir


def _check_project_archive_dir(project_dir: Path, archive_dir: str, config: Config) -> None:
    """project 由来の archive 先が、その project（か作業 queue の実体）の中かを確かめる。

    project の .docsweep.yaml は clone した他人のものでありうる。絶対パス・ドライブ付き・
    ``~``・``..`` での脱出と、commit されたリンクで外へ出る形を ValueError にする（呼び出し側は
    その文書だけを failed にする）。queue を junction / symlink で外へ出す既存の使い方は残すが、
    その実体を足すのは、利用者が作った link と言えるとき（junction か、global config の
    ``trusted_queue_dirs`` で宣言した先への git に追跡されていない symlink で、ルート・ホーム・
    project・スキャンルートやその祖先を指していない）だけにする（:mod:`docsweep.queue_trust`）。
    """
    error = ValueError(t("engine.project_archive_dir_outside", archive_dir=archive_dir))
    try:
        resolve_work_dir(project_dir, archive_dir)
    except ValueError as exc:
        raise error from exc
    try:
        dest = (project_dir / archive_dir).resolve()
    except (OSError, RuntimeError) as exc:
        raise error from exc
    if not any(dest == base or dest.is_relative_to(base) for base in _project_bases(project_dir, config)):
        raise error


def check_archive_route(project_dir: Path, route: ArchiveRoute, config: Config) -> None:
    """決まった archive 先を使ってよいかを確かめる（だめなら ``ValueError``）。"""
    # 利用者自身の global config に書いた archive_dir だけは project の外（絶対パス）を許す。
    if not (route.source == "explicit_global" and config.archive_dir_from_global):
        _check_project_archive_dir(project_dir, route.archive_dir, config)


def _project_bases(project_dir: Path, config: Config) -> list[Path]:
    """project の中として書いてよい場所（project の実体と、信じてよい queue の実体）。"""
    try:
        bases = [project_dir.resolve()]
    except (OSError, RuntimeError):
        return []
    try:
        work_dir = project_work_settings(project_dir, config)[0]
        queue_real = trusted_queue_target(
            project_dir, resolve_work_dir(project_dir, work_dir), config
        )
    except (OSError, ValueError):
        queue_real = None
    if queue_real is not None:
        bases.append(queue_real)
    return bases


def _check_doc_source(doc: ScannedDoc, project_dir: Path, config: Config) -> None:
    """移す文書そのものが、スキャンルート・project・信じてよい queue の実体の中かを確かめる。

    scan は project の queue の link の中へ降りるので、信じない link の先の文書も拾う。
    拾った文書を表示するのはよいが、そこから動かす（元の場所から消す）ことはしない。
    """
    try:
        src = Path(doc.record.path).resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError(t("engine.doc_source_outside", path=doc.record.path)) from exc
    bases = _project_bases(project_dir, config)
    for root in config.roots:
        try:
            bases.append(Path(root).resolve())
        except (OSError, RuntimeError):
            continue
    if not any(src == base or src.is_relative_to(base) for base in bases):
        raise ValueError(t("engine.doc_source_outside", path=doc.record.path))


def _archive_dir_for(doc: ScannedDoc, config: Config) -> str:
    project_dir = Path(doc.record.project_root)
    _check_doc_source(doc, project_dir, config)
    if doc.type_def and doc.type_def.archive_dir:
        archive_dir = doc.type_def.archive_dir
        # types: を project の .docsweep.yaml で書いたときは、その archive_dir も project の中に限る。
        if config.types_from_project:
            _check_project_archive_dir(project_dir, archive_dir, config)
    else:
        # sweep / promote は複数プロジェクト横断で動くため、起動時に読んだ単一 config ではなく
        # 対象プロジェクト自身の .docsweep.yaml（あれば）を優先する。これにより cwd や
        # --project-dir フラグに依存せず、どこから実行しても各プロジェクトの設定が効く。
        route = archive_route_for_project(project_dir, config)
        archive_dir = route.archive_dir
        check_archive_route(project_dir, route, config)

    subdir = None
    if archive_layout_for_project(config, project_dir) == "mirror":
        subdir = _queue_subdir_for(doc, project_dir, config)

    tracking = release_tracking_for_project(config, project_dir)
    partition = archive_partition_for_project(config, project_dir)
    if not tracking.enabled or partition != "release":
        if subdir:
            flat_root = str(archive_dir).rstrip("/\\")
            return f"{flat_root}/{subdir}"
        return archive_dir

    archive_dir = release_archive_root(archive_dir)

    # release bucket is always a child of the configured archive root.  Do not
    # reinterpret an absolute or parent-traversing archive_dir in this new
    # route; legacy flat behavior remains unchanged for old configurations.
    windows_path = PureWindowsPath(str(archive_dir).replace("/", "\\"))
    if windows_path.is_absolute() or windows_path.drive or ".." in windows_path.parts:
        raise ReleaseTrackingError(
            t("engine.release_archive_dir_not_relative", archive_dir=archive_dir)
        )
    if doc.record.released_in and not release_tag_exists(
        project_dir, doc.record.released_in
    ):
        raise ReleaseTrackingError(
            t(
                "release.released_in_tag_missing",
                tag=doc.record.released_in,
                path=doc.record.path,
            )
        )
    bucket = release_bucket_for_record(
        doc.record, config, project_dir=project_dir
    )
    archive_root = str(archive_dir).rstrip("/\\")
    if subdir:
        # アプリごとに版の箱が並ぶよう、サブフォルダを版より外側に置く。
        archive_root = f"{archive_root}/{subdir}"
    if not bucket:
        return archive_root if subdir else archive_dir
    return f"{archive_root}/{bucket}"


def _queue_subdir_for(doc: ScannedDoc, project_dir: Path, config: Config) -> str | None:
    """``archive_layout: mirror`` で archive 先へ付ける、queue 内の親フォルダを返す。

    queue 直下と queue の外（共有 policy の ``docs/`` 等）は ``None``（今と同じ平置き）。
    queue を junction でリポジトリ外へ出している構成では、文書のパスが実体側で
    届くため、queue と文書の両方を ``resolve()`` してから比べる。
    """
    work_dir = project_work_settings(project_dir, config)[0]
    queue = resolve_work_dir(project_dir, work_dir).resolve()
    parent = Path(doc.record.path).resolve().parent
    try:
        relative = parent.relative_to(queue)
    except ValueError:
        return None
    if not relative.parts:
        return None
    subdir = relative.as_posix()
    windows_path = PureWindowsPath(subdir.replace("/", "\\"))
    if windows_path.is_absolute() or windows_path.drive or ".." in relative.parts:
        raise ValueError(t("engine.mirror_subdir_not_relative", subdir=subdir))
    return subdir


def _update_doc_state(
    doc: ScannedDoc,
    target_key: str,
    config: Config,
    *,
    allow_type_override: bool = False,
    watching_days: int | None = None,
) -> UpdateStatusResult:
    """Update H1 and docsweep frontmatter through the shared status service."""
    try:
        return update_status(
            Path(doc.record.path),
            target_key,
            project_root=Path(doc.record.project_root),
            config=config,
            # The interactive review is an explicit human decision and has
            # historically allowed a pending card to graduate to watching or
            # done. CLI relabel/apply keeps the normal type transition guard.
            file_type=None if allow_type_override else doc.record.type,
            expected_mtime=doc.record.mtime,
            watching_days=watching_days,
        )
    except (ConflictError, OSError, UnicodeError, ValueError) as exc:
        raise ValueError(
            t("engine.state_update_failed", path=doc.record.path, error=exc)
        ) from exc


def _check_doc_state(
    doc: ScannedDoc, target_key: str, *, allow_type_override: bool = False
) -> None:
    """Check the type, state and required H1 of :func:`_update_doc_state` without writing.

    ``apply_action`` calls this in dry-run too, so the preview refuses what the real
    run refuses, with the same message (2026-10-29: ``relabel --to done --dry-run``
    on a pending file reported success and the real run exited 2).
    """
    try:
        if not allow_type_override:
            validate_state_transition(doc.record.type, target_key)
        if find_h1(doc.text.removeprefix("\ufeff")) is None:
            raise ValueError(t("services_status.h1_not_found", path=doc.record.path))
    except ValueError as exc:
        raise ValueError(
            t("engine.state_update_failed", path=doc.record.path, error=exc)
        ) from exc


def apply_action(
    doc: ScannedDoc,
    action: str,
    config: Config,
    *,
    to: str | None = None,
    dry_run: bool = False,
    allow_type_override: bool = False,
    watching_days: int | None = None,
    batch_id: str | None = None,
    ref_scope: str | None = None,
    report: dict | None = None,
) -> MoveLogEntry:
    """triage の閉じた action を 1 ファイルへ機械実行する。

    ``watching_days`` は ``relabel --to watching`` の今回だけの due 上書き。
    ``batch_id`` は discard / promote の移送を ``docsweep undo`` で戻す単位。複数の文書を 1 回の
    操作で動かす呼び出し側が同じ ID を渡す。省くとこの 1 件だけのバッチになる。

    ``ref_scope`` の意味は :func:`auto_sweep` と同じ。``repo`` で止める理由があれば、
    何も変えずに ``ValueError`` で止める（系統がそろわないことでは止めない）。``report`` を
    渡すと、discard / promote で書き換えた参照（``ref_updates`` / ``ref_failed``）と
    検証（``verify``）を入れて返す。
    """
    rec = doc.record
    project_dir, root = _project_dir_for(doc, config)
    sm = config.state_model
    path = Path(rec.path)

    if action not in rec.allowed_actions:
        raise ValueError(
            t(
                "engine.action_not_allowed",
                action=action,
                path=rec.path,
                allowed=rec.allowed_actions,
            )
        )
    if (
        watching_days is not None
        and (
            isinstance(watching_days, bool)
            or not isinstance(watching_days, int)
            or watching_days < 0
        )
    ):
        raise ValueError(t("engine.watching_days_invalid"))
    if watching_days is not None and action != Action.RELABEL.value:
        raise ValueError(t("engine.watching_days_requires_watching"))

    if action == Action.KEEP.value:
        return MoveLogEntry(ts="", op="keep", project=rec.project, status=rec.state, src=rec.path, dst=None)

    if action in (Action.DISCARD.value, Action.PROMOTE.value):
        # docsweep_policy: never_archive は明示 discard/promote でも archive しない。
        # 手動 apply でも policy を尊重する（Web UI の三点メニューからでも同じ挙動）。
        if rec.docsweep_policy == "never_archive":
            raise ValueError(t("engine.never_archive_policy", path=rec.path))
        guard_failed: list[dict] = []
        held_paths, held, plans = _guard_candidates(
            [doc], config, ref_scope=ref_scope, family=False, failed=guard_failed
        )
        if guard_failed:
            raise ValueError("\n".join(str(item.get("error")) for item in guard_failed))
        if held_paths:
            reasons = "\n".join(
                t(
                    "engine.held_line",
                    message=item["message"],
                    referrers=", ".join(item["referrers"]) or "-",
                )
                for item in held
            )
            raise ValueError(t("engine.apply_held", path=rec.path, reasons=reasons))
        if plans and not dry_run:
            _snapshot(plans, [doc], config, held_paths)
        target_key = "discarded" if action == Action.DISCARD.value else "done"
        _check_archive_state(config, target_key)
        _check_doc_state(doc, target_key, allow_type_override=allow_type_override)
        # 移送先の検査はラベルを書き換える前に行う（拒まれた文書のラベルを変えたままにしない）。
        archive_dir = _archive_dir_for(doc, config)
        status_change: UpdateStatusResult | None = None
        if not dry_run:
            # ラベルを書き換えられない（H1 が無い/読めない）まま移送すると、配置と
            # frontmatter が矛盾した archive ファイルになるため共通状態経路を先に通す。
            status_change = _update_doc_state(
                doc, target_key, config, allow_type_override=allow_type_override
            )
        batch = None if dry_run else (batch_id or new_batch_id())
        try:
            dst = archive_file(
                src=path, project_dir=project_dir, archive_dir=archive_dir,
                root=root, project=rec.project, status=target_key, op=action, dry_run=dry_run,
                batch_id=batch,
            )
        except (OSError, UnicodeError, ValueError) as exc:
            raise ValueError(_failed_move_error(exc, status_change)) from exc
        if status_change is not None:
            log_state_rewrite(root, rec.project, status_change, batch_id=batch)
        if not dry_run:
            scope = _repo_scopes(plans).get(rec.project_root)
            refs = move_refs.rewrite_refs(
                [move_refs.Move(path, dst)], project_root=Path(rec.project_root),
                config=config, root=root, project=rec.project, batch_id=batch,
                repo=scope,
            )
            if report is not None:
                report["ref_updates"] = [u.to_dict() for u in refs.updates]
                if refs.failed:
                    report["ref_failed"] = refs.failed
                if plans:
                    report["verify"] = _verify(
                        plans, [(move_refs.Move(path, dst), rec.project_root, root, rec.project)],
                        config,
                    )
        return MoveLogEntry(
            ts="", op=action, project=rec.project, status=target_key, src=rec.path,
            dst=dst.as_posix(), batch_id=batch,
        )

    if action == Action.RESUME.value:
        # 2026-06-23 改修: active/対応中 を in-progress に統合。種別による振り分けは不要に。
        target_key = "in-progress"
        st = sm.by_key(target_key)
        if st:
            _check_doc_state(doc, target_key, allow_type_override=allow_type_override)
        if st and not dry_run:
            _update_doc_state(
                doc, target_key, config, allow_type_override=allow_type_override
            )
            append_move_log(root, MoveLogEntry(ts=_now_iso(), op="resume", project=rec.project, status=target_key, src=rec.path, dst=None))
        return MoveLogEntry(ts="", op="resume", project=rec.project, status=target_key, src=rec.path, dst=None)

    if action == Action.RELABEL.value:
        if not to:
            raise ValueError(t("engine.relabel_requires_to"))
        token = str(to).strip()
        if token.startswith("[") and token.endswith("]"):
            token = token[1:-1].strip()
        st = sm.match(token)
        if st is None:
            raise ValueError(t("engine.unknown_state_label", label=to))
        if watching_days is not None and st.key != "watching":
            raise ValueError(t("engine.watching_days_requires_watching"))
        _check_doc_state(doc, st.key, allow_type_override=allow_type_override)
        if not dry_run:
            relabeled = _update_doc_state(
                doc,
                st.key,
                config,
                allow_type_override=allow_type_override,
                watching_days=watching_days,
            )
            append_move_log(root, MoveLogEntry(ts=_now_iso(), op="relabel", project=rec.project, status=(st.key if st else None), src=rec.path, dst=None))
            if batch_id is not None and st.key in {"done", "discarded"}:
                # 続けて同じバッチで archive へ移す呼び出し側（triage --review 等）のため、undo で
                # 書き戻せるように残す。archive へ向かう遷移では期日は変わらないので、ラベルと
                # frontmatter の値だけで元に戻る。
                log_state_rewrite(root, rec.project, relabeled, batch_id=batch_id)
        return MoveLogEntry(ts="", op="relabel", project=rec.project, status=(st.key if st else None), src=rec.path, dst=None)

    raise ValueError(t("engine.unknown_action", action=action))


def relabel_file(path: Path, new_label: str, config: Config) -> bool:
    """H1 のラベルを new_label（例 "[完了]"）に書き換える。成功で True。

    非 UTF-8 の文書は errors="replace" で読むと U+FFFD 置換が書き戻されて原本破損するため、
    strict で読み、デコード不能なら何もせず False を返す（破壊しない）。コードフェンス内の
    ``# ...`` を H1 と誤認しないよう、位置特定はマスク版で行い書換は原文へ適用する。
    """
    try:
        # newline="" で読み込み、CRLF/LF を文字列にそのまま保持する（読み書きとも変換しない）。
        text = path.open("r", encoding="utf-8", newline="").read()
    except UnicodeDecodeError:
        return False
    # BOM 付きの文書でも 1 行目の H1 を見つけられるよう、BOM を外して探し、書くときに付け直す。
    bom = "﻿" if text.startswith("﻿") else ""
    text = text[len(bom):]
    # マスクは長さを保つので、マスク版で得た start/end を原文 text にそのまま使える。
    m = find_h1(text)
    if not m:
        return False
    captured = m.group(1)
    # MULTILINE の (.*) は CRLF の \r を取り込みうる。元の改行を完全保存するため退避→再付与する。
    cr = "\r" if captured.endswith("\r") else ""
    h1 = captured.rstrip("\r").strip()
    lm = _H1_LABEL_RE.match(h1)
    title = lm.group(2).strip() if lm else h1
    new_h1 = f"# {new_label} {title}".rstrip()
    # 元の改行コードを保ったまま H1 行だけ差し替える（OS 依存の CRLF 変換を避ける）。
    new_text = bom + text[: m.start()] + new_h1 + cr + text[m.end():]
    # atomic.py 冒頭の宣言「全ての書き込み API はこのヘルパ経由で MD を更新する」に沿って
    # write_atomic 経由へ寄せる。これによりバックアップ・原子的差し替え（tmp → os.replace）が
    # 効き、Web UI 編集中の md を CLI/MCP 側から書き換える race が壊れにくくなる。
    write_atomic(path, new_text)
    return True
