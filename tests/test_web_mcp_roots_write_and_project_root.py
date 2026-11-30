"""Web の Scan roots 書き換えと、Web / MCP の書き込みが使う project 判定の回帰。

- ``docsweep init`` が書く形（列 0 の ``- ``）や末尾に改行の無い ``roots:`` を、
  Web から外す・足すときに 500 にせず、外した root を残さない。
- work_dir を junction / symlink で外へ出した queue の文書への Web / MCP の書き込みは、
  scan と同じ project（宣言元のリポジトリ）の state.json に書く。看板はそこを読む。

パスはすべて合成値。
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

from docsweep.config import load_config
from docsweep.server.config_write import update_global_roots

TOKEN = "test-token-roots"


def _roots_of(path: Path) -> list:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["roots"]


# ---- U4-B3: roots ブロックの書き換え ---------------------------------------


def test_remove_root_from_unindented_list_written_by_init(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        yaml.safe_dump({"roots": ["/srv/alpha", "/srv/beta"], "ignore": ["docs/obsidian"]}),
        encoding="utf-8",
    )
    assert "\n- /srv/alpha\n" in cfg.read_text(encoding="utf-8")  # init と同じ列 0 の形

    update_global_roots([Path("/srv/alpha")], config_path=cfg)

    parsed = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert parsed["roots"] == ["/srv/alpha"]
    assert parsed["ignore"] == ["docs/obsidian"]


def test_add_root_to_unindented_list_written_by_init(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(yaml.safe_dump({"roots": ["/srv/alpha"]}), encoding="utf-8")

    update_global_roots([Path("/srv/alpha"), Path("/srv/gamma")], config_path=cfg)

    assert _roots_of(cfg) == ["/srv/alpha", "/srv/gamma"]


def test_removed_last_item_without_trailing_newline_does_not_survive(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text("ignore:\n  - docs/obsidian\nroots:\n  - /srv/alpha\n  - /srv/beta", encoding="utf-8")

    update_global_roots([Path("/srv/alpha")], config_path=cfg)

    assert _roots_of(cfg) == ["/srv/alpha"]


def test_leftover_item_is_refused_before_writing(tmp_path: Path) -> None:
    """置換で拾えない形でも、外した root を残したまま「保存した」とは言わない。"""
    cfg = tmp_path / "config.yaml"
    original = "roots:\n- /srv/alpha\n# note at column 0\n- /srv/beta\n"
    cfg.write_text(original, encoding="utf-8")

    with pytest.raises(ValueError):
        update_global_roots([Path("/srv/alpha")], config_path=cfg)

    assert cfg.read_text(encoding="utf-8") == original


def test_web_roots_remove_with_init_style_config_is_not_500(tmp_path: Path, monkeypatch) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from docsweep.server import config_write as CW
    from docsweep.server.app import create_app

    root = tmp_path / "dev"
    extra = tmp_path / "extra"
    (root / "proj").mkdir(parents=True)
    extra.mkdir()
    gpath = tmp_path / "docsweep-config.yaml"
    gpath.write_text(
        yaml.safe_dump({"roots": [root.as_posix(), extra.as_posix()]}), encoding="utf-8"
    )
    monkeypatch.setattr(CW, "GLOBAL_CONFIG_PATH", gpath)
    cfg = load_config(explicit_roots=[str(root), str(extra)], global_path=tmp_path / "no.yaml")
    client = TestClient(create_app(cfg, token=TOKEN))

    r = client.post(
        "/api/config/roots", data={"token": TOKEN, "op": "remove", "path": str(extra)}
    )

    assert r.status_code == 200
    body = r.json()
    assert body["persisted"] is True
    assert _roots_of(gpath) == body["roots"]
    assert all(Path(p).name != "extra" for p in _roots_of(gpath))


# ---- U4-B4: link した queue の文書の project 判定 ---------------------------


def _directory_link(link: Path, target: Path, kind: str) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    if kind == "junction":
        if os.name != "nt":
            pytest.skip("junction は Windows だけ")
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True
        )
        if result.returncode != 0:
            pytest.skip("directory junction creation is unavailable")
        return
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symlink creation is unavailable")


def _central_queue(tmp_path: Path, kind: str) -> tuple[Path, Path, Path]:
    """repo の docs/local が、同じスキャンルートの marker の無いフォルダを指す構成。"""
    root = tmp_path / "dev"
    repo = root / "repo"
    (repo / ".git").mkdir(parents=True)
    central = root / "central" / "repo" / "local"
    central.mkdir(parents=True)
    plan = central / "plan_linked.md"
    plan.write_text("# [計画] linked\n\n## 概要\n\n合成の文書。\n", encoding="utf-8")
    _directory_link(repo / "docs" / "local", central, kind)
    return root, repo, plan


@pytest.fixture(autouse=True)
def _fresh_alias_cache():
    from docsweep.scan import clear_work_dir_alias_cache

    clear_work_dir_alias_cache()
    yield
    clear_work_dir_alias_cache()


@pytest.mark.parametrize("kind", ["junction", "symlink"])
def test_web_pin_on_linked_queue_doc_writes_to_declaring_repo(tmp_path: Path, kind: str) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from docsweep.server.app import create_app
    from docsweep.state import get_view_state

    root, repo, plan = _central_queue(tmp_path, kind)
    cfg = load_config(explicit_roots=[str(root)], global_path=tmp_path / "no.yaml")
    client = TestClient(create_app(cfg, token=TOKEN))

    r = client.post(
        "/api/cards/pin",
        data={"token": TOKEN, "path": plan.resolve().as_posix(), "pinned": "true"},
    )

    assert r.status_code == 200, r.text
    assert get_view_state(repo.resolve(), plan.resolve()).pinned is True
    assert not (root / ".docsweep" / "state.json").exists()


@pytest.mark.parametrize("kind", ["junction", "symlink"])
def test_mcp_project_root_for_linked_queue_doc_is_declaring_repo(tmp_path: Path, kind: str) -> None:
    from docsweep.mcp_server import _project_root_for

    root, repo, plan = _central_queue(tmp_path, kind)
    cfg = load_config(explicit_roots=[str(root)], global_path=tmp_path / "no.yaml")

    assert _project_root_for(plan.resolve(), cfg) == repo.resolve()


def test_scan_reports_the_same_project_for_linked_queue_doc(tmp_path: Path) -> None:
    """比べる相手（看板が読む scan の project_root）が宣言元のリポジトリであることの確認。"""
    from docsweep.engine import run_scan

    root, repo, plan = _central_queue(tmp_path, "junction")
    cfg = load_config(explicit_roots=[str(root)], global_path=tmp_path / "no.yaml")

    records = [d.record for d in run_scan(cfg).docs if d.record.path == plan.resolve().as_posix()]

    assert records
    assert all(Path(rec.project_root) == repo.resolve() for rec in records)
