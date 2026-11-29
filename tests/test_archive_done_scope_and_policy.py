"""archive_done（MCP / Web / services）と interactive triage の範囲と保護。

- MCP の archive_done に指定したパスが全部弾かれたとき、``auto=True`` が付いていても
  全プロジェクトの完了分へ広げない（何も移さず errors を返す）。
- ``docsweep_policy: never_archive`` の文書は、archive_done（auto / パス指定）でも
  interactive triage の「完了」「廃止」でも archive へ移さない。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from docsweep.config import Config, load_config
from docsweep.engine import run_scan
from docsweep.i18n import t
from docsweep.interactive import KEY_DISCARD, KEY_DONE, apply_decision
from docsweep.services.archive import archive_done

NEVER = (
    "---\ntype: plan\nstatus: done\ndocsweep_policy: never_archive\n---\n"
    "# [完了] 記録として残す計画\n\n## 概要\n\n合成\n"
)


def _write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _cfg(root: Path):
    return load_config(explicit_roots=[str(root)], global_path=root / "no_global.yaml")


def test_mcp_archive_done_with_only_rejected_paths_and_auto_moves_nothing(tmp_path: Path):
    pytest.importorskip("mcp.server.fastmcp")
    from docsweep.mcp_server import build_server

    root = tmp_path / "dev"
    proj = root / "proj"
    (proj).mkdir(parents=True)
    (proj / ".docsweep.yaml").write_text("", encoding="utf-8")
    done = _write(proj / "docs" / "plan_done.md", "# [完了] x\n\n## 概要\n\na\n")
    outside = _write(tmp_path / "other" / "plan_typo.md", "# [完了] y\n")
    server = build_server(_cfg(root))
    tool = server._tool_manager._tools["archive_done"].fn

    res = tool(paths=[str(outside)], auto=True)

    assert res["moved"] == []
    assert any(e.get("kind") == "path_scope" for e in res["errors"])
    assert done.exists()


def test_archive_done_auto_keeps_never_archive(tmp_path: Path):
    root = tmp_path / "dev"
    keep = _write(root / "proj" / "docs" / "plan_keep.md", NEVER)
    _write(root / "proj" / "docs" / "plan_move.md", "# [完了] 通常\n\n## 概要\n\nb\n")

    res = archive_done(config=_cfg(root), auto=True)

    assert {Path(m.src).name for m in res.moved} == {"plan_move.md"}
    assert keep.exists()
    reason = t("engine.never_archive_policy", path=keep.resolve().as_posix())
    assert any(s.reason == reason for s in res.skipped)


def test_archive_done_explicit_path_keeps_never_archive(tmp_path: Path):
    root = tmp_path / "dev"
    keep = _write(root / "proj" / "docs" / "plan_keep.md", NEVER)

    res = archive_done(config=_cfg(root), paths=[str(keep)])

    assert res.moved == []
    assert keep.exists()
    assert len(res.skipped) == 1


def _interactive_cfg(tmp_path: Path) -> Config:
    cfg = Config()
    cfg.roots = [tmp_path]
    return cfg


@pytest.mark.parametrize("decision", [KEY_DONE, KEY_DISCARD])
def test_interactive_decision_does_not_archive_never_archive(tmp_path: Path, decision: str):
    p = _write(
        tmp_path / "pending_keep.md",
        "---\ntype: pending\nstatus: pending\ndocsweep_policy: never_archive\n---\n"
        "# [保留] 記録\n\n## 概要\n\n合成\n",
    )
    cfg = _interactive_cfg(tmp_path)
    doc = next(d for d in run_scan(cfg).docs if d.record.path == p.resolve().as_posix())

    res = apply_decision(doc, decision, cfg)

    assert res.archived is False
    assert p.exists()
    assert not list((tmp_path).rglob("archive/**/pending_keep.md"))
