"""provenance 台帳の lock は docsweep 専用の名前で作り、docsweep が作ったものだけを消す。

台帳の隣にある利用者の ``*.lock``（パッケージ管理の lockfile など）を、古い lock と取り違えて
消さないこと。値はすべて合成。
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from docsweep.provenance import ProvenanceError, _ledger_lock


def _age(path: Path, seconds: float = 3600) -> None:
    old = time.time() - seconds
    os.utime(path, (old, old))


def test_lock_does_not_touch_a_neighbouring_dot_lock_file(tmp_path: Path) -> None:
    ledger = tmp_path / "ai-executions.csv"
    neighbour = tmp_path / "ai-executions.csv.lock"
    neighbour.write_text("synthetic lockfile body\n", encoding="utf-8")
    _age(neighbour)

    with _ledger_lock(ledger, timeout=0.5):
        pass

    assert neighbour.read_text(encoding="utf-8") == "synthetic lockfile body\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["ai-executions.csv.lock"]


def test_stale_docsweep_lock_is_cleared(tmp_path: Path) -> None:
    ledger = tmp_path / "ai-executions.csv"
    with _ledger_lock(ledger, timeout=0.5):
        locks = [p for p in tmp_path.iterdir()]
        assert len(locks) == 1
        stale = locks[0]
        body = stale.read_text(encoding="ascii")
    assert body.startswith("pid=")
    stale.write_text("pid=1\n", encoding="ascii")
    _age(stale)

    with _ledger_lock(ledger, timeout=0.5):
        pass

    assert not stale.exists()


def test_stale_file_not_written_by_docsweep_is_not_removed(tmp_path: Path) -> None:
    ledger = tmp_path / "ai-executions.csv"
    with _ledger_lock(ledger, timeout=0.5):
        lock_path = next(iter(tmp_path.iterdir()))
    lock_path.write_text("synthetic foreign content\n", encoding="utf-8")
    _age(lock_path)

    with pytest.raises(ProvenanceError):
        with _ledger_lock(ledger, timeout=0.2):
            pass

    assert lock_path.read_text(encoding="utf-8") == "synthetic foreign content\n"
