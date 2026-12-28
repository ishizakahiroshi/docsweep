"""``update_frontmatter_field`` — OKF frontmatter フィールドの個別書き換え。

C4 で Web UI からの tags/owner/related/review_status 編集を受けるための薄い service。
本文・H1 ラベル・他フィールドには触らず、指定された 1 フィールドだけを置換または挿入する。

- 行単位の YAML 操作（``atomic.update_line`` 経由・本文を触らない）
- frontmatter が無いファイルは新規に挿入する（``update_due`` の作法を踏襲）
- list 型（``tags`` / ``related``）はフロー記法 ``[a, b]`` でシリアライズする
- ``review_status`` / ``owner`` はスカラ（空文字を渡したら値を空に・行は残す）
- ``docsweep_parent`` / ``docsweep_state`` は docsweep のスカラ拡張（親子関係と作業状態）
- ``current_owner`` で git config / OS ログイン名から既定の owner 名を解決する
  （C2 の ``docsweep config user.name`` が来るまでの暫定動線）
"""

from __future__ import annotations

import getpass
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import yaml

from ..atomic import update_line
from ..i18n import t

# 区切り行の末尾は空白・タブ・CR だけを吸収する。`\s*` にすると閉じ `---` の後ろの
# **空行まで飲み込み**、書き戻すときに落ちる（frontmatter を 1 フィールド直すたびに
# 本文との間の空行が消え、tracked な docs では毎回よけいな差分が出る）。
_FRONTMATTER_RE = re.compile(
    r"^---[ \t]*(?:\r?\n)(.*?)(?:\r?\n)---[ \t]*(?:\r?\n)",
    re.DOTALL,
)

# 単純なスカラ / list / フィールド名のみ。任意キーは受けない（API 側で許可リスト管理）。
ALLOWED_FIELDS: frozenset[str] = frozenset(
    {
        "tags",
        "owner",
        "related",
        "docsweep_parent",
        "review_status",
        "last_reviewed",
        "due",
        "status",
        "docsweep_state",
        "work_id",
        "ai_provenance_version",
        "ai_author_agent",
        "ai_author_runtime",
        "ai_author_provider",
        "ai_author_model_id",
        "ai_author_model_display",
        "ai_author_reasoning",
        "ai_author_model_source",
        "ai_execution_refs",
        "ai_session_logs",
        "target_release",
        "released_in",
    }
)
LIST_FIELDS: frozenset[str] = frozenset(
    {"tags", "related", "ai_execution_refs", "ai_session_logs"}
)

# YAML キー名は単語＋アンダースコアに限定（インジェクション防止）。
_FIELD_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class FrontmatterValidationError(ValueError):
    """field 名や値が許容外のときに発生。"""


class FrontmatterBlockStyleError(ValueError):
    """手書き block-style list（``tags:\\n  - a``）の書き換え要求を拒否したとき発生。

    現在の実装はフロー記法（``tags: [a, b]``）前提で行単位置換するため、block 記法の
    継続行（``  - item``）を残したままキー行だけ書き換えると YAML パースが壊れる。
    そのような入力を受けたら破壊せず ValueError を投げてユーザーに気付かせる。
    """


def _without_bom(text: str) -> tuple[str, str]:
    """Return parser text and the original leading BOM, if any."""
    if text.startswith("\ufeff"):
        return text[1:], "\ufeff"
    return text, ""


def _preferred_newline(text: str) -> str:
    """Choose the first physical line ending, defaulting to LF."""
    pos = text.find("\n")
    if pos > 0 and text[pos - 1] == "\r":
        return "\r\n"
    return "\n"


class _FrontmatterLoader(yaml.SafeLoader):
    """文書だけに適用し、設定などの YAML 読み込みは変えない。"""


def _timestamp_or_text(loader: yaml.SafeLoader, node: yaml.ScalarNode):
    try:
        return loader.construct_yaml_timestamp(node)
    except ValueError:
        # 存在しない日付も引用符付きと同じく文字列で渡し、due の検査に任せる。
        return loader.construct_scalar(node)


_FrontmatterLoader.add_constructor("tag:yaml.org,2002:timestamp", _timestamp_or_text)


def _load_frontmatter_yaml(text: str):
    return yaml.load(text, Loader=_FrontmatterLoader)


