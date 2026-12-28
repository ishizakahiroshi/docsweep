"""archive 移送と移動ログ JSONL。

- 場所は config 可変（既定 archive/）。同名衝突は連番（_2）。
- 移動ログ {ts, op, project, status, src, dst} を JSONL 追記（eject/復元の土台）。
- 同一ボリューム前提に依存しない（別ボリュームのときは shutil.move で吸収）。
- 移送した文書の provenance 台帳の work_path も移送先へ付け替える（provenance.follow_move）。
"""

from __future__ import annotations

import errno
import json
import importlib
import os
import shutil
import stat
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import BinaryIO, Iterator

from .i18n import t
from .models import MoveLogEntry
from .provenance import follow_move_safely

MOVE_LOG_NAME = "moves.jsonl"


class ArchiveTransactionError(OSError):
    """A move or its log entry could not be committed atomically."""

    def __init__(self, details: dict):
        self.details = details
        super().__init__(json.dumps(details, ensure_ascii=False))


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def dedupe_path(dst: Path, *, reserved: set[Path] | None = None) -> Path:
    """実在する名前と、同じ下見で決まった名前を避けて _2, _3... を付ける。"""
    candidate = dst
    n = 2
    while candidate.exists() or (reserved is not None and candidate in reserved):
        candidate = dst.with_name(f"{dst.stem}_{n}{dst.suffix}")
        n += 1
    if reserved is not None:
        reserved.add(candidate)
    return candidate


def _reserve_destination(dst: Path) -> Path:
    """Atomically reserve an archive filename without replacing an existing file.

    ``dedupe_path`` alone has a check-then-use race: two archive workers can
    both observe the same free name and the later ``shutil.move`` can replace
    the first document.  Creating the candidate with ``O_EXCL`` makes the
    choice itself atomic.  The empty placeholder belongs to this operation
    and is replaced only after the reservation succeeds.
    """
    stem, suffix, parent = dst.stem, dst.suffix, dst.parent
    n = 1
    while True:
        candidate = dst if n == 1 else parent / f"{stem}_{n}{suffix}"
        try:
            fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            n += 1
            continue
        os.close(fd)
        return candidate


def move_log_path(root: Path) -> Path:
    return root / ".docsweep" / MOVE_LOG_NAME


def new_batch_id() -> str:
    """利用者の 1 回の操作で動かした文書をまとめる ID（``docsweep undo`` はこの単位で戻す）。"""
    return uuid.uuid4().hex[:12]


@contextmanager
def _move_log_lock(root: Path) -> Iterator[BinaryIO]:
    """Serialize move-log append/rollback across archive workers."""
    lock_path = move_log_path(root).with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as lock_file:
        # os.name ではなく sys.platform で分ける（mypy が OS ごとに片方を読み飛ばせるように。
        # os.name だと Linux の型検査が msvcrt の属性を探して落ちる）
        if sys.platform == "win32":
            import msvcrt

            # 空のファイルのままでも先頭の 1 バイトを lock できる。先に 1 バイト書いておく形は、
            # 同時に始めた相手がもう lock していると、その書き込みが Permission denied になる。
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield lock_file
            finally:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl = importlib.import_module("fcntl")

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield lock_file
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def append_move_log(root: Path, entry: MoveLogEntry) -> None:
    p = move_log_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry.to_dict(), ensure_ascii=False) + "\n")


def _move_into_reserved(src: Path, dst: Path) -> None:
    """``src`` を、この操作が予約した空のファイル ``dst`` へ移す。

    同じボリュームでは ``os.replace`` で 1 回で置き換わる（途中で止まっても二重にならず、
    読み取り専用の文書も移せる）。別のボリュームのときだけ「写して元を消す」にする。
    """
    try:
        try:
            os.replace(src, dst)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            shutil.move(str(src), str(dst))
    except Exception as exc:
        # 予約した空のファイルと、途中までの写しを片付ける。元が消えていて中身のある写しだけは、
        # 最後の 1 つなので残す（空のままなら、ほかの操作が元を先に動かしただけなので消す）。
        if not src.exists() and dst.exists() and dst.stat().st_size > 0:
            raise
        try:
            # 読み取り専用の文書の写しは、Windows では書き込み可に戻さないと消せない。
            os.chmod(dst, stat.S_IWRITE | stat.S_IREAD)
            dst.unlink()
        except FileNotFoundError:
            pass
        except OSError as cleanup_exc:
            raise OSError(
                t("archive.partial_copy_left", path=dst, error=exc, cleanup=cleanup_exc)
            ) from exc
        raise


