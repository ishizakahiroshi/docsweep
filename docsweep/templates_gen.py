"""`docsweep new <type> <topic>` のテンプレ即生成。

規約（templates/CLAUDE.md）の必須セクション・H1 ラベルに沿った雛形を出す。
配置先は Config.work_dir（既定 docs/local/）で一元解決する。プロジェクトに docs/ が
存在するかどうかで保存先を暗黙に変えない。

新規生成時に frontmatter `due:` を初日から入れる（親 plan kanban-board-write-ops の §C4 §C2）。
オフセット日数は ``Config.due_default_offset_days``（``.docsweep.yaml`` の ``due:`` ブロック）で可変。
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from .config import (
    DEFAULT_TEMPLATE_SECTION_HEADINGS,
    Config,
    TemplateSection,
    resolve_work_dir,
)
from .doc_vocab import column, heading, placeholder
from .i18n import current_lang, t
from .okf import bundled_okf_profile
from .release import validate_release_label
from .states import StateModel
from .work_queue import ensure_write_allowed


def _today() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d")


@dataclass
class NewDoc:
    path: Path
    created: bool
    due: str | None = None
    target_release: str | None = None


def _placement_dir(
    project_dir: Path,
    *,
    config: Config | None = None,
    work_dir: str | None = None,
) -> Path:
    # 直接 API 呼び出し（旧利用者）には従来の docs/ fallback を残す。CLI / MCP は
    # 必ず Config を渡すため、設定済み work_dir では docs/ の有無で保存先を変えない。
    if config is None and work_dir is None:
        local = project_dir / "docs" / "local"
        if local.is_dir():
            return local
        if (project_dir / "docs").is_dir():
            return project_dir / "docs"
    raw = work_dir if work_dir is not None else (config.work_dir if config is not None else None)
    return resolve_work_dir(project_dir, raw)


def _okf_frontmatter(
    *,
    doc_type: str,
    state: str,
    due: str | None,
    today: str | None = None,
    delegation: str | None = None,
    owner: str = "",
    target_release: str | None = None,
) -> str:
    """OKF（plan_okf-adoption_2026-06-29.md）準拠の frontmatter ブロックを返す。

    最低限のフィールド: ``type`` / OKF ``status`` / ``docsweep_state`` / ``tags: []`` / ``owner`` /
    ``review_status: draft`` / ``related: []`` / ``last_reviewed: <today>``。
    ``due:`` は呼び出し側が決める（plan/pending は付与、bugfix は新規時は付けない設計）。

    ``owner`` は生成時に埋める（既定は
    :func:`docsweep.services.frontmatter.default_doc_owner`）。空で出していた頃は、
    値を決めるのが人か AI の判断になり、リポジトリごとに別表記へ分岐していた
    （`ishizakahiroshi` / `ishizaka` / 日本語氏名 / OS ログイン名が同一人物に対して並存）。
    解決できない環境では従来どおり空で出す。

    旧来の "due だけの最小 frontmatter" と異なり常に frontmatter ブロックを出力する。
    既存ファイル（frontmatter 無し）は触らないので後方互換は維持される（parser 側が
    H1 ラベル + ファイル名にフォールバックする）。
    """
    today = today or _today()
    if target_release is not None:
        target_release = validate_release_label(target_release)
    lifecycle_status = bundled_okf_profile().lifecycle_default
    lines = [
        "---",
        f"type: {doc_type}",
        f"status: {lifecycle_status}",
        f"docsweep_state: {state}",
        "tags: []",
        # owner が空なら従来どおり "owner: "（末尾スペース）になる。
        f"owner: {owner}",
        "review_status: draft",
        "related: []",
        f"last_reviewed: {today}",
    ]
    if target_release is not None:
        lines.append(f"target_release: {target_release}")
    if delegation:
        lines.append(f"docsweep_delegation: {delegation}")
    if due:
        lines.append(f"due: {due}")
    lines.append("---")
    lines.append("")
    lines.append("")
    return "\n".join(lines)


_INITIAL_STATE = {"plan": "planned", "bugfix": "in-progress", "pending": "pending"}


def _append_template_sections(
    body: str,
    *,
    doc_type: str,
    template_sections: Mapping[str, tuple[TemplateSection, ...]] | None,
) -> str:
    """設定された追加節を本文末尾へ追加する。未設定なら本文をそのまま返す。"""
    sections = (template_sections or {}).get(doc_type, ())
    if not sections:
        return body

    reserved = DEFAULT_TEMPLATE_SECTION_HEADINGS.get(doc_type, frozenset())
    seen: set[str] = set()
    rendered: list[str] = []
    for section in sections:
        if section.heading in reserved:
            raise ValueError(
                t(
                    "templates_gen.section_heading_reserved",
                    doc_type=doc_type,
                    heading=section.heading,
                )
            )
        if section.heading in seen:
            raise ValueError(
                t(
                    "templates_gen.section_heading_duplicate",
                    doc_type=doc_type,
                    heading=section.heading,
                )
            )
        seen.add(section.heading)
        rendered.append(f"## {section.heading}\n\n{section.body.strip()}")
    return body.rstrip("\n") + "\n\n" + "\n\n".join(rendered) + "\n"


def okf_frontmatter(
    doc_type: str,
    *,
    due: str | None = None,
    offset_days: dict[str, int] | None = None,
    today: date | None = None,
    owner: str | None = None,
    target_release: str | None = None,
) -> str:
    """``docsweep new`` 以外の生成経路（capture 等）へ同じ frontmatter を配る公開口。

    種別ごとの初期 state と due の決め方（plan/pending は offset、bugfix は付けない）を
    1 箇所に閉じ込め、md の生まれ方で OKF 準拠が変わらないようにする。owner も同じ理由で
    ここに寄せる（``owner=None`` で既定解決、``owner=""`` で明示的に空）。
    """
    state = _INITIAL_STATE.get(doc_type)
    if state is None:
        raise ValueError(t("templates_gen.unknown_type", doc_type=doc_type))
    base = today or date.today()
    resolved = _resolve_initial_due(doc_type, due=due, offset_days=offset_days, today=base)
    return _okf_frontmatter(
        doc_type=doc_type,
        state=state,
        due=resolved,
        today=base.isoformat(),
        owner=_resolve_owner(owner),
        target_release=target_release,
    )


def _resolve_owner(owner: str | None, config: Config | None = None) -> str:
    """``None`` は既定解決、明示文字列（``""`` 含む）はそのまま使う。

    ``config`` を渡すとプロジェクトの ``.docsweep.yaml`` の ``user.name`` が効く。
    循環 import を避けるため services 側は遅延 import する。解決に失敗しても生成は
    止めない（空 owner で出す＝従来の挙動）。
    """
    if owner is not None:
        return owner
    try:
        from .services.frontmatter import default_doc_owner

        return default_doc_owner(config=config)
    except Exception:  # noqa: BLE001 - owner が取れないことは生成の失敗理由にしない
        return ""


def _h1(state_key: str, title: str, lang: str) -> str:
    """H1 行。ラベルは状態モデルの辞書から文書の言語で引く（``[計画]`` / ``[Planned]``）。"""
    state = StateModel().by_key(state_key)
    label = state.label(lang) if state else state_key
    return f"# [{label}] {title}\n\n"


def _context_table(lang: str) -> str:
    """``## context配分`` の節（見出しと 1 行目の C1）。"""
    header = " | ".join(
        ["C"] + [column(key, lang) for key in ("status", "description", "notes")]
    )
    return (
        f"## {heading('context', lang)}\n\n"
        f"| {header} |\n|---|---|---|---|\n| C1 | planned | <TODO> | — |\n\n"
    )