def read_frontmatter_text(text: str) -> tuple[dict, str]:
    """テキスト先頭の YAML frontmatter と残りの本文を返す。

    frontmatter が無い場合は ``({}, text)``、YAML が不正または mapping 以外の場合は
    ``({}, body)`` を返す。後者では frontmatter の囲み自体は認識できているため、本文から
    ブロックを分離した状態を維持する。
    """
    parse_text, _bom = _without_bom(text)
    match = _FRONTMATTER_RE.match(parse_text)
    if match is None:
        return {}, text
    body = parse_text[match.end():]
    try:
        data = _load_frontmatter_yaml(match.group(1))
    except yaml.YAMLError:
        return {}, body
    if data is None:
        return {}, body
    if not isinstance(data, dict):
        return {}, body
    return data, body


def read_frontmatter(path: Path) -> dict | None:
    """ファイル先頭の YAML frontmatter を mapping として読む。

    frontmatter が無い、ファイルを読めない、YAML が不正、または YAML のルートが mapping
    でない場合は ``None`` を返す。
    """
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    parse_text, _bom = _without_bom(text)
    match = _FRONTMATTER_RE.match(parse_text)
    if match is None:
        return None
    try:
        data = _load_frontmatter_yaml(match.group(1))
    except yaml.YAMLError:
        return None
    if data is None:
        return {}
    if not isinstance(data, dict):
        return None
    return data


@dataclass
class UpdateFrontmatterResult:
    path: str
    field: str
    old_value: str | list[str] | None
    new_value: str | list[str] | None
    new_mtime: float

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "field": self.field,
            "old_value": self.old_value,
            "new_value": self.new_value,
            "new_mtime": self.new_mtime,
        }


def _validate_scalar(value: str) -> str:
    """改行・YAML 制御文字を含むスカラを拒否する。"""
    if "\n" in value or "\r" in value:
        raise FrontmatterValidationError(t("services_frontmatter.scalar_newline"))
    # `:` や `#` を含む値は引用する判断が必要なので、ここでは簡易対応として弾く。
    # owner 名・YYYY-MM-DD・review_status の値域では `:` / `#` は使わない想定。
    if ":" in value or "#" in value:
        raise FrontmatterValidationError(t("services_frontmatter.scalar_colon_hash"))
    return value.strip()


def _validate_list_item(item: str) -> str:
    item = item.strip()
    if not item:
        raise FrontmatterValidationError(t("services_frontmatter.list_item_empty"))
    if "\n" in item or "\r" in item:
        raise FrontmatterValidationError(t("services_frontmatter.list_item_newline"))
    # フロー記法 ``[a, b]`` で安全に書ける文字に限定する（`,` `[` `]` `"` `'` を含めない）。
    if any(c in item for c in (",", "[", "]", '"', "'", "#")):
        raise FrontmatterValidationError(
            t("services_frontmatter.list_item_invalid_char", item=item)
        )
    return item


def _format_value(field: str, value) -> str:
    """frontmatter に書き込む YAML フラグメントを作る。

    - list フィールドは ``tags: [a, b]`` 形式
    - スカラは ``owner: hiroshi`` 形式（空値は ``owner: `` ＝行を残し値を空に）
    """
    if field in LIST_FIELDS:
        items = [_validate_list_item(str(v)) for v in (value or [])]
        return f"{field}: [{', '.join(items)}]"
    s = "" if value is None else _validate_scalar(str(value))
    if s:
        return f"{field}: {s}"
    return f"{field}: "


# 書き換えるのは字下げ 0 の行（トップレベルのキー）だけ。入れ子の mapping・list の項目・
# ブロック文字列（``notes: |``）の中の同名キーは必ず字下げされるので、ここで外れる。
# 字下げ付きの行に当てると、読み側（safe_load でトップレベルだけを見る）と食い違い、
# 入れ子の値を上書きしたままトップレベルの値は変わらない。
_FIELD_LINE_TEMPLATE = (
    r"^(?P<indent>){name}[ \t]*:[ \t]*"
    r"(?P<value>[^\r\n]*)(?P<eol>\r?\n|$)"
)

# block-style list の継続行検出（``  - item`` / ``  -\n`` / ``  -`` EOF）。
# 行頭スペース/タブ 1 個以上 + ``-`` + (空白 or 行末)。
_BLOCK_LIST_CONTINUATION_RE = re.compile(r"^[ \t]+-(?:[ \t]|$)")
# 書き換えてよい block-style list の 1 項目（``  - value``。入れ子・複数行の値は除く）。
_BLOCK_LIST_ITEM_RE = re.compile(r"^(?P<prefix>[ \t]+-[ \t]+)(?P<item>[^\s#].*?)[ \t]*$")


