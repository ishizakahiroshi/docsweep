"""グローバル除外リスト（UX W2 / P39 · plan_per-project-toggle）。

``~/.docsweep/excluded.json`` にプロジェクト root の絶対パス（posix）を持つ。
デフォルトは全 ON。将来 ``.docsweep.yaml`` の ``enabled: false`` は
``is_excluded`` を OR 結合で拡張する。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Iterable

from .i18n import t

EXCLUDED_PATH = Path.home() / ".docsweep" / "excluded.json"


class ExcludedConfigError(RuntimeError):
    """除外設定を安全に解釈できず、表示を続けてはいけない。"""


def _norm(p: str | Path) -> str:
    try:
        return Path(os.path.realpath(str(p))).resolve().as_posix()
    except OSError:
        return Path(str(p)).as_posix().replace("\\", "/")


def excluded_path(override: Path | None = None) -> Path:
    return Path(override) if override is not None else EXCLUDED_PATH


def load_excluded(*, path: Path | None = None) -> set[str]:
    p = excluded_path(path)
    if not p.is_file():
        return set()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ExcludedConfigError(t("excluded.settings_unreadable")) from exc
    if not isinstance(data, dict):
        raise ExcludedConfigError(t("excluded.settings_invalid"))
    raw = data.get("excluded") or []
    if not isinstance(raw, list):
        raise ExcludedConfigError(t("excluded.settings_not_list"))
    return {_norm(x) for x in raw if x}


def save_excluded(excluded: Iterable[str], *, path: Path | None = None) -> Path:
    p = excluded_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "excluded": sorted({_norm(x) for x in excluded if x}),
    }
    p.write_text(
        json.dumps(body, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return p


def is_excluded(project_root: str | Path, *, path: Path | None = None) -> bool:
    return _norm(project_root) in load_excluded(path=path)


def disable_project(project_root: str | Path, *, path: Path | None = None) -> set[str]:
    s = load_excluded(path=path)
    s.add(_norm(project_root))
    save_excluded(s, path=path)
    return s


def enable_project(project_root: str | Path, *, path: Path | None = None) -> set[str]:
    s = load_excluded(path=path)
    s.discard(_norm(project_root))
    save_excluded(s, path=path)
    return s


def filter_docs_by_excluded(docs: list, *, path: Path | None = None) -> list:
    """ScannedDoc リストから除外プロジェクトを落とす。"""
    excl = load_excluded(path=path)
    if not excl:
        return docs
    out = []
    for d in docs:
        root = getattr(getattr(d, "record", None), "project_root", None) or ""
        if _norm(root) in excl:
            continue
        out.append(d)
    return out


def filter_records_by_excluded(records: list, *, path: Path | None = None) -> list:
    excl = load_excluded(path=path)
    if not excl:
        return records
    return [r for r in records if _norm(getattr(r, "project_root", "") or "") not in excl]


def resolve_project_root(value: str, config, *, allow_relative: bool = False) -> str | None:
    """除外の対象に渡された値（絶対パスか、一意なプロジェクト名）を root のパスにする。

    当たらなければ ``None``。名前をそのまま相対パスとして記録すると、実在しない場所が除外に入り、
    本物のプロジェクトは除外されないまま成功に見える。``allow_relative`` は、いまのフォルダからの
    相対パスを受ける CLI 用（実在するフォルダだけ）。
    """
    text = str(value or "").strip()
    if not text:
        return None
    if Path(text).is_absolute():
        return text
    if allow_relative and Path(text).is_dir():
        return os.path.abspath(text)
    roots = [p["root"] for p in list_known_projects(config) if p["name"] == text]
    return roots[0] if len(roots) == 1 else None


def list_known_projects(config) -> list[dict]:
    """スキャンで見えるプロジェクト + 除外状態（生 scan・除外適用前）。"""
    from .scan import scan as raw_scan

    docs = raw_scan(config)
    by_root: dict[str, dict] = {}
    excl = load_excluded()
    for d in docs:
        root = d.record.project_root
        key = _norm(root)
        if key not in by_root:
            by_root[key] = {
                "name": d.record.project,
                "root": key,
                "enabled": key not in excl,
                "open_approx": 0,
            }
        if d.record.state not in {"done", "discarded"}:
            by_root[key]["open_approx"] += 1
    for e in excl:
        if e not in by_root:
            by_root[e] = {
                "name": Path(e).name,
                "root": e,
                "enabled": False,
                "open_approx": 0,
            }
    return sorted(by_root.values(), key=lambda x: x["name"].lower())