def _sections(keys: tuple[str, ...], lang: str, *, level: int = 2, last: str = "<TODO>") -> str:
    """見出しと ``<TODO>`` だけの節を並べる。最後の節の本文は ``last``。"""
    marks = "#" * level
    parts = [f"{marks} {heading(key, lang)}\n\n<TODO>" for key in keys[:-1]]
    parts.append(f"{marks} {heading(keys[-1], lang)}\n\n{last}")
    return "\n\n".join(parts) + "\n"


# 委譲 plan の C ごとの節（配布物の pre-commit hook が 8 見出しを検査する）
_DELEGATE_SECTIONS = (
    "goal", "current_impl", "work", "files_to_change", "keep", "out_of_scope",
    "how_to_verify", "completion",
)


def _plan_body(
    title: str,
    *,
    due: str | None = None,
    delegate: bool = False,
    template_sections: Mapping[str, tuple[TemplateSection, ...]] | None = None,
    owner: str = "",
    target_release: str | None = None,
    lang: str,
) -> str:
    delegation = "external" if delegate else None
    detail = ""
    if delegate:
        detail = (
            f"## {heading('c_details', lang)}\n\n"
            f"### C1 {placeholder('c_goal', lang)}\n\n"
            + _sections(_DELEGATE_SECTIONS, lang, level=4)
        )
    # closeout-check は plan に「完了条件」と「検証」の節を必須にするので、最初から置く
    # （無いと、作った plan が人が書き足すまで closeout-check で止まる）。設定の
    # template_sections に同じ見出しがあれば、そちらを使い二重にしない。
    configured = {section.heading for section in (template_sections or {}).get("plan", ())}
    closing = "".join(
        f"\n## {heading(key, lang)}\n\n{placeholder(f'plan_{key}', lang)}\n"
        for key in ("completion", "verification")
        if heading(key, lang) not in configured
    )
    body = (
        _okf_frontmatter(
            doc_type="plan", state="planned", due=due, delegation=delegation,
            owner=owner, target_release=target_release,
        )
        + _h1("planned", title, lang)
        + _context_table(lang)
        + f"## {heading('summary', lang)}\n\n{placeholder('plan_summary', lang)}\n"
        + closing
        + ("\n" + detail if detail else "")
    )
    return _append_template_sections(
        body, doc_type="plan", template_sections=template_sections
    )