def _field_line_re(field: str) -> re.Pattern[str]:
    if not _FIELD_NAME_RE.match(field):
        raise FrontmatterValidationError(t("services_frontmatter.invalid_field_name", field=field))
    return re.compile(_FIELD_LINE_TEMPLATE.format(name=re.escape(field)), re.MULTILINE)


def _read_current(text: str, field: str) -> str | None:
    """frontmatter から指定フィールドの「行右辺」を生で返す（無ければ None）。"""
    parse_text, _bom = _without_bom(text)
    m = _FRONTMATTER_RE.match(parse_text)
    if not m:
        return None
    inner = m.group(1)
    line_re = _field_line_re(field)
    lm = line_re.search(inner)
    if not lm:
        return None
    # 空欄も undo で元の空白ごと復元する。行が無かったときだけ None を返す。
    return lm.group("value").strip() or lm.group(0).rstrip("\r\n").partition(":")[2]


def _block_list_end(inner: str, start: int) -> tuple[int, str] | None:
    """``start`` から続く block-style list の終わりの位置と、項目の行頭（``  - `` 等）。

    項目がすべて 1 行の単純な値のときだけ返す。入れ子・複数行の値・コメント付きなど、
    行単位で書き直すと意味が変わりうる形は ``None``（呼び出し側で拒否する）。
    """
    pos = start
    prefix: str | None = None
    while pos < len(inner):
        newline = inner.find("\n", pos)
        end = len(inner) if newline < 0 else newline + 1
        line = inner[pos:end].rstrip("\r\n")
        if not line[:1].isspace():
            break
        match = _BLOCK_LIST_ITEM_RE.match(line)
        if match is None or " #" in match.group("item"):
            return None
        prefix = prefix or match.group("prefix")
        pos = end
    if prefix is None:
        return None
    return pos, prefix


def _block_list_text(field: str, items: list[str], *, indent: str, prefix: str, eol: str) -> str:
    """block-style のまま書いた list（末尾の改行は付けない）。空の list はフロー記法 ``[]``。"""
    if not items:
        return f"{indent}{field}: []"
    lines = [f"{indent}{field}:"] + [f"{prefix}{_validate_list_item(str(item))}" for item in items]
    return eol.join(lines)


def _replace_or_insert(
    text: str, field: str, new_yaml_line: str, *, block_items: list[str] | None = None
) -> str:
    """frontmatter 内の field 行を置換、無ければ frontmatter を新設・追記する。

    ``update_due._replace_or_insert_due`` のロジックをそのまま field 別に汎用化した。
    置き換えるのはトップレベル（字下げ 0）の行だけ。入れ子の同名キーには触らない。
    書き換えた後にトップレベルの値が書いた値にならないときは ``FrontmatterValidationError``。

    ``block_items`` を渡すと、field が block-style list（``field:\\n  - a``）で書かれて
    いた場合に、拒否せず block-style のまま ``block_items`` へ書き直す。
    """
    parse_text, bom = _without_bom(text)
    fm = _FRONTMATTER_RE.match(parse_text)
    line_re = _field_line_re(field)
    if fm:
        inner = fm.group(1)
        new_inner, written = _rewrite_inner(
            inner, field, new_yaml_line, line_re, block_items, _preferred_newline(parse_text)
        )
        _check_top_level_value(inner, new_inner, field, written)
        newline = _preferred_newline(parse_text[: fm.end()])
        return (
            f"{bom}---{newline}{new_inner}{newline}---{newline}"
            f"{parse_text[fm.end():]}"
        )
    newline = _preferred_newline(parse_text)
    return f"{bom}---{newline}{new_yaml_line}{newline}---{newline}{parse_text}"


def _check_top_level_value(inner_before: str, inner_after: str, field: str, written: str) -> None:
    """書き換えた後の frontmatter で、トップレベルの ``field`` が書いた値になっているか確かめる。

    元の frontmatter が YAML の mapping として読めたときだけ確かめる（読めない frontmatter は
    これまでどおり行単位で扱う）。書いた値にならない（YAML が壊れた・別の行が効いている）なら
    書き込まずに止める。
    """
    try:
        before = _load_frontmatter_yaml(inner_before)
    except yaml.YAMLError:
        return
    if before is not None and not isinstance(before, dict):
        return
    try:
        after = _load_frontmatter_yaml(inner_after)
        expected = _load_frontmatter_yaml(written)
    except yaml.YAMLError:
        after = expected = None
    if (
        isinstance(after, dict)
        and isinstance(expected, dict)
        and field in after
        and after[field] == expected.get(field)
    ):
        return
    raise FrontmatterValidationError(
        t("services_frontmatter.top_level_rewrite_failed", field=field)
    )