def archive_file(
    *,
    src: Path,
    project_dir: Path,
    archive_dir: str,
    root: Path,
    project: str,
    status: str | None,
    op: str = "archive",
    dry_run: bool = False,
    batch_id: str | None = None,
    strict_collision: bool = False,
    preview_dsts: set[Path] | None = None,
) -> Path:
    """src を project_dir/<archive_dir>/ へ移送し、移動ログに記録する。移送先を返す。

    ``batch_id`` を与えると JSONL の同名フィールドに記録され、後で Undo で逆引きできる。
    """
    src = src.resolve()
    dest_dir = (project_dir / archive_dir).resolve()
    if src.parent == dest_dir:
        # 移送先にもうある文書を「移す」と、自分自身と名前がぶつかって _2 へ改名してしまう。
        raise ValueError(t("archive.already_in_destination", path=src))

    if dry_run:
        return dedupe_path(dest_dir / src.name, reserved=preview_dsts)

    log_path = move_log_path(root)
    # lock は移す前に取る。取れないときに、記録の無い移送だけが残ると undo で戻せない。
    with _move_log_lock(root):
        dest_dir.mkdir(parents=True, exist_ok=True)
        requested = dest_dir / src.name
        if strict_collision:
            try:
                fd = os.open(requested, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError as exc:
                raise FileExistsError(
                    t("archive.move_destination_exists", path=requested)
                ) from exc
            os.close(fd)
            dst = requested
        else:
            dst = _reserve_destination(requested)
        _move_into_reserved(src, dst)
        log_existed = log_path.is_file()
        try:
            log_size = log_path.stat().st_size if log_existed else 0
        except OSError as exc:
            preflight_rollback_error: str | None = None
            try:
                if dst.exists() and not src.exists():
                    shutil.move(str(dst), str(src))
            except Exception as rollback_exc:
                preflight_rollback_error = str(rollback_exc)
            raise ArchiveTransactionError(
                {
                    "reason": (
                        "rollback_failed"
                        if preflight_rollback_error
                        else "move_log_preflight_failed"
                    ),
                    "error": str(exc),
                    "source": src.as_posix(),
                    "destination": dst.as_posix(),
                    "log_path": log_path.as_posix(),
                    "rolled_back": preflight_rollback_error is None,
                    "source_exists": src.exists(),
                    "destination_exists": dst.exists(),
                    **(
                        {"rollback_error": preflight_rollback_error}
                        if preflight_rollback_error
                        else {}
                    ),
                }
            ) from exc
        try:
            append_move_log(
                root,
                MoveLogEntry(
                    ts=_now_iso(), op=op, project=project, status=status,
                    src=src.as_posix(), dst=dst.as_posix(), batch_id=batch_id,
                ),
            )
        except Exception as exc:
            rollback_error: str | None = None
            log_rollback_error: str | None = None
            try:
                if log_existed:
                    with log_path.open("r+b") as fh:
                        fh.truncate(log_size)
                elif log_path.exists():
                    log_path.unlink()
            except Exception as log_exc:
                log_rollback_error = str(log_exc)
            try:
                if dst.exists():
                    if src.exists():
                        raise FileExistsError(
                            t("archive.rollback_destination_exists", path=src)
                        )
                    shutil.move(str(dst), str(src))
                elif not src.exists():
                    raise FileNotFoundError(t("archive.moved_file_lost", path=src))
            except Exception as rollback_exc:
                rollback_error = str(rollback_exc)
            details = {
                "reason": "rollback_failed" if rollback_error or log_rollback_error else "move_log_failed",
                "error": str(exc),
                "source": src.as_posix(),
                "destination": dst.as_posix(),
                "log_path": log_path.as_posix(),
                "rolled_back": rollback_error is None and log_rollback_error is None,
                "source_exists": src.exists(),
                "destination_exists": dst.exists(),
            }
            if rollback_error:
                details["rollback_error"] = rollback_error
            if log_rollback_error:
                details["log_rollback_error"] = log_rollback_error
            raise ArchiveTransactionError(details) from exc
    # provenance 台帳の work_path も移送先へ付け替える（archive 系と mv の両方がここを通る）。
    # 付け替えに失敗しても移送は戻さない（警告を出し、check --fix-work-path で直せる）。
    follow_move_safely(src, dst, project_dir=project_dir)
    return dst
