"""``archive_done`` — ``[完了]`` / ``[廃止]`` のみ archive 移送する閉じた口 + Undo。

不変条件:
- ``[様子見]`` は明示指定でも拒否（寝かせを守る）
- ``[完了]`` / ``[廃止]`` 以外は absolutely 移送しない
- ``docsweep_policy: never_archive`` は ``[完了]`` / ``[廃止]`` でも移さない（skipped に出す）
- ``archive_refs.scope: repo`` の project は sweep と同じく、移す前に止め（held。skipped にも
  理由つきで出す）、repo 全体の参照を書き換え、移した後に検証する（verify）
- 物理削除は持たない（最悪 archive 止まり）
- 同名衝突は連番 ``_2``（archive.dedupe_path 経由）

呼び出し側:
- MCP: ``archive_done(paths=[...]|auto=True)``
- Web UI: ``POST /api/cards/<path>/archive``
- 内部: ``update_status`` で ``[完了]`` / ``[廃止]`` 指定時の自動連携

Undo:
- ``archive_done`` は実行ごとに ``batch_id`` を生成し、全エントリにマーク
- ``undo_last_batch`` は最新の未復元バッチを逆操作（dst → src へ shutil.move）
- 移送に伴う参照の書き換え（``ref_rewrite``）と、移送の直前に書き換えた状態
  （``state_rewrite``: H1 のラベルと frontmatter の値）も同じバッチで元へ戻す
- provenance 台帳の ``work_path`` も元の場所へ付け替える（移送時の付け替えの逆）
- restore エントリを ``moves.jsonl`` に追記し、二重 Undo を防ぐ
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from pathlib import Path

from .. import move_refs
from ..archive import _now_iso, append_move_log, move_log_path, new_batch_id
from ..archive_guard import _settings_layer
from ..atomic import ConflictError
from ..config import Config, project_work_settings, resolve_work_dir
from ..engine import (
    _guard_candidates,
    _is_held,
    _preview_verify,
    _project_dir_for,
    _repo_scopes,
    _snapshot,
    _verify,
    archive_doc,
    run_scan,
)
from ..i18n import t
from ..models import MoveLogEntry
from ..provenance import follow_move_safely
from ..queue_trust import trusted_queue_target
from ..scan import (
    ALWAYS_SKIP_DIRS,
    detect_project_root,
    is_in_bases,
    named_project_bases,
    refresh_index,
    work_dir_aliases,
)
from .status import (
    STATE_RESTORE_OP,
    STATE_REWRITE_OP,
    UpdateStatusResult,
    log_state_restore,
    log_state_rewrite,
    revert_state_rewrite,
)

# archive 可能な内部状態キー。新しい状態を増やすときは states.archive 属性と整合させる。
_ARCHIVABLE_KEYS: frozenset[str] = frozenset({"done", "discarded"})


@dataclass
class ArchiveMoveEntry:
    src: str
    dst: str
    label: str | None
    state: str | None


@dataclass
class ArchiveSkipEntry:
    path: str
    reason: str


@dataclass
class ArchiveDoneResult:
    moved: list[ArchiveMoveEntry] = field(default_factory=list)
    skipped: list[ArchiveSkipEntry] = field(default_factory=list)
    failed: list[dict] = field(default_factory=list)
    ref_updates: list[dict] = field(default_factory=list)
    ref_failed: list[dict] = field(default_factory=list)
    # ``archive_refs.scope: repo`` の project で、移す前に止めた文書と、移した後の検証
    # （dry-run では見込み）。sweep と同じく、repo の範囲を使ったときだけ出す。
    held: list[dict] = field(default_factory=list)
    verify: dict | None = None

    def to_dict(self) -> dict:
        data = {
            "moved": [
                {"from": m.src, "to": m.dst, "label": m.label, "state": m.state}
                for m in self.moved
            ],
            "skipped": [{"path": s.path, "reason": s.reason} for s in self.skipped],
            "failed": list(self.failed),
            "ref_updates": list(self.ref_updates),
        }
        if self.ref_failed:
            data["ref_failed"] = list(self.ref_failed)
        if self.held:
            data["held"] = list(self.held)
        if self.verify is not None:
            data["verify"] = self.verify
        return data


def archive_done(
    *,
    config: Config,
    paths: list[str] | None = None,
    auto: bool = False,
    dry_run: bool = False,
    state_changes: Mapping[str, UpdateStatusResult] | None = None,
) -> ArchiveDoneResult:
    """``[完了]`` / ``[廃止]`` のファイルを archive へ移送する。

    Args:
        config: スキャン設定
        paths: 明示指定する絶対 or 相対パス（空 or None かつ auto=True で全件処理）
        auto: True 時は全プロジェクトの archive 可能ファイルを一括処理
        dry_run: True で実移送せず処理予定だけ返す
        state_changes: 移送の直前にラベルを書き換えた文書（``update_status`` の結果・パスで引く）。
            Web / MCP で ``[完了]`` にして続けて移すときに渡すと、undo でラベルも元に戻る。
    """
    result = ArchiveDoneResult()
    scan_result = run_scan(config)
    target_paths: set[str] | None = None
    if paths:
        target_paths = {Path(p).resolve().as_posix() for p in paths}
    elif not auto:
        # paths も auto も指定なしは何もしない（破壊安全側）。
        return result

    # 同一実行を識別する batch_id（Undo で逆引きするため）。dry_run でも一応振っておく。
    batch_id = new_batch_id()
    ref_moves: list[tuple[move_refs.Move, str, Path, str]] = []
    candidates = []
    archivable = _ARCHIVABLE_KEYS & config.state_model.archivable_keys

    for doc in scan_result.docs:
        rec = doc.record
        if target_paths is not None and rec.path not in target_paths:
            continue
        if rec.state not in archivable:
            if target_paths is not None and rec.path in target_paths:
                result.skipped.append(
                    ArchiveSkipEntry(
                        path=rec.path,
                        reason=t(
                            "services_archive.skip_not_archivable",
                            label=rec.state_label or "[?]",
                        ),
                    )
                )
            continue
        if rec.docsweep_policy == "never_archive":
            # sweep / promote / apply と同じく、記録として残す指定の文書は移さない。
            result.skipped.append(
                ArchiveSkipEntry(
                    path=rec.path, reason=t("engine.never_archive_policy", path=rec.path)
                )
            )
            continue
        if target_paths is None and not rec.auto_movable:
            continue
        candidates.append(doc)

    # archive_refs.scope: repo の project は、sweep / promote / apply / release close と同じく
    # 移す前に止め、repo 全体の参照を書き換え、移した後に検証する（看板・MCP も同じ守り）。
    held_paths, held, plans = _guard_candidates(
        candidates, config, ref_scope=None, family=True, failed=result.failed
    )
    if plans and not dry_run:
        _snapshot(plans, candidates, config, held_paths)
    held_by_path: dict[str, list[dict]] = {}
    for item in held:
        held_by_path.setdefault(os.path.normcase(os.path.abspath(item["path"])), []).append(item)

    preview_dsts: set[Path] = set()
    for doc in candidates:
        rec = doc.record
        if _is_held(rec, held_paths):
            reasons = held_by_path.get(os.path.normcase(os.path.abspath(rec.path)), [])
            reason_text = " / ".join(
                t(
                    "engine.held_line",
                    message=item["message"],
                    referrers=", ".join(item["referrers"]) or "-",
                ).removeprefix("- ")
                for item in reasons
            ) or t("services_archive.skip_guard_failed")
            result.skipped.append(
                ArchiveSkipEntry(
                    path=rec.path, reason=t("services_archive.skip_held", reasons=reason_text)
                )
            )
            continue
        try:
            _project_dir, root = _project_dir_for(doc, config)
            entry = archive_doc(
                doc, config, dry_run=dry_run, batch_id=batch_id, rewrite_refs=False,
                preview_dsts=preview_dsts,
            )
        except (OSError, UnicodeError, ValueError) as exc:
            result.failed.append({"path": rec.path, "error": str(exc)})
            continue
        change = (state_changes or {}).get(rec.path)
        if change is not None and not dry_run:
            log_state_rewrite(root, rec.project, change, batch_id=batch_id)
        ref_moves.append(
            (move_refs.Move(Path(entry.src), Path(entry.dst or "")), rec.project_root, root, rec.project)
        )
        result.moved.append(
            ArchiveMoveEntry(
                src=entry.src,
                dst=entry.dst or "",
                label=rec.state_label,
                state=rec.state,
            )
        )

    if target_paths is not None:
        seen = {m.src for m in result.moved} | {s.path for s in result.skipped}
        for p in target_paths - seen:
            result.skipped.append(
                ArchiveSkipEntry(path=p, reason=t("services_archive.skip_not_found"))
            )

    # 親と子を同じ実行で移しても子の参照が新しい場所を向くよう、移し終えてから 1 回で書き換える。
    refs = move_refs.rewrite_refs_by_project(
        ref_moves, config=config, batch_id=batch_id, dry_run=dry_run,
        repo_scopes=_repo_scopes(plans),
    )
    result.ref_updates = [u.to_dict() for u in refs.updates]
    result.ref_failed = refs.failed
    result.held = held
    result.verify = (
        _preview_verify(plans, ref_moves, config) if dry_run else _verify(plans, ref_moves, config)
    )
    return result


@dataclass
class UndoEntry:
    src: str   # 復元先（元の場所）
    dst: str   # 復元元（archive 配下）
    project: str
    state: str | None


@dataclass
class UndoResult:
    batch_id: str | None
    restored: list[UndoEntry] = field(default_factory=list)
    failed: list[dict] = field(default_factory=list)
    refs_restored: list[dict] = field(default_factory=list)
    states_restored: list[dict] = field(default_factory=list)
    # archive した文書がもう無いので飛ばした、``batch_id`` より新しいバッチの文書。
    skipped: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "batch_id": self.batch_id,
            "restored": [
                {"from": e.dst, "to": e.src, "project": e.project, "state": e.state}
                for e in self.restored
            ],
            "failed": list(self.failed),
            "refs_restored": list(self.refs_restored),
            "states_restored": list(self.states_restored),
            "skipped": list(self.skipped),
        }


# ファイルの移動として Undo できる op。ref_rewrite はこれらに付随して戻す。
# discard は ``apply --action discard`` / ``triage --review`` の廃止で書かれる。
_UNDOABLE_MOVE_OPS: frozenset[str] = frozenset({"archive", "promote", "discard", "move"})


def _read_log(root: Path) -> list[dict]:
    p = move_log_path(root)
    if not p.is_file():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


# ---- 移動ログを信頼しない検査 ----------------------------------------------------
#
# moves.jsonl は scan root の下（``<root>/.docsweep/``）にあり、clone したリポジトリが commit
# した記録や、ほかの機械の記録が混ざりうる。undo はファイルを動かし本文を書き換えるので、
# 実行する前に 1 行ずつ「docsweep が書く形か」「その root（または queue の実体）の中か」を
# 確かめ、外れた行は動かさない。

# archive / promote / discard / move で動かす文書の拡張子（scan の対象と同じ）。
_UNDO_MOVE_EXTENSIONS: frozenset[str] = frozenset({".md", ".html", ".htm"})
_STATE_FIELD_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")


class _UndoBounds:
    """1 つの scan root について、undo で触ってよい場所を決める。"""

    def __init__(self, root: Path, config: Config) -> None:
        self._root = Path(root)
        self._config = config
        self._root_real: Path | None = None
        self._alias_bases: list[Path] | None = None
        self._ref_extensions: frozenset[str] | None = None

    def _root_base(self) -> Path:
        if self._root_real is None:
            try:
                self._root_real = self._root.resolve()
            except OSError:
                self._root_real = Path(os.path.abspath(self._root))
        return self._root_real

    def _aliases(self) -> list[Path]:
        # queue を junction / symlink で root の外へ出している project の、queue の実体。
        # 利用者が作った link と言えるもの（junction か、global config の trusted_queue_dirs で
        # 宣言した先への git に追跡されていない symlink で、ルート・ホーム・project・スキャンルートや
        # その祖先を指していない）だけを足す。clone やコピーで来た link の先は触らない。
        if self._alias_bases is None:
            bases: list[Path] = []
            try:
                aliases = work_dir_aliases(self._root_base(), self._config)
            except (OSError, ValueError):
                aliases = {}
            for real, project in aliases.items():
                try:
                    queue = resolve_work_dir(
                        project, project_work_settings(project, self._config)[0]
                    )
                except (OSError, ValueError):
                    continue
                if trusted_queue_target(project, queue, self._config) == real:
                    bases.append(real)
            self._alias_bases = bases
        return self._alias_bases

    def _global_archive_base(self) -> Path | None:
        # 利用者自身の ~/.docsweep/config.yaml に絶対パスで書いた archive 先だけは root の外を許す。
        if not self._config.archive_dir_from_global:
            return None
        raw = os.path.expanduser(str(self._config.archive_dir or ""))
        if not raw or not os.path.isabs(raw):
            return None
        try:
            return Path(raw).resolve()
        except OSError:
            return None

    def ref_extensions(self) -> frozenset[str]:
        if self._ref_extensions is None:
            exts = {ext.lower() for ext in move_refs.DEFAULT_REWRITE_EXTENSIONS}
            try:
                layer = _settings_layer(self._config.archive_refs_base, "~/.docsweep/config.yaml")
            except ValueError:
                layer = {}
            exts.update(str(ext).lower() for ext in layer.get("rewrite_extensions", ()))
            self._ref_extensions = frozenset(exts)
        return self._ref_extensions

    def check_path(
        self, raw: object, *, extensions: frozenset[str], archive_side: bool = False
    ) -> str | None:
        """問題があれば理由（短い英字）を返す。触ってよければ None。"""
        if not isinstance(raw, str) or not raw:
            return "missing_path"
        path = Path(raw)
        if not path.is_absolute():
            return "not_absolute"
        try:
            real = path.resolve()
        except (OSError, RuntimeError):
            return "unresolvable"
        if real.suffix.lower() not in extensions or path.suffix.lower() not in extensions:
            return "extension"
        bases = [self._root_base()]
        rel = _relative_inside(real, bases)
        if rel is None:
            rel = _relative_inside(real, self._aliases())
        if rel is None and archive_side:
            base = self._global_archive_base()
            rel = _relative_inside(real, [base] if base is not None else [])
        if rel is None:
            return "outside_root"
        if any(part in ALWAYS_SKIP_DIRS for part in rel.parts):
            return "protected_dir"
        return None

    def check_entry(self, entry: dict) -> str | None:
        """undo で実行する行（移動・参照の書き換え・状態の書き換え）を検査する。"""
        op = entry.get("op")
        if op in _UNDOABLE_MOVE_OPS:
            return (
                self.check_path(entry.get("src"), extensions=_UNDO_MOVE_EXTENSIONS)
                or self.check_path(
                    entry.get("dst"), extensions=_UNDO_MOVE_EXTENSIONS, archive_side=True
                )
            )
        if op == "ref_rewrite":
            field_name = entry.get("field")
            if field_name not in (*move_refs.REF_FIELDS, "body"):
                return "unknown_field"
            after = entry.get("after")
            items = after if isinstance(after, list) else [after]
            if not items or any(not isinstance(item, str) or not item for item in items):
                return "empty_after"
            return self.check_path(entry.get("src"), extensions=self.ref_extensions())
        if op == STATE_REWRITE_OP:
            field_name = entry.get("field")
            if (
                not isinstance(field_name, str)
                or not field_name
                or not set(field_name) <= _STATE_FIELD_CHARS
            ):
                return "unknown_field"
            for value in (entry.get("before"), entry.get("after")):
                if value is not None and (
                    not isinstance(value, str) or "\n" in value or "\r" in value
                ):
                    return "bad_value"
            return self.check_path(entry.get("src"), extensions=_UNDO_MOVE_EXTENSIONS)
        return None


def _relative_inside(real: Path, bases: list[Path]) -> Path | None:
    for base in bases:
        try:
            return real.relative_to(base)
        except ValueError:
            continue
    return None


def _path_key(value: str) -> str:
    """Normalize a move-log path for matching archive and restore entries."""
    try:
        return os.path.normcase(os.path.normpath(os.path.abspath(value)))
    except (OSError, TypeError, ValueError):
        return os.path.normcase(os.path.normpath(str(value)))


def _undo_key(entry: dict) -> tuple[str, str] | None:
    """Return ``(archive_path, original_path)`` for a move-log entry."""
    src = entry.get("src")
    dst = entry.get("dst")
    if not src or not dst:
        return None
    # archive/promote: src=original, dst=archive
    # restore: src=archive, dst=original
    if entry.get("op") == "restore":
        return _path_key(str(src)), _path_key(str(dst))
    return _path_key(str(dst)), _path_key(str(src))


class _RestoredItems:
    """移動ログの ``restore`` 行から、どのバッチのどの項目を戻し済みかを引く。

    同じ文書を archive → undo → もう一度 archive すると、archive 側と元の場所の組は前と同じに
    なる。組だけで照合すると、新しいバッチの項目まで「戻し済み」と見なしてしまうので、
    restore 行に書いた batch_id も合わせて照合する。batch_id の無い古い restore 行だけは、
    今までどおり組だけで照合する。
    """

    def __init__(self, entries: list[dict]) -> None:
        self._by_batch: set[tuple[str, tuple[str, str]]] = set()
        self._legacy: set[tuple[str, str]] = set()
        for e in entries:
            if e.get("op") != "restore":
                continue
            key = _undo_key(e)
            if key is None:
                continue
            bid = e.get("batch_id")
            if bid:
                self._by_batch.add((str(bid), key))
            else:
                self._legacy.add(key)

    def __contains__(self, entry: object) -> bool:
        if not isinstance(entry, dict):
            return False
        key = _undo_key(entry)
        if key is None:
            return False
        if key in self._legacy:
            return True
        bid = entry.get("batch_id")
        return bool(bid) and (str(bid), key) in self._by_batch


def _parse_ts(value: object) -> datetime | None:
    """移動ログの ts（offset 付きの ISO 8601）を比べられる形にする。読めなければ None。"""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        try:
            parsed = parsed.astimezone()
        except (OSError, OverflowError, ValueError):
            return None
    return parsed


def _batch_time(entries: list[dict], bid: str) -> datetime | None:
    """そのバッチで最後に移した時刻。ts の無い行しか無ければ None。"""
    latest: datetime | None = None
    for e in entries:
        if e.get("batch_id") != bid or e.get("op") not in _UNDOABLE_MOVE_OPS:
            continue
        parsed = _parse_ts(e.get("ts"))
        if parsed is not None and (latest is None or parsed > latest):
            latest = parsed
    return latest


def _ref_key(entry: dict) -> tuple[str, str, str, str, str]:
    """``ref_rewrite`` と、それを取り消した ``ref_restore`` を突き合わせるキー。"""
    return (
        _path_key(str(entry.get("src") or "")),
        str(entry.get("field") or ""),
        json.dumps(entry.get("before"), ensure_ascii=False),
        json.dumps(entry.get("after"), ensure_ascii=False),
        json.dumps(entry.get("offsets")),
    )


def _restore_ref_rewrites(
    root: Path, entries: list[dict], bid: str, result: UndoResult
) -> None:
    """バッチの参照書き換えを新しい順に戻す（ファイルを元の場所へ戻す前に行う）。

    記録の場所は archive の中なので、前の undo で先に戻した文書は、元の場所のほうを書き戻す。
    """
    restored = {
        _ref_key(e) for e in entries
        if e.get("op") == "ref_restore" and e.get("batch_id") == bid
    }
    rewrites = [
        e for e in entries
        if e.get("op") == "ref_rewrite" and e.get("batch_id") == bid
    ]
    restored_items = _RestoredItems(entries)
    back = {
        _path_key(str(e["dst"])): str(e["src"]) for e in entries
        if e.get("op") in _UNDOABLE_MOVE_OPS and e.get("batch_id") == bid and e in restored_items
    }
    for entry in reversed(rewrites):
        if _ref_key(entry) in restored:
            continue
        here = back.get(_path_key(str(entry.get("src") or "")))
        try:
            undone = move_refs.revert_ref_rewrite({**entry, "src": here} if here else entry)
        except (OSError, UnicodeError, ValueError, ConflictError) as exc:
            result.failed.append({
                "path": str(entry.get("src") or ""),
                "field": entry.get("field"),
                "error": str(exc),
            })
            continue
        path, undone.path = undone.path, str(entry["src"])  # 記録は ref_rewrite の行と突き合わせる
        move_refs.log_ref_restore(root, str(entry.get("project") or ""), undone, batch_id=bid)
        result.refs_restored.append({
            "path": path,
            "field": undone.field,
            "from": undone.after,
            "to": undone.before,
        })


def _state_key(entry: dict) -> tuple[str, str, str, str]:
    """``state_rewrite`` と、それを書き戻した ``state_restore`` を突き合わせるキー。"""
    return (
        _path_key(str(entry.get("src") or "")),
        str(entry.get("field") or ""),
        json.dumps(entry.get("before"), ensure_ascii=False),
        json.dumps(entry.get("after"), ensure_ascii=False),
    )


def _restore_state_rewrites(
    root: Path, entries: list[dict], bid: str, result: UndoResult, *, still_archived: set[str]
) -> None:
    """移送の直前に書き換えたラベルを書き戻す（ファイルを元の場所へ戻した後に行う）。

    ``still_archived`` は今回も元へ戻せなかった文書の元の場所。その場所に別の文書が
    あるかもしれないので、書き戻さない（移送を戻せた次の undo で書き戻す）。
    """
    restored = {
        _state_key(e) for e in entries
        if e.get("op") == STATE_RESTORE_OP and e.get("batch_id") == bid
    }
    rewrites = [
        e for e in entries
        if e.get("op") == STATE_REWRITE_OP and e.get("batch_id") == bid
    ]
    for entry in reversed(rewrites):
        if _state_key(entry) in restored:
            continue
        if _path_key(str(entry.get("src") or "")) in still_archived:
            continue
        try:
            revert_state_rewrite(entry)
        except (OSError, UnicodeError, ValueError, ConflictError) as exc:
            result.failed.append({
                "path": str(entry.get("src") or ""),
                "field": entry.get("field"),
                "error": str(exc),
            })
            continue
        log_state_restore(root, str(entry.get("project") or ""), entry, batch_id=bid)
        result.states_restored.append({
            "path": str(entry.get("src") or ""),
            "field": entry.get("field"),
            "from": entry.get("after"),
            "to": entry.get("before"),
        })


def _restored_project_dir(path: Path, root: Path, config: Config) -> Path | None:
    """元へ戻した文書の project root（scan と同じ判定）。特定できなければ None。

    移動ログのパスは実体側なので、queue が junction なら repo の外を指す。marker を上へ辿る前に
    work_dir の実体 → 宣言元 project の対応表で引き戻す（``detect_project_root`` の順序）。
    対応表を作るには root 配下の走査が要るので、provenance を使っている文書のときだけ呼ばれる
    （``follow_move_safely`` に関数で渡す）。スキャンルートの外で見つかった marker は別物なので採らない。
    """
    try:
        scan_root = root.resolve()
        project = detect_project_root(
            path.parent, scan_root, config.project_markers, {}, work_dir_aliases(scan_root, config)
        )
        project.relative_to(scan_root)
    except (OSError, ValueError):
        return None
    return project


def _find_latest_undoable_batch(
    entries: list[dict], *, exclude: set[str] | None = None
) -> str | None:
    """最新の「まだ復元されていない」archive/promote/move バッチの batch_id を返す。

    部分復元されたバッチは残りの項目があれば選び直す。全項目が restore
    済みなら飛ばし、次に古いバッチを返す。batch_id を持たない古いエントリは
    Undo 対象外（None を返す）。``exclude`` のバッチも飛ばす。
    """
    restored_items = _RestoredItems(entries)
    for e in reversed(entries):
        if e.get("op") not in _UNDOABLE_MOVE_OPS:
            continue
        bid = e.get("batch_id")
        if not bid or bid in (exclude or ()):
            continue
        if e in restored_items:
            continue
        return bid
    return None


def _is_deleted(path: Path) -> bool:
    """文書が消された（動かされた）と言えるときだけ True。ドライブごと見えないときは False。"""
    try:
        path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return not path.anchor or Path(path.anchor).exists()
    except OSError:
        return False
    return False


def _pending_items(entries: list[dict], bid: str) -> list[dict]:
    """バッチ ``bid`` の移動のうち、まだ戻していない行。"""
    restored_items = _RestoredItems(entries)
    return [
        e for e in entries
        if e.get("batch_id") == bid
        and e.get("op") in _UNDOABLE_MOVE_OPS
        and e not in restored_items
    ]


def _entries_in(entries: list[dict], bases: list[Path]) -> list[dict]:
    """``bases`` の中の文書の行と、その移動に合わせて外の文書（README など）を直した行。

    外の文書の参照は、同じ操作で同じプロジェクトから動かした文書のうち、まだ戻していない物が全部
    ``bases`` の中のときだけ一緒に戻す（一部だけ戻すと、まだ archive にある文書への参照まで元へ戻る）。
    """
    kept: list[tuple[dict, bool]] = [
        (e, any(e.get(key) and is_in_bases(str(e[key]), bases) for key in ("src", "dst")))
        for e in entries if isinstance(e, dict)
    ]
    restored_items = _RestoredItems([e for e, _is_inside in kept])
    named: set[tuple[str, str]] = set()
    left_outside: set[tuple[str, str]] = set()
    for e, is_inside in kept:
        if e.get("op") in _UNDOABLE_MOVE_OPS and e.get("batch_id"):
            key = (str(e.get("batch_id")), str(e.get("project")))
            if is_inside:
                named.add(key)
            elif e not in restored_items:
                left_outside.add(key)
    whole = named - left_outside
    return [
        e for e, is_inside in kept
        if is_inside or (str(e.get("batch_id")), str(e.get("project"))) in whole
    ]


def undo_last_batch(*, config: Config) -> UndoResult:
    """直近の archive バッチ（最新の未復元 batch_id）を逆操作で元の場所へ戻す。

    全部の root の移動ログから未復元のバッチを集め、最後に移した時刻（ts）がいちばん新しい
    バッチを選ぶ（ts の読めないバッチは後回し。同じ時刻なら roots の並び順で先の root）。
    1 回の操作で複数の root をまたいで移したバッチ（同じ batch_id）は、全部の root で
    まとめて戻す。restore エントリを追記して二重 Undo を防ぐ。

    残りの文書が全部 archive から消されているバッチは戻しようがないので、``skipped`` に出して
    1 つ前のバッチへ進む（止まり続けると、それより前の archive も戻せない）。飛ばしたことは
    記録しないので、文書を archive へ戻せば次の undo で戻せる。
    """
    result = UndoResult(batch_id=None)
    logs: list[tuple[Path, list[dict], list[tuple[dict, str]]]] = []
    named = named_project_bases(config)
    for root in config.roots:
        raw_entries = _read_log(root)
        if named:
            # ``--project-dir`` で名指しされたとき、ほかのプロジェクトの文書は戻さない。
            raw_entries = _entries_in(raw_entries, named)
        # 記録を信頼しない: 実行する行は、その root（か queue の実体）の中の文書だけを指す
        # docsweep の形の行に限る。外れた行はバッチ選びにも使わない（仕込まれた行が利用者の
        # 正規のバッチの undo を塞がないように）。
        bounds = _UndoBounds(Path(root), config)
        rejected: list[tuple[dict, str]] = []
        entries: list[dict] = []
        for e in raw_entries:
            reason = bounds.check_entry(e) if isinstance(e, dict) else "not_mapping"
            if reason is None:
                entries.append(e)
            elif isinstance(e, dict):
                rejected.append((e, reason))
        logs.append((root, entries, rejected))
    passed: set[str] = set()
    while True:
        bid = _newest_batch([entries for _root, entries, _rejected in logs], exclude=passed)
        if bid is None:
            return result
        pending = [e for _root, entries, _rejected in logs for e in _pending_items(entries, bid)]
        if not all(_is_deleted(Path(str(e["dst"]))) for e in pending):
            break
        passed.add(bid)
        result.skipped.extend(
            {"path": str(e["dst"]), "batch_id": bid, "reason": t("services_archive.undo_source_missing")}
            for e in pending
        )
    result.batch_id = bid
    for root, entries, rejected in logs:
        before = len(result.restored)
        _undo_batch_in_root(root, entries, rejected, bid, config, result)
        # sweep が索引から外した行を戻す。プロジェクトを調べるのは、索引を使っているときだけ。
        refresh_index(config, (
            project for entry in result.restored[before:]
            if (project := _restored_project_dir(Path(entry.src), root, config)) is not None
        ))
    return result


def _newest_batch(logs: list[list[dict]], *, exclude: set[str]) -> str | None:
    """root ごとの移動ログ（roots の並び順）から、いちばん新しい未復元のバッチを選ぶ。"""
    candidates: list[tuple[bool, datetime | None, int, str]] = []
    for index, entries in enumerate(logs):
        bid = _find_latest_undoable_batch(entries, exclude=exclude)
        if bid:
            when = _batch_time(entries, bid)
            candidates.append((when is not None, when, index, bid))
    if not candidates:
        return None
    timed = [c for c in candidates if c[0]]
    if timed:
        newest = max(c[1] for c in timed)  # type: ignore[type-var]
        return min((c for c in timed if c[1] == newest), key=lambda c: c[2])[3]
    return min(candidates, key=lambda c: c[2])[3]


def _undo_batch_in_root(
    root: Path,
    entries: list[dict],
    rejected: list[tuple[dict, str]],
    bid: str,
    config: Config,
    result: UndoResult,
) -> None:
    """1 つの root の移動ログにある、バッチ ``bid`` のまだ戻していない分を戻す。"""
    # A previous undo may have restored only some entries in a batch.  Do
    # not attempt to move those files a second time; continue with the
    # remaining items in the same batch.
    batch = _pending_items(entries, bid)
    if not any(e.get("batch_id") == bid for e in entries) and not any(
        e.get("batch_id") == bid for e, _reason in rejected
    ):
        return
    for e, reason in rejected:
        if e.get("batch_id") == bid:
            result.failed.append({
                "path": str(e.get("src") or ""),
                "field": e.get("field"),
                "error": t("services_archive.undo_entry_rejected", reason=reason),
            })
    # 参照の書き換えは移動の後に行ったので、先に戻す（書き換えた文書が同じバッチで
    # 動いていても、記録した場所にあるうちに戻せる）。
    _restore_ref_rewrites(root, entries, bid, result)
    still_archived: set[str] = set()
    for entry in batch:
        still_archived.add(_path_key(str(entry["src"])))
        src = Path(entry["src"])  # 元の場所
        dst = Path(entry.get("dst") or "")  # archive 配下
        if not dst.is_file():
            result.failed.append(
                {"path": str(dst), "error": t("services_archive.undo_source_missing")}
            )
            continue
        if src.exists():
            result.failed.append(
                {"path": str(src), "error": t("services_archive.undo_destination_exists")}
            )
            continue
        try:
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(src))
        except OSError as e:
            result.failed.append({"path": str(dst), "error": str(e)})
            continue
        # restore エントリを追記（同じ batch_id を付けて二重 Undo を防ぐ）
        append_move_log(
            root,
            MoveLogEntry(
                ts=_now_iso(), op="restore",
                project=entry.get("project") or "",
                status=entry.get("status"),
                src=str(dst), dst=str(src),
                batch_id=bid,
            ),
        )
        # provenance 台帳の work_path も戻した場所へ付け替える（失敗しても復元は戻さない）。
        follow_move_safely(
            dst, src, project_dir=partial(_restored_project_dir, src, root, config)
        )
        result.restored.append(UndoEntry(
            src=str(src), dst=str(dst),
            project=entry.get("project") or "",
            state=entry.get("status"),
        ))
        still_archived.discard(_path_key(str(src)))
    # 移送の直前に書き換えたラベルは、ファイルを元の場所へ戻してから書き戻す。
    _restore_state_rewrites(root, entries, bid, result, still_archived=still_archived)