def _rewrite_inner(
    inner: str,
    field: str,
    new_yaml_line: str,
    line_re: re.Pattern[str],
    block_items: list[str] | None,
    newline: str,
) -> tuple[str, str]:
    """frontmatter の中身を書き換えた結果と、書いた ``field`` の YAML 片を返す。

    ``newline`` は行を追記するときの改行（文書の最初の改行にそろえる）。
    """
    m_line = line_re.search(inner)
    if m_line is None:
        sep = "" if not inner or inner.endswith(("\n", "\r")) else newline
        return f"{inner}{sep}{new_yaml_line}", new_yaml_line
    # 手書き block 記法（``field:\n  - a\n  - b``）検出: フロー記法前提の
    # 行単位置換では継続行が孤立して YAML が壊れるので、書き換えを拒否する。
    after = inner[m_line.end():]
    next_line = after.splitlines()[0] if after else ""
    indent = m_line.group("indent") or ""
    eol = m_line.group("eol") or ""
    if next_line and _BLOCK_LIST_CONTINUATION_RE.match(next_line):
        block = (
            _block_list_end(inner, m_line.end())
            if block_items is not None and not (m_line.group("value") or "").strip()
            else None
        )
        if block is None:
            raise FrontmatterBlockStyleError(
                t("services_frontmatter.block_style_list", field=field, next_line=next_line)
            )
        block_end, prefix = block
        tail = inner[m_line.end():block_end]
        trailing = tail[len(tail.rstrip("\r\n")):]
        written = _block_list_text(
            field, block_items or [], indent=indent, prefix=prefix, eol=eol or "\n"
        )
        return inner[: m_line.start()] + written + trailing + inner[block_end:], written
    replacement = f"{indent}{new_yaml_line}{eol}"
    return inner[: m_line.start()] + replacement + inner[m_line.end():], new_yaml_line


def _remove_field(text: str, field: str) -> str:
    """frontmatter から field の 1 行を消す（無ければそのまま返す）。

    ``_replace_or_insert`` が新設した行を取り消すために使う。block 記法の継続行は扱わない。
    """
    parse_text, bom = _without_bom(text)
    fm = _FRONTMATTER_RE.match(parse_text)
    if not fm:
        return text
    inner = fm.group(1)
    m_line = _field_line_re(field).search(inner)
    if m_line is None:
        return text
    new_inner = (inner[: m_line.start()] + inner[m_line.end():]).rstrip("\r\n")
    newline = _preferred_newline(parse_text[: fm.end()])
    return f"{bom}---{newline}{new_inner}{newline}---{newline}{parse_text[fm.end():]}"


def update_frontmatter_field(
    abs_path: Path,
    field: str,
    new_value,
    *,
    expected_mtime: float | None = None,
    keep_block_style: bool = False,
) -> UpdateFrontmatterResult:
    """frontmatter の 1 フィールドだけを書き換える（本文・H1・他フィールドは温存）。

    Args:
        abs_path: 書き込み対象 MD の絶対パス（呼び出し側でスコープ境界検証済み前提）
        field: ``tags`` / ``owner`` / ``related`` / ``review_status`` / ``last_reviewed``
        new_value: list フィールドは ``list[str]``、スカラは ``str`` または ``None``
        expected_mtime: 楽観ロック用（None で強制上書き）
        keep_block_style: list フィールドが block-style（``field:\\n  - a``）で書かれて
            いたら、拒否せず block-style のまま書き直す（移動に伴う参照の書き換え用）
    """
    if field not in ALLOWED_FIELDS:
        raise FrontmatterValidationError(
            t(
                "services_frontmatter.field_not_allowed",
                field=field,
                allowed=sorted(ALLOWED_FIELDS),
            )
        )
    new_line = _format_value(field, new_value)
    text_before = Path(abs_path).open("r", encoding="utf-8", newline="").read()
    old_raw = (_read_current(text_before, field) or "").strip() or None

    block_items = (
        [str(item) for item in (new_value or [])]
        if keep_block_style and field in LIST_FIELDS
        else None
    )

    def _xform(text: str) -> str:
        return _replace_or_insert(text, field, new_line, block_items=block_items)

    new_mtime = update_line(Path(abs_path), transform=_xform, expected_mtime=expected_mtime)

    # 返却用 old/new の正規化（list/scalar/None）。
    def _normalize(v) -> str | list[str] | None:
        if field in LIST_FIELDS:
            if v is None:
                return []
            if isinstance(v, list):
                return [str(x) for x in v]
            return [v]
        if v is None or v == "":
            return None
        return str(v)

    return UpdateFrontmatterResult(
        path=Path(abs_path).resolve().as_posix(),
        field=field,
        old_value=_normalize(old_raw),
        new_value=_normalize(new_value),
        new_mtime=new_mtime,
    )


