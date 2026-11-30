"""due 付き open カードを .ics に export（UX W4 / P54）。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
from pathlib import Path

from .config import Config
from .engine import scan_records


def _ics_escape(s: str) -> str:
    return (
        s.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def build_ics(config: Config) -> str:
    records = scan_records(config)
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//docsweep//UX//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for r in records:
        if r.state in {"done", "discarded"}:
            continue
        if not r.due:
            continue
        try:
            d = date.fromisoformat(r.due)
        except ValueError:
            continue
        digest = hashlib.sha256(r.path.encode("utf-8")).hexdigest()[:16]
        uid = f"docsweep-{digest}@local"
        display_title = "[sensitive]" if r.sensitive else (r.title or Path(r.path).name)
        summary = _ics_escape(f"{r.state_label or ''} {display_title}".strip())
        desc = _ics_escape(r.path)
        day = d.strftime("%Y%m%d")
        # 終日予定の DTEND は翌日（RFC 5545 3.6.1: DTEND は DTSTART より後で、その日を含まない）。
        next_day = (d + timedelta(days=1)).strftime("%Y%m%d")
        lines.extend([
            "BEGIN:VEVENT",
            f"UID:{uid}",
            f"DTSTAMP:{now}",
            f"DTSTART;VALUE=DATE:{day}",
            f"DTEND;VALUE=DATE:{next_day}",
            f"SUMMARY:{summary}",
            f"DESCRIPTION:{desc}",
            "END:VEVENT",
        ])
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def write_ics(config: Config, out: Path) -> Path:
    out = Path(out)
    out.write_text(build_ics(config), encoding="utf-8", newline="")
    return out
