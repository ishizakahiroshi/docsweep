"""``/api/cards/raw`` は UTF-8 で読めない文書に 500 ではなく 4xx と理由を返す。

編集ペインは生 MD を読めたときだけ編集できる。読めない理由はサーバーが 4xx で返す。
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from docsweep.config import load_config  # noqa: E402
from docsweep.server.app import create_app  # noqa: E402

TOKEN = "test-token-raw-non-utf8"


def test_raw_of_a_non_utf8_doc_is_a_client_error_not_500(tmp_path: Path):
    root = tmp_path / "dev"
    proj = root / "proj"
    proj.mkdir(parents=True)
    (proj / ".docsweep.yaml").write_text("", encoding="utf-8")
    cfg = load_config(explicit_roots=[str(root)], global_path=tmp_path / "no_global.yaml")
    c = TestClient(create_app(cfg, token=TOKEN), raise_server_exceptions=False)
    target = proj / "plan_sjis.md"
    target.write_bytes("# [計画] 合成\n\n本文\n".encode("cp932"))
    r = c.get("/api/cards/raw", params={"token": TOKEN, "path": target.as_posix()})
    assert 400 <= r.status_code < 500, r.status_code
    assert r.json().get("detail")
