"""カード書き込み口（ラベル / 期日 / 本文 / archive）。

全エンドポイント共通の不変条件:
- トークン検証 + ``realpath`` 解決 + スコープ境界チェック
- 書き込みは必ず ``docsweep.services.*`` 経由（Web UI に新しい特権を持たせない）
- 物理削除の口は持たない（最悪 archive 止まり・v0.1.0 §C4 不変条件）
- mtime 競合は 409 で返す（Web UI は警告ダイアログを出す）
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from ...atomic import ConflictError
from ...bulk_confirm import BulkConfirmRequired
from ...bulk_confirm import require as bulk_require
from ...i18n import t
from ...queue_trust import declared_linked_queue_doc
from ...scan import detect_project_for_path
from ...services.archive import archive_done, undo_last_batch
from ...services.content import ContentValidationError, update_content
from ...services.due import DueParseError, update_due
from ...services.frontmatter import (
    ALLOWED_FIELDS,
    LIST_FIELDS,
    FrontmatterValidationError,
    current_owner,
    update_frontmatter_field,
)
from ...services.status import StatusValidationError, UpdateStatusResult, update_status
from ...state import set_pinned, set_snooze
from ..security import check_token, resolve_doc_path

router = APIRouter()


def _resolve(request: Request, raw_path: str) -> Path:
    cfg = request.app.state.docsweep.config
    resolved = resolve_doc_path(raw_path, cfg)
    if resolved is None:
        raise HTTPException(status_code=403, detail=t("web.path_outside_roots"))
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail=t("web.not_found"))
    return resolved


def _project_root_for(path: Path, config) -> Path:
    """書き込み対象 path から ``.docsweep/state.json`` を置くプロジェクト境界を辿る。

    scan と同じ判定（``detect_project_for_path``）を先に使う。work_dir を junction /
    symlink で外へ出した queue の文書は、実体のフォルダから上へ辿ると別の場所に着くので、
    宣言元のリポジトリへ引き戻す。看板は scan の ``project_root`` の state.json を読むので、
    ここがずれると先送り回数・snooze・pin が画面に出ない。

    スキャンルートの外にある、信じてよい queue（``trusted_queue_dirs`` の先）の文書は、その
    queue を宣言した project にする。それ以外でスキャンルートの外のときだけ、従来の判定
    （marker を上へ辿り、無ければスキャンルート）に戻る。
    """
    roots = list(config.roots)
    try:
        detected = detect_project_for_path(path, config)
    except (OSError, ValueError):
        detected = None
    if detected is not None:
        return detected
    linked = declared_linked_queue_doc(path, config)
    if linked is not None:
        return linked.project
    cur = path.parent.resolve()
    while True:
        for marker in (".docsweep.yaml", ".git", "pyproject.toml", "package.json"):
            if (cur / marker).exists():
                return cur
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    # フォールバック: パスを含む最初のスキャンルート。
    for root in roots:
        try:
            path.resolve().relative_to(Path(root).resolve())
            return Path(root).resolve()
        except ValueError:
            continue
    return path.parent.resolve()


def _file_type(request: Request, name: str) -> str | None:
    cfg = request.app.state.docsweep.config
    td = cfg.match_type(name)
    return td.name if td else None


def _parse_mtime(value: str | None) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError) as e:
        raise HTTPException(status_code=400, detail=t("web.expected_mtime_float")) from e


@router.post("/api/cards/status")
def post_status(
    request: Request,
    token: str = Form(default=""),
    path: str = Form(...),
    new_state: str = Form(...),
    expected_mtime: str | None = Form(default=None),
):
    """H1 ラベル書き換え。`[完了]` / `[廃止]` 指定時は続けて archive 移送。"""
    check_token(request, token, status_code=403, detail=t("web.invalid_token"))
    resolved = _resolve(request, path)
    cfg = request.app.state.docsweep.config
    project_root = _project_root_for(resolved, cfg)
    expected = _parse_mtime(expected_mtime)
    file_type = _file_type(request, resolved.name)
    try:
        res = update_status(
            resolved,
            new_state,
            project_root=project_root,
            config=cfg,
            file_type=file_type,
            expected_mtime=expected,
        )
    except StatusValidationError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ConflictError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e

    payload = res.to_dict()
    if res.archive_triggered:
        # 不変条件: `[完了]` / `[廃止]` のみ archive 移送。ここで続けて呼ぶことで
        # Web UI は「ラベル変更 → 移送」を 1 操作で済ませられる。
        # ラベルの書き換えも渡し、undo で場所と一緒にラベルも戻せるようにする。
        arc = archive_done(
            config=cfg, paths=[resolved.as_posix()], state_changes={res.path: res}
        )
        payload["archive"] = arc.to_dict()
    return JSONResponse(payload)


@router.post("/api/cards/due")
def post_due(
    request: Request,
    token: str = Form(default=""),
    path: str = Form(...),
    new_due: str = Form(...),
    reason: str | None = Form(default=None),
    expected_mtime: str | None = Form(default=None),
):
    """frontmatter `due:` 書き換え + postpone_count 自動インクリメント。"""
    check_token(request, token, status_code=403, detail=t("web.invalid_token"))
    resolved = _resolve(request, path)
    cfg = request.app.state.docsweep.config
    project_root = _project_root_for(resolved, cfg)
    expected = _parse_mtime(expected_mtime)
    try:
        res = update_due(
            resolved,
            new_due,
            project_root=project_root,
            reason=reason,
            expected_mtime=expected,
            warn_threshold=cfg.due_warn_threshold,
            alert_threshold=cfg.due_alert_threshold,
        )
    except DueParseError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ConflictError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return JSONResponse(res.to_dict())


def _with_document_newlines(path: Path, content: str) -> str:
    """編集欄から届いた本文（改行は LF）を、元の文書の改行にそろえる。

    ブラウザの textarea は CRLF を LF に変えるので、そのまま書くと 1 行直しただけの文書の
    全行が変わる。CR を含む本文は、呼び出し側が決めた改行としてそのまま書く。
    """
    if "\r" in content:
        return content
    data = path.read_bytes()
    crlf = data.count(b"\r\n")
    if crlf * 2 <= data.count(b"\n"):
        return content
    return content.replace("\n", "\r\n")


@router.post("/api/cards/content")
def post_content(
    request: Request,
    token: str = Form(default=""),
    path: str = Form(...),
    content: str = Form(default=""),
    expected_mtime: str | None = Form(default=None),
    allow_sensitive: bool = Form(default=False),
):
    """本文全置換（楽観ロック・mtime 不一致は 409）。"""
    check_token(request, token, status_code=403, detail=t("web.invalid_token"))
    resolved = _resolve(request, path)
    expected = _parse_mtime(expected_mtime)
    try:
        res = update_content(
            resolved,
            _with_document_newlines(resolved, content),
            expected_mtime=expected,
            config=request.app.state.docsweep.config,
            allow_sensitive=allow_sensitive,
        )
    except (ContentValidationError, PermissionError) as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ConflictError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return JSONResponse(res.to_dict())


@router.post("/api/cards/archive")
def post_archive(
    request: Request,
    token: str = Form(default=""),
    path: str = Form(...),
    dry_run: bool = Form(default=False),
):
    """`[完了]` / `[廃止]` 確定済みファイルを archive へ移送する閉じた口。"""
    check_token(request, token, status_code=403, detail=t("web.invalid_token"))
    resolved = _resolve(request, path)
    cfg = request.app.state.docsweep.config
    res = archive_done(config=cfg, paths=[resolved.as_posix()], dry_run=dry_run)
    return JSONResponse(res.to_dict())


# ------------------------------------------------------------------
# bulk endpoints（plan_kanban-bulk-edit で追加）
# - 既存 services を for ループで呼ぶ薄いラッパ
# - 1 件失敗しても他は続行（部分成功）
# - 失敗は failed[] に {path, error, kind} で集約
# - スコープ外パス / mtime conflict / validation エラーは個別に振り分け
# ------------------------------------------------------------------


def _try_resolve(request: Request, raw_path: str) -> tuple[Path | None, dict | None]:
    """スコープ境界チェック。OK で (Path, None)、NG で (None, failed-entry dict)。"""
    cfg = request.app.state.docsweep.config
    resolved = resolve_doc_path(raw_path, cfg)
    if resolved is None or not resolved.is_file():
        return None, {
            "path": raw_path,
            "error": t("web.path_outside_roots_or_not_file"),
            "kind": "path_scope",
        }
    return resolved, None


@router.post("/api/cards/bulk/due")
def post_bulk_due(
    request: Request,
    token: str = Form(default=""),
    paths: list[str] = Form(...),
    new_due: str = Form(...),
    reason: str | None = Form(default=None),
):
    """複数ファイルの frontmatter ``due:`` を一括書き換え。

    ``new_due`` の parse は全件共通なので、ここで失敗したら 400 で即返す。
    各 path の mtime conflict / validation 失敗は個別に ``failed[]`` へ。
    """
    check_token(request, token, status_code=403, detail=t("web.invalid_token"))
    cfg = request.app.state.docsweep.config
    ok: list[dict] = []
    failed: list[dict] = []
    for raw in paths:
        resolved, err = _try_resolve(request, raw)
        if err is not None or resolved is None:
            if err is not None:
                failed.append(err)
            else:
                failed.append({
                    "path": raw,
                    "error": t("web.path_outside_roots_or_not_file"),
                    "kind": "path_scope",
                })
            continue
        project_root = _project_root_for(resolved, cfg)
        try:
            res = update_due(
                resolved, new_due,
                project_root=project_root, reason=reason,
                warn_threshold=cfg.due_warn_threshold,
                alert_threshold=cfg.due_alert_threshold,
            )
            ok.append(res.to_dict())
        except DueParseError as e:
            # new_due 自体が parse 不能なら全件失敗なので 400 で早期 return。
            raise HTTPException(status_code=400, detail=str(e)) from e
        except ConflictError as e:
            failed.append({
                "path": resolved.as_posix(), "error": str(e), "kind": "conflict",
                "expected_mtime": e.expected, "actual_mtime": e.actual,
            })
        except (OSError, ValueError) as e:
            failed.append({"path": resolved.as_posix(), "error": str(e), "kind": "internal"})
    return JSONResponse({"ok": ok, "failed": failed})


@router.post("/api/cards/bulk/status")
def post_bulk_status(
    request: Request,
    token: str = Form(default=""),
    paths: list[str] = Form(...),
    new_state: str = Form(...),
    confirm: str = Form(default=""),
):
    """複数ファイルの H1 ラベルを一括書き換え。``[完了]`` / ``[廃止]`` 指定で archive 移送まで一気通貫。

    各 path のファイル種別×ラベル組み合わせ違反は services 層が validation で弾く
    → 個別に ``failed[]`` へ振り分け（bugfix は [計画] 不可、pending は [様子見]/[実行中] 不可など）。
    """
    check_token(request, token, status_code=403, detail=t("web.invalid_token"))
    cfg = request.app.state.docsweep.config
    try:
        bulk_require("bulk_status", len(paths), cfg.bulk_confirm_threshold, confirm)
    except BulkConfirmRequired as exc:
        return JSONResponse(exc.to_dict(), status_code=409)
    ok: list[dict] = []
    failed: list[dict] = []
    archive_targets: list[str] = []
    state_changes: dict[str, UpdateStatusResult] = {}
    for raw in paths:
        resolved, err = _try_resolve(request, raw)
        if err is not None or resolved is None:
            if err is not None:
                failed.append(err)
            else:
                failed.append({
                    "path": raw,
                    "error": t("web.path_outside_roots_or_not_file"),
                    "kind": "path_scope",
                })
            continue
        project_root = _project_root_for(resolved, cfg)
        file_type = _file_type(request, resolved.name)
        try:
            res = update_status(
                resolved, new_state,
                project_root=project_root, config=cfg,
                file_type=file_type,
            )
            ok.append(res.to_dict())
            if res.archive_triggered:
                archive_targets.append(resolved.as_posix())
                state_changes[res.path] = res
        except StatusValidationError as e:
            failed.append({"path": resolved.as_posix(), "error": str(e), "kind": "validation"})
        except ConflictError as e:
            failed.append({
                "path": resolved.as_posix(), "error": str(e), "kind": "conflict",
                "expected_mtime": e.expected, "actual_mtime": e.actual,
            })
        except (OSError, ValueError) as e:
            failed.append({"path": resolved.as_posix(), "error": str(e), "kind": "internal"})
    archive_result = None
    if archive_targets:
        # archive_triggered のものをまとめて移送（単数 API と同じ閉じた口を通す）
        archive_result = archive_done(
            config=cfg, paths=archive_targets, state_changes=state_changes
        ).to_dict()
    return JSONResponse({"ok": ok, "failed": failed, "archive": archive_result})


@router.post("/api/cards/frontmatter")
def post_frontmatter(
    request: Request,
    token: str = Form(default=""),
    path: str = Form(...),
    field: str = Form(...),
    value: str = Form(default=""),
    expected_mtime: str | None = Form(default=None),
):
    """OKF frontmatter フィールド（tags / owner / related / review_status / last_reviewed）の単体書き換え。

    list 系（tags / related）は ``value`` をカンマ区切りで受ける（空文字 → 空 list）。
    スカラ系は ``value`` をそのまま書き込む（空文字 → 値を空にして行は残す）。
    本文・H1 ラベル・他フィールドは触らない（C4 plan の後方互換 100% を担保）。
    """
    check_token(request, token, status_code=403, detail=t("web.invalid_token"))
    resolved = _resolve(request, path)
    expected = _parse_mtime(expected_mtime)
    if field not in ALLOWED_FIELDS:
        raise HTTPException(status_code=400, detail=t("web.unknown_field", field=field))
    if field in LIST_FIELDS:
        # カンマ区切りで受ける。空白だけの要素は捨てる。
        new_value: list[str] | str = [
            s.strip() for s in (value or "").split(",") if s.strip()
        ]
    else:
        new_value = value
    try:
        res = update_frontmatter_field(
            resolved, field, new_value, expected_mtime=expected,
        )
    except FrontmatterValidationError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ConflictError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return JSONResponse(res.to_dict())


@router.get("/api/user/current")
def get_current_user(request: Request, token: str = Query(default="")):
    """claim/unclaim ボタン用に「現在ユーザー名」を返す。

    解決順は ``services.frontmatter.current_owner`` 参照（git config → OS ログイン）。
    C2 で ``docsweep config user.name`` が来たら本ハンドラもそちらを最優先にする。
    """
    check_token(request, token, status_code=403, detail=t("web.invalid_token"))
    cfg = request.app.state.docsweep.config
    cwd = Path(cfg.roots[0]) if cfg.roots else None
    return JSONResponse({"name": current_owner(cwd=cwd)})


@router.post("/api/cards/claim")
def post_claim(
    request: Request,
    token: str = Form(default=""),
    path: str = Form(...),
    unclaim: bool = Form(default=False),
    expected_mtime: str | None = Form(default=None),
):
    """frontmatter の owner を現在ユーザーで書き換える。``unclaim=true`` で値を空にする。

    C2 の `docsweep claim` と同じファイルを書き換える（Web UI と CLI で動作を揃える）。
    git 未導入環境でも OS ログイン名でフォールバックして動く。
    """
    check_token(request, token, status_code=403, detail=t("web.invalid_token"))
    resolved = _resolve(request, path)
    expected = _parse_mtime(expected_mtime)
    cfg = request.app.state.docsweep.config
    cwd = Path(cfg.roots[0]) if cfg.roots else None
    owner = "" if unclaim else current_owner(cwd=cwd)
    try:
        res = update_frontmatter_field(
            resolved, "owner", owner, expected_mtime=expected,
        )
    except FrontmatterValidationError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ConflictError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    payload = res.to_dict()
    payload["owner"] = owner
    return JSONResponse(payload)


@router.post("/api/cards/undo")
def post_undo(
    request: Request,
    token: str = Form(default=""),
):
    """直近の archive バッチを取り消す（archive 配下から元の場所へ復元）。

    Undo 対象は最新の未復元 batch_id のみ。restore エントリが moves.jsonl に追記され、
    二重 Undo を防ぐ。
    """
    check_token(request, token, status_code=403, detail=t("web.invalid_token"))
    cfg = request.app.state.docsweep.config
    res = undo_last_batch(config=cfg)
    return JSONResponse(res.to_dict())


@router.post("/api/cards/bulk/archive")
def post_bulk_archive(
    request: Request,
    token: str = Form(default=""),
    paths: list[str] = Form(...),
    dry_run: bool = Form(default=False),
    confirm: str = Form(default=""),
):
    """複数ファイルを archive へ一括移送。``[完了]`` / ``[廃止]`` 以外は services 層が拒否。

    スコープ外パスは ``failed_validation[]`` に分けて返す（services の skipped[] とは別枠）。
    件数が ``bulk_confirm_threshold`` 以上のときは ``confirm`` の打ち込みを求める
    （UX W4 / P59）。``dry_run`` は下見なので確認を求めない。
    """
    check_token(request, token, status_code=403, detail=t("web.invalid_token"))
    cfg = request.app.state.docsweep.config
    if not dry_run:
        try:
            bulk_require("bulk_archive", len(paths), cfg.bulk_confirm_threshold, confirm)
        except BulkConfirmRequired as exc:
            return JSONResponse(exc.to_dict(), status_code=409)
    valid: list[str] = []
    failed_validation: list[dict] = []
    for raw in paths:
        resolved, err = _try_resolve(request, raw)
        if err is not None or resolved is None:
            if err is not None:
                failed_validation.append(err)
            else:
                failed_validation.append({
                    "path": raw,
                    "error": t("web.path_outside_roots_or_not_file"),
                    "kind": "path_scope",
                })
            continue
        valid.append(resolved.as_posix())
    res = archive_done(config=cfg, paths=valid, dry_run=dry_run)
    out = res.to_dict()
    out["failed_validation"] = failed_validation
    return JSONResponse(out)


@router.post("/api/cards/snooze")
def post_snooze(
    request: Request,
    token: str = Form(default=""),
    path: str = Form(...),
    until: str = Form(default=""),
):
    """カードを ``until``（ISO 日付）まで board から隠す（UX W4 / P21）。

    ``until`` 省略で「今日いっぱい」。空文字の ``until=`` ではなく ``clear=1`` で解除する。
    MD には一切書かない（score への人間側の拒否権であって文書の状態ではない）。
    """
    check_token(request, token, status_code=403, detail=t("web.invalid_token"))
    resolved, err = _try_resolve(request, path)
    if err is not None or resolved is None:
        return JSONResponse(err or {"error": "unresolved_path"}, status_code=400)
    cfg = request.app.state.docsweep.config
    project_root = _project_root_for(resolved, cfg)
    target = (until or "").strip() or date.today().isoformat()
    try:
        date.fromisoformat(target)
    except ValueError:
        return JSONResponse(
            {"error": "invalid_until", "detail": t("web.invalid_iso_date", value=target)},
            status_code=400,
        )
    fs = set_snooze(project_root, resolved, target)
    return JSONResponse({
        "path": resolved.as_posix(),
        "snoozed_until": fs.snoozed_until,
        "snoozed": fs.is_snoozed(date.today().isoformat()),
    })


@router.post("/api/cards/snooze/clear")
def post_snooze_clear(
    request: Request,
    token: str = Form(default=""),
    path: str = Form(...),
):
    """snooze を解除する（UX W4 / P21）。"""
    check_token(request, token, status_code=403, detail=t("web.invalid_token"))
    resolved, err = _try_resolve(request, path)
    if err is not None or resolved is None:
        return JSONResponse(err or {"error": "unresolved_path"}, status_code=400)
    cfg = request.app.state.docsweep.config
    project_root = _project_root_for(resolved, cfg)
    fs = set_snooze(project_root, resolved, None)
    return JSONResponse({
        "path": resolved.as_posix(),
        "snoozed_until": fs.snoozed_until,
        "snoozed": False,
    })


@router.post("/api/cards/pin")
def post_pin(
    request: Request,
    token: str = Form(default=""),
    path: str = Form(...),
    pinned: bool = Form(default=True),
):
    """カードを列の先頭に固定する / やめる（UX W4 / P21）。"""
    check_token(request, token, status_code=403, detail=t("web.invalid_token"))
    resolved, err = _try_resolve(request, path)
    if err is not None or resolved is None:
        return JSONResponse(err or {"error": "unresolved_path"}, status_code=400)
    cfg = request.app.state.docsweep.config
    project_root = _project_root_for(resolved, cfg)
    fs = set_pinned(project_root, resolved, pinned)
    return JSONResponse({"path": resolved.as_posix(), "pinned": fs.pinned})
