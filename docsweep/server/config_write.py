"""Web UI からの ``~/.docsweep/config.yaml`` 書き換え（roots のみ・surgical）。

設計の正本: docs/local/plan_web-roots-management.md §C1

不変条件:
- 書き換えるのは ``roots:`` トップレベルキーだけ。他キー・コメント行は一切触らない
  （yaml 全体を dump し直すとユーザーの手書きコメント・ひな型コメントが消えるため、
  テキストレベルで該当ブロックのみ置換する）。
- 置換結果は必ず ``yaml.safe_load`` で検証してから書き込む（壊れた yaml を残さない）。
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from ..atomic import write_atomic
from ..config import GLOBAL_CONFIG_PATH
from ..i18n import t

# トップレベル ``roots:`` キーのブロック。続き行はリスト項目だけでなく、その間に挟まった
# インデント付きコメント行も含める。空行は次キーとの境界として残す。
#
# リスト項目だけを続き行とすると、``roots:`` の途中にコメントが 1 行あるだけでブロックが
# そこで切れ、**その後ろのリスト項目が置換されずに残る**。利用者から見ると Web UI で外した
# はずの root が消えず、しかも yaml としては妥当なので検証も通る（F-05・2026-07-21 監査）。
#
# ``docsweep init`` は ``yaml.safe_dump`` の既定でリスト項目を字下げ無し（列 0 の ``- ``）で
# 書くので、列 0 の ``-`` も続き行に含める。最後の行に改行が無いファイルも末尾まで含める。
# それでも拾い損ねた項目は、書き込む前の検証（roots が渡した一覧と一致するか）で止める。
_ROOTS_BLOCK_RE = re.compile(
    r"^roots:[^\n]*(?:\n|\Z)(?:(?:[ \t]+(?:-|#)|-)[^\n]*(?:\n|\Z))*", re.MULTILINE
)
_ROOTS_COMMENT_RE = re.compile(r"^[ \t]+#[^\n]*$", re.MULTILINE)


def _render_roots_block(roots: list[Path]) -> str:
    lines = ["roots:"]
    for r in roots:
        lines.append(f"  - {r.as_posix()}")
    return "\n".join(lines) + "\n"


def update_global_roots(roots: list[Path], *, config_path: Path | None = None) -> Path:
    """グローバル config の ``roots:`` キーだけを差し替える（他キー・コメント温存）。

    ファイルが無ければ roots だけの新規ファイルを作る。置換後の全文は yaml として
    検証し、パース不能なとき・読み直した ``roots`` が渡した一覧と一致しないときは、
    書き込まず ValueError を投げる（安全側で失敗）。
    """
    path = (config_path or GLOBAL_CONFIG_PATH).expanduser()
    block = _render_roots_block(roots)

    if path.is_file():
        text = path.read_text(encoding="utf-8")
        match = _ROOTS_BLOCK_RE.search(text)
        if match:
            # ブロック内に挟まっていたコメントは失わない。元の位置（項目の間）へは
            # 戻せないので、新しいリストの直後へまとめて置く。
            kept = _ROOTS_COMMENT_RE.findall(match.group(0))
            replacement = block + ("".join(f"{c}\n" for c in kept) if kept else "")
            new_text = text[: match.start()] + replacement + text[match.end() :]
        else:
            sep = "" if (not text or text.endswith("\n")) else "\n"
            new_text = text + sep + block
    else:
        new_text = block

    try:
        parsed = yaml.safe_load(new_text)
    except yaml.YAMLError as e:
        raise ValueError(t("web.config_roots_invalid")) from e
    if not isinstance(parsed, dict) or "roots" not in parsed:
        raise ValueError(t("web.config_roots_invalid"))
    # 置換の漏れ（外したはずの項目が残る・別の値に読まれる）を、書く前に必ず止める。
    written_roots = parsed.get("roots")
    if written_roots is None:
        written_roots = []
    expected = [r.as_posix() for r in roots]
    if not isinstance(written_roots, list) or [
        Path(str(r)).as_posix() if isinstance(r, str) else r for r in written_roots
    ] != expected:
        raise ValueError(t("web.config_roots_invalid"))

    write_atomic(path, new_text, encoding="utf-8")
    return path