def _bugfix_body(
    title: str,
    *,
    due: str | None = None,
    delegate: bool = False,
    template_sections: Mapping[str, tuple[TemplateSection, ...]] | None = None,
    owner: str = "",
    target_release: str | None = None,
    lang: str,
) -> str:
    # bugfix は新規時に `due:` を入れない（[様子見] へ移した時に services/status.py が付ける）。
    # 引数 due は受け取るが、本ビルダーでは無視する（呼び出し側の一貫性のため）。
    _ = (due, delegate)
    body = (
        _okf_frontmatter(
            doc_type="bugfix", state="in-progress", due=None, owner=owner,
            target_release=target_release,
        )
        # 2026-06-23 改修: [対応中] を [実行中] に統合（active 廃止）。
        + _h1("in-progress", title, lang)
        # 2026-08-27 改修: bugfix にも context配分 表を持たせる（列順は plan と同じ）。
        # 事後記録でも「切り分け → 修正 → 検証」を C で分けたい場面があり、表が無いと
        # provenance の C 単位記録（start --context C1）が使えないため。
        # ただし H1 ラベルは表から自動導出しない（bugfix のラベルは手で付ける）。
        + _context_table(lang)
        + _sections(
            ("symptoms", "root_cause", "fix", "changed_files", "verification", "notes"), lang
        )
    )
    return _append_template_sections(
        body, doc_type="bugfix", template_sections=template_sections
    )


def _pending_body(
    title: str,
    *,
    due: str | None = None,
    delegate: bool = False,
    template_sections: Mapping[str, tuple[TemplateSection, ...]] | None = None,
    owner: str = "",
    target_release: str | None = None,
    lang: str,
) -> str:
    _ = delegate
    body = (
        _okf_frontmatter(
            doc_type="pending", state="pending", due=due, owner=owner,
            target_release=target_release,
        )
        + _h1("pending", title, lang)
        + f"## {heading('summary', lang)}\n\n{placeholder('pending_summary', lang)}\n\n"
        + _sections(("pending_reason", "resume_when"), lang, last="- <TODO>")
    )
    return _append_template_sections(
        body, doc_type="pending", template_sections=template_sections
    )


_BUILDERS = {"plan": _plan_body, "bugfix": _bugfix_body, "pending": _pending_body}


def _filename(doc_type: str, topic: str) -> str:
    topic = topic.strip().lower().replace(" ", "-")
    # パス区切り（/ \）と親参照（..）を除去し、生成先ディレクトリ外への書き込みを防ぐ。
    topic = re.split(r"[\\/]", topic)[-1].strip(". ")
    # ファイル名に使えない文字は全 OS で - にする。Windows の : は失敗にならず、0 バイトの
    # ファイルの隠れた別ストリームへ本文が入る（一覧にも git にも出ない）。
    safe = re.sub(r'[<>:"|?*\x00-\x1f]+-*', "-", topic)
    if safe != topic:
        topic = safe.strip("-. ")
    topic = topic or "untitled"
    if doc_type == "bugfix":
        return f"bugfix_{topic}_{_today()}.md"
    return f"{doc_type}_{topic}.md"


def _resolve_initial_due(
    doc_type: str,
    *,
    due: str | None,
    offset_days: dict[str, int] | None,
    today: date | None = None,
) -> str | None:
    """初期 ``due`` を決める。

    優先順位:
    1. ``due`` が明示指定されていればそれをそのまま使う（"YYYY-MM-DD" 想定・検証は呼び出し側）。
    2. ``offset_days[doc_type]`` が設定されていれば ``today + N`` を返す。
    3. bugfix は新規時 due を付けない（呼び出し側で None 渡し or _bugfix_body 内で無視）。
    """
    if due is not None:
        return due
    if doc_type == "bugfix":
        # 新規 bugfix には初期 due を付けない（[様子見] 遷移時に services/status.py が付ける）。
        return None
    offsets = offset_days or {}
    n = offsets.get(doc_type)
    if n is None:
        return None
    base = today or date.today()
    return (base + timedelta(days=int(n))).isoformat()