# ------------------------------------------------------------------
# 現在ユーザー名の解決（claim/unclaim 用・C2 の `docsweep config user.name` が来るまでの暫定）
# ------------------------------------------------------------------


def _git_user_name(cwd: Path | None = None) -> str | None:
    """`git config user.name` を読む。失敗（git 未導入・未設定）したら None。"""
    try:
        result = subprocess.run(
            ["git", "config", "--get", "user.name"],
            capture_output=True, text=True, timeout=2, check=False,
            cwd=str(cwd) if cwd else None,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    name = (result.stdout or "").strip()
    return name or None


def _os_login() -> str | None:
    try:
        return getpass.getuser() or None
    except Exception:  # noqa: BLE001 - 一部 CI 環境で例外が出る
        try:
            return os.environ.get("USERNAME") or os.environ.get("USER") or None
        except Exception:  # noqa: BLE001
            return None


def current_owner(cwd: Path | None = None) -> str:
    """claim/unclaim で使う「現在ユーザー名」を返す。

    優先順位 (C2 で完成):
    1. ``docsweep config user.name``（``~/.docsweep/config.yaml`` の ``user.name``）
    2. ``git config user.name``
    3. OS ログイン名
    4. ``"unknown"``
    """
    # 1 の解決は config.get_user_setting に集約（循環 import を避けるため遅延 import）。
    return _configured_user_name() or _git_user_name(cwd) or _os_login() or "unknown"


def _configured_user_name() -> str | None:
    """``~/.docsweep/config.yaml`` の ``user.name``。設定ファイル破損時も落とさない。"""
    try:
        from ..config import get_user_setting

        return get_user_setting("user.name")
    except Exception:  # noqa: BLE001 - 設定ファイル破損時も claim/生成を止めない
        return None


def github_login(timeout: float = 5.0) -> str | None:
    """``gh api user --jq .login`` で GitHub アカウント名を取る。取れなければ None。

    **生成のたびには呼ばない。** ``docsweep config user.name --from-github`` の種取り専用で、
    解決した値は ``~/.docsweep/config.yaml`` へ凍結する。md を作るたびに subprocess と
    ネットワークを挟むと、gh 未導入・未ログイン・オフラインの利用者で生成結果が変わる。
    """
    try:
        result = subprocess.run(
            ["gh", "api", "user", "--jq", ".login"],
            capture_output=True, text=True, timeout=timeout, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return (result.stdout or "").strip() or None


def default_doc_owner(cwd: Path | None = None, config: object | None = None) -> str:
    """``docsweep new`` が frontmatter へ書く owner の既定値（解決できなければ空文字）。

    解決順は ``config.user_name``（プロジェクトの ``.docsweep.yaml`` の ``user.name`` が
    グローバルを部分上書きした結果）→ グローバル ``user.name`` → ``git config user.name``。

    :func:`current_owner` との違いは末尾 2 段（OS ログイン名・``"unknown"``）を持たないこと。
    OS ログイン名は「その人の名前」ではなく端末の都合なので、生成時に書き込むと表記ゆれの
    種になる（`ishiz` のような端末アカウント名が owner として残っていた実測がある）。
    解決できないときは空にして、**誰も値を作らない**状態を保つ。

    ``config`` を受けるのは、リポジトリごとに人物の書き方が違う場合があるため。
    複数人の登録簿を持つリポジトリでは owner を各人の安定 key に揃えたいことがあり、
    グローバル 1 個の値を全リポジトリへ押し付けると、そこだけ毎回ずれ続ける。
    """
    project_name = getattr(config, "user_name", None) if config is not None else None
    name = (project_name or _configured_user_name() or _git_user_name(cwd) or "").strip()
    if not name:
        return ""
    try:
        return _validate_scalar(name)
    except FrontmatterValidationError:
        # `:` `#` を含む表示名は引用が要る。owner を壊すより空のままにする。
        return ""
