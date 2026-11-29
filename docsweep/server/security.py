"""サーバーのセキュリティ制約。

- バインドは 127.0.0.1 固定・トークン必須（呼び出し側で検証）。
- 閲覧/プレビュー/起動できる対象はスキャンルート配下のパスに限定。
  realpath 解決後にルート配下か検証し、外れたら拒否（任意パス起動・`..` 脱出を防ぐ）。
- テキスト（.md）のみ。
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path

from fastapi import HTTPException, Request

from ..i18n import t


TOKEN_COOKIE = "docsweep_token"
TOKEN_HEADER = "x-docsweep-token"

# 状態を変えない要求。これ以外（POST など）は Cookie だけでは認証しない。
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def check_token(
    request: Request,
    token_q: str | None,
    *,
    status_code: int = 401,
    detail: str | None = None,
) -> None:
    """Cookie / header / query のいずれかに正しい token があれば認証する。

    hybrid 移行中は不正な上位候補があっても下位候補を試す。たとえば古い Cookie が
    残っていても、正しい初回 URL token で再認証できる。``detail`` を省くと
    表示言語の「token が必要です」を返す。

    状態を変える要求（GET / HEAD / OPTIONS 以外）では Cookie を候補にしない。同じ
    127.0.0.1 の別ポートのページは same-site なので、SameSite=Strict の Cookie も付いて
    届く。ページの JS が付けるヘッダか、form / query の token が合うときだけ通す。
    """
    expected = request.app.state.docsweep.token
    cookie = (
        request.cookies.get(TOKEN_COOKIE)
        if request.method.upper() in SAFE_METHODS
        else None
    )
    candidates = (
        cookie,
        request.headers.get(TOKEN_HEADER),
        token_q,
    )
    if any(
        candidate is not None and secrets.compare_digest(candidate, expected)
        for candidate in candidates
    ):
        return
    raise HTTPException(status_code=status_code, detail=detail or t("web.token_required"))


def is_cross_origin_write(request: Request) -> bool:
    """状態を変える要求が、別の origin のページから来たと分かるときに True。

    ``Sec-Fetch-Site`` があれば same-origin / none 以外を別の origin とみなす（同じ
    127.0.0.1 の別ポートは same-site で届く）。無ければ ``Origin`` を見て、自分の
    scheme://host と違えば別の origin とする。どちらも無いクライアント（curl など）は
    ここでは止めず、token の確認に任せる。
    """
    if request.method.upper() in SAFE_METHODS:
        return False
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site is not None:
        return fetch_site.strip().lower() not in ("same-origin", "none")
    origin = request.headers.get("origin")
    if origin is None:
        return False
    host = request.headers.get("host")
    if not host:
        return True
    expected = f"{request.url.scheme}://{host}".lower()
    return origin.strip().rstrip("/").lower() != expected


def _is_under(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def resolve_under_roots(raw_path: str, roots: list[Path]) -> Path | None:
    """raw_path を realpath 解決し、いずれかの root 配下なら解決済み Path を返す。

    範囲外・解決不能・.md 以外は None（呼び出し側で 403/400 にする）。
    Windows の大小文字差は os.path.normcase で吸収する。
    """
    if not raw_path:
        return None
    try:
        resolved = Path(os.path.realpath(raw_path))
    except OSError:
        return None
    if resolved.suffix.lower() != ".md":
        return None
    for root in roots:
        root_resolved = Path(os.path.realpath(str(root)))
        # 大小文字非依存の境界判定（Windows 対応）。
        try:
            rc = Path(os.path.normcase(str(resolved)))
            rr = Path(os.path.normcase(str(root_resolved)))
        except ValueError:
            continue
        if _is_under(rc, rr):
            return resolved
    return None