def _resolve_target_release(
    target_release: str | None,
    *,
    config: Config | None,
) -> str | None:
    """Resolve an explicit or configured target for newly generated documents.

    An explicit value always wins.  The configured default is intentionally
    effective only while release tracking is enabled; a disabled project must
    not acquire release metadata merely because a stale default remains in a
    merged config object.
    """
    if target_release is not None:
        return validate_release_label(target_release)
    if config is None or config.release_tracking.mode != "enabled":
        return None
    default_target = config.release_tracking.default_target
    if default_target is None:
        return None
    return validate_release_label(default_target, field="default_target")


def new_doc(
    doc_type: str,
    topic: str,
    *,
    project_dir: Path,
    title: str | None = None,
    due: str | None = None,
    offset_days: dict[str, int] | None = None,
    config: Config | None = None,
    work_dir: str | None = None,
    allow_sensitive: bool = False,
    delegate: bool = False,
    owner: str | None = None,
    target_release: str | None = None,
) -> NewDoc:
    """テンプレ MD を新規生成して :class:`NewDoc` を返す。

    Args:
        doc_type: ``plan`` / ``bugfix`` / ``pending``。
        topic: ファイル名の ``<topic>`` 部（ケバブケース推奨）。
        project_dir: 配置先プロジェクトのルート。
        title: H1 タイトル。省略時は ``topic`` を流用。
        due: 初期 due を直接指定（``YYYY-MM-DD``）。明示指定が最優先。
        offset_days: ``Config.due_default_offset_days``。``due`` 未指定時の自動計算に使う。
        target_release: リリース計画時点の安全な任意ラベル。
        owner: frontmatter の owner。``None`` で既定解決（config user.name → git user.name）、
            ``""`` で明示的に空。
    """
    if doc_type not in _BUILDERS:
        raise ValueError(t("templates_gen.unknown_type", doc_type=doc_type))
    out_dir = _placement_dir(project_dir, config=config, work_dir=work_dir)
    resolved_due = _resolve_initial_due(doc_type, due=due, offset_days=offset_days)
    resolved_target = _resolve_target_release(target_release, config=config)
    body = _BUILDERS[doc_type](
        title or topic,
        due=resolved_due,
        delegate=delegate,
        template_sections=config.template_sections if config is not None else None,
        owner=_resolve_owner(owner, config),
        target_release=resolved_target,
        # 文書の言語: 設定の lang（project → global）、無ければ表示言語
        lang=config.document_lang() if config is not None else current_lang(),
    )
    if config is not None:
        ensure_write_allowed(
            config=config,
            project_dir=project_dir,
            target_dir=out_dir,
            content=body,
            allow_sensitive=allow_sensitive,
        )
    out_dir.mkdir(parents=True, exist_ok=True)

    base = _filename(doc_type, topic)
    path = out_dir / base
    # 衝突したら枝番。
    if path.exists():
        stem, suffix = path.stem, path.suffix
        n = 2
        while path.exists():
            path = out_dir / f"{stem}_{n}{suffix}"
            n += 1

    path.write_text(body, encoding="utf-8")
    return NewDoc(
        path=path, created=True, due=resolved_due, target_release=resolved_target
    )


def _patch_related(path: Path, related_names: list[str]) -> None:
    """frontmatter related: を差し替え（親/子スキャフォールド用・最小実装）。"""
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        return
    end = text.find("\n---", 3)
    if end < 0:
        return
    fm = text[4:end]
    body = text[end + 4:]
    lines = fm.splitlines()
    out_lines: list[str] = []
    replaced = False
    items = ", ".join(related_names)
    for line in lines:
        if line.strip().startswith("related:"):
            out_lines.append(f"related: [{items}]")
            replaced = True
        else:
            out_lines.append(line)
    if not replaced:
        out_lines.append(f"related: [{items}]")
    path.write_text("---\n" + "\n".join(out_lines) + "\n---" + body, encoding="utf-8")


