"""Web UI の状態を変える要求は、Cookie だけでは通さず、別の origin からも通さない。

同じ 127.0.0.1 の別ポートのページは same-site なので、SameSite=Strict の Cookie が付いて届く。
状態を変える要求（POST など）は、ページの JS が付けるヘッダの token（または form の token）が
合うときだけ通し、送り元が別の origin と分かるときは token があっても止める。
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from docsweep.config import load_config  # noqa: E402
from docsweep.server.app import create_app  # noqa: E402

TOKEN = "test-token-csrf"


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    root = tmp_path / "dev"
    proj = root / "proj"
    proj.mkdir(parents=True)
    (proj / ".docsweep.yaml").write_text("", encoding="utf-8")
    (proj / "plan_done.md").write_text("# [完了] x\n\n## 概要\n\na\n", encoding="utf-8")
    cfg = load_config(explicit_roots=[str(root)], global_path=tmp_path / "no_global.yaml")
    return TestClient(create_app(cfg, token=TOKEN))


def test_post_with_only_the_cookie_is_refused(client: TestClient):
    client.cookies.set("docsweep_token", TOKEN)
    r = client.post("/api/sweep", data={"dry_run": "true"})
    assert r.status_code == 403


def test_get_with_only_the_cookie_still_works(client: TestClient):
    client.cookies.set("docsweep_token", TOKEN)
    assert client.get("/api/brief").status_code == 200


def test_post_with_header_token_works(client: TestClient):
    r = client.post(
        "/api/sweep", data={"dry_run": "true"}, headers={"x-docsweep-token": TOKEN}
    )
    assert r.status_code == 200


def test_post_with_form_token_works(client: TestClient):
    r = client.post("/api/sweep", data={"dry_run": "true", "token": TOKEN})
    assert r.status_code == 200


def test_post_from_same_origin_fetch_works(client: TestClient):
    r = client.post(
        "/api/sweep",
        data={"dry_run": "true"},
        headers={
            "x-docsweep-token": TOKEN,
            "sec-fetch-site": "same-origin",
            "origin": "http://testserver",
        },
    )
    assert r.status_code == 200


def test_post_marked_same_site_is_refused_even_with_token(client: TestClient):
    client.cookies.set("docsweep_token", TOKEN)
    r = client.post(
        "/api/sweep",
        data={"dry_run": "true", "token": TOKEN},
        headers={"sec-fetch-site": "same-site"},
    )
    assert r.status_code == 403


def test_post_from_another_port_origin_is_refused_even_with_token(client: TestClient):
    r = client.post(
        "/api/sweep",
        data={"dry_run": "true", "token": TOKEN},
        headers={"origin": "http://testserver:9999"},
    )
    assert r.status_code == 403


def test_post_with_null_origin_is_refused(client: TestClient):
    r = client.post(
        "/api/sweep",
        data={"dry_run": "true", "token": TOKEN},
        headers={"origin": "null"},
    )
    assert r.status_code == 403


def test_new_token_replaces_the_cookie_of_the_previous_run(client: TestClient):
    """token は起動のたびに変わる。前の起動の Cookie が残っていても、新しい初回 URL で入れ直す。"""
    client.cookies.set("docsweep_token", "token-of-the-previous-run")
    r = client.get(f"/?token={TOKEN}", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == "/board"
    assert f"docsweep_token={TOKEN}" in r.headers["set-cookie"]


@pytest.mark.parametrize("wrong", ["wrong", "%E3%81%82"])
def test_wrong_token_is_refused_and_does_not_set_the_cookie(client: TestClient, wrong: str):
    r = client.get(f"/board?token={wrong}", follow_redirects=False)
    assert r.status_code == 403
    assert "docsweep_token" not in r.headers.get("set-cookie", "")
