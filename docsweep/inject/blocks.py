"""docsweep 管理ブロックの検出・整形ユーティリティ。"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any

from ..atomic import write_atomic
from ..i18n import t
from .manifest import MANIFEST_PATH

MARK_START = "<!-- docsweep:managed:start -->"
MARK_END = "<!-- docsweep:managed:end -->"


def _block_hash(inner: str) -> str:
    return hashlib.sha256(inner.strip().encode("utf-8")).hexdigest()[:16]


def _wrap(inner: str) -> str:
    return f"{MARK_START}\n{inner.rstrip()}\n{MARK_END}"


def _find_block(text: str) -> tuple[int, int] | None:
    spans = _find_all_blocks(text)
    return spans[0] if spans else None


# 行全体がマーカーの行だけを数える（行末の空白と CR は許す）。本文やコードスパンの中に
# マーカーの文字列を書いても、ブロックの境界として拾わない。ファイルの先頭の BOM は
# 行の一部とみなさない（BOM 付きで保存し直した 1 行目のマーカーも数える）。境界の位置は
# マーカー自体の位置（group 1）で取る。
_MARKER_LINE_RE = re.compile(
    r"^(?:\A﻿)?(" + re.escape(MARK_START) + r"|" + re.escape(MARK_END) + r")[ \t]*(?=\r?$)",
    re.MULTILINE,
)


def _scan_blocks(text: str) -> list[tuple[int, int]] | None:
    """管理ブロック（START 行..END 行）を全て列挙する。

    開始と終了の行が順に対になっていない（開始が続く・終了が先に来る・閉じていない）ときは
    None を返す。どこまでが管理ブロックか決められないので、呼び出し側は書き換えない。
    """
    spans: list[tuple[int, int]] = []
    open_at: int | None = None
    for match in _MARKER_LINE_RE.finditer(text):
        if match.group(1) == MARK_START:
            if open_at is not None:
                return None
            open_at = match.start(1)
        else:
            if open_at is None:
                return None
            spans.append((open_at, match.start(1) + len(MARK_END)))
            open_at = None
    if open_at is not None:
        return None
    return spans


def _find_all_blocks(text: str) -> list[tuple[int, int]]:
    """管理ブロックを全て列挙する。対が崩れているときは空（書き換える側は ``_scan_blocks``）。"""
    return _scan_blocks(text) or []


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _inner_of(text: str, span: tuple[int, int]) -> str:
    segment = text[span[0]:span[1]]
    return segment[len(MARK_START):-len(MARK_END)].strip()


def _private_backup(path: Path, content: bytes) -> Path:
    """手編集退避を repo 直下ではなく docsweep の private 管理領域へ保存する。"""
    path_key = os.path.normcase(str(path.resolve())).encode("utf-8", errors="replace")
    digest = hashlib.sha256(path_key).hexdigest()[:16]
    backup_dir = MANIFEST_PATH.parent / "inject-backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    candidate = backup_dir / f"{digest}-{path.name}.bak"
    suffix = 2
    while candidate.exists() and candidate.read_bytes() != content:
        candidate = backup_dir / f"{digest}-{path.name}-{suffix}.bak"
        suffix += 1
    if not candidate.exists():
        candidate.write_bytes(content)
    return candidate


def _strip_managed_blocks(
    path: Path,
    prev_hash: str | None,
    result: Any,
    *,
    dry_run: bool,
    decode_failures: list[str] | None = None,
) -> bool:
    """ファイルから全管理ブロックを除去する。手編集は private 領域へ退避する。

    ``decode_failures`` を渡すと、UTF-8 として読めなかったファイル名をそこへ足す
    （呼び出し側が警告の文言＝表示言語に頼らず失敗を判定するため）。
    """
    if not path.is_file():
        return False
    # inject と同じく改行を変換せずに読み、ブロックの外のバイトを変えない。
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            text = handle.read()
    except UnicodeDecodeError as exc:
        result.warnings.append(t("inject.strip_not_utf8", name=path.name, reason=exc.reason))
        if decode_failures is not None:
            decode_failures.append(path.name)
        return False
    spans = _scan_blocks(text)
    if spans is None:
        result.warnings.append(t("inject.markers_unpaired", name=path.name))
        return False
    if not spans:
        return False
    newline = "\r\n" if "\r\n" in text else "\n"
    if prev_hash and _block_hash(_normalize_newlines(_inner_of(text, spans[0]))) != prev_hash:
        result.warnings.append(t("inject.hand_edit_detected", name=path.name))
        if not dry_run:
            _private_backup(path, path.read_bytes())
    # 先頭の BOM はブロックの前の本文とみなさない（BOM の後ろに空行を足さない）。BOM は残す。
    bom = "﻿" if text.startswith("﻿") else ""
    new_text = text[len(bom):]
    for span in reversed(spans):
        start, end = span[0] - len(bom), span[1] - len(bom)
        before = new_text[:start].rstrip("\r\n")
        after = new_text[end:].lstrip("\r\n")
        new_text = before + (newline * 2 if before and after else "") + after
    new_text = new_text.rstrip("\r\n")
    new_text = bom + new_text + newline if new_text else ""
    if not dry_run:
        write_atomic(path, new_text, encoding="utf-8")
    return True