def _patch_scalar(path: Path, field: str, value: str) -> None:
    """frontmatter の scalar extension を最小変更で追記する。"""
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        return
    end = text.find("\n---", 3)
    if end < 0:
        return
    fm = text[4:end]
    body = text[end + 4:]
    lines = fm.splitlines()
    prefix = f"{field}:"
    for index, line in enumerate(lines):
        if line.strip().startswith(prefix):
            lines[index] = f"{field}: {value}"
            break
    else:
        lines.append(f"{field}: {value}")
    path.write_text("---\n" + "\n".join(lines) + "\n---" + body, encoding="utf-8")


def _slugify(value: str) -> str:
    """短い担当名をファイル名で使える形へ落とす。空になったら空文字を返す。"""
    text = value.strip().lower().replace(" ", "-")
    text = re.split(r"[\/]", text)[-1]
    text = re.sub(r"[^0-9a-z぀-ヿ一-鿿-]+", "-", text)
    return text.strip("-. ")


def _child_topic(topic: str, index: int, short: str | None) -> str:
    """子 plan の topic を親子命名規約 ``<親topic>_c<N>[_<short>]`` で組む。

    区切りは **アンダースコア**。``closeout.py`` の子判定フォールバックが
    ``^<親stem>_c\\d+(?:_|$)`` を見ており、ハイフンだと生成器の出力が同じ
    リポジトリ内の判定と一致しない（``docsweep_parent`` がある間は表面化しないが、
    明示の親参照を失った md で親子が切れる）。
    """
    base = f"{topic}_c{index}"
    slug = _slugify(short or "")
    return f"{base}_{slug}" if slug else base


def new_split_plans(
    topic: str,
    *,
    n: int,
    project_dir: Path,
    title: str | None = None,
    due: str | None = None,
    offset_days: dict[str, int] | None = None,
    config: Config | None = None,
    work_dir: str | None = None,
    allow_sensitive: bool = False,
    delegate: bool = False,
    child_titles: list[str] | None = None,
    target_release: str | None = None,
) -> list[NewDoc]:
    """親 plan + 子 N 本を生成し related と方向付き親参照を付ける（UX W3 / P26）。

    子のファイル名は ``plan_<親topic>_c<N>.md``。``child_titles`` を渡すと
    ``plan_<親topic>_c<N>_<short>.md`` になり、ファイル名だけでどの子が何を担当するかが読める。
    """
    if n < 1 or n > 20:
        raise ValueError(t("templates_gen.split_out_of_range"))
    titles = list(child_titles or [])
    if titles and len(titles) != n:
        raise ValueError(
            t("templates_gen.titles_count_mismatch", expected=n, actual=len(titles))
        )
    parent_title = title or topic
    created: list[NewDoc] = []
    try:
        parent = new_doc(
            "plan", topic,
            project_dir=project_dir, title=parent_title,
            due=due, offset_days=offset_days,
            config=config, work_dir=work_dir, allow_sensitive=allow_sensitive,
            delegate=delegate, target_release=target_release,
        )
        created.append(parent)
        children: list[NewDoc] = []
        child_names: list[str] = []
        for i in range(1, n + 1):
            short = titles[i - 1] if titles else None
            child_topic = _child_topic(topic, i, short)
            child_title = f"{parent_title} C{i}"
            if short:
                child_title = f"{child_title}: {short}"
            child = new_doc(
                "plan", child_topic,
                project_dir=project_dir,
                title=child_title,
                due=due, offset_days=offset_days,
                config=config, work_dir=work_dir, allow_sensitive=allow_sensitive,
                delegate=delegate, target_release=target_release,
            )
            created.append(child)
            children.append(child)
            child_names.append(child.path.name)
        # parent related → children
        _patch_related(parent.path, child_names)
        # each child related → parent
        # Keep the repo-relative reference lexical.  ``docs/local`` may be a
        # junction whose resolved target is outside the project root; resolving it
        # here would make a valid generated child relation fail at creation time.
        parent_abs = Path(os.path.abspath(os.path.normpath(os.fspath(parent.path))))
        project_abs = Path(os.path.abspath(os.path.normpath(os.fspath(project_dir))))
        parent_ref = parent_abs.relative_to(project_abs).as_posix()
        for ch in children:
            _patch_related(ch.path, [parent.path.name])
            _patch_scalar(ch.path, "docsweep_parent", parent_ref)
        return created
    except Exception:
        # Every path above is freshly allocated by ``new_doc`` (collisions get a
        # suffix), so removing only this call's created files cannot touch user data.
        for doc in reversed(created):
            try:
                if doc.created and doc.path.is_file():
                    doc.path.unlink()
            except OSError:
                # Preserve the original failure; the caller reports the partial
                # cleanup as a follow-up warning when provenance registration fails.
                pass
        raise
