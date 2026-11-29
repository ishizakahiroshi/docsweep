"""CLI handlers for ``docsweep provenance``."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from ...config import Config, load_config
from ...i18n import t
from ...provenance_hint import warn_if_unresolved
from ...provenance import (
    AIMetadata,
    ProvenanceError,
    check_document,
    finish_execution,
    initialize_document,
    start_execution,
)
from ...work_queue import find_project_dir


def _context(args: argparse.Namespace) -> tuple[Path, Config]:
    project_dir = (
        Path(args.project_dir).resolve()
        if getattr(args, "project_dir", None)
        else find_project_dir(cwd=Path.cwd()).resolve()
    )
    cfg = load_config(
        project_dir=project_dir,
        global_path=Path(args.config) if getattr(args, "config", None) else None,
    )
    return project_dir, cfg


def _path(value: str, project_dir: Path) -> Path:
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = project_dir / candidate
    return Path(os.path.abspath(os.path.normpath(os.fspath(candidate))))


def _metadata(args: argparse.Namespace, cfg) -> AIMetadata:
    return AIMetadata.resolve(
        actor_default=cfg.provenance_actor_key,
        agent=getattr(args, "agent", None),
        runtime=getattr(args, "runtime", None),
        provider=getattr(args, "provider", None),
        model_id=getattr(args, "model_id", None),
        model_display=getattr(args, "model_display", None),
        reasoning_profile=getattr(args, "reasoning", None),
        model_source=getattr(args, "model_source", None),
        actor_key=getattr(args, "actor_key", None),
    )


def _emit(result: dict, *, as_json: bool) -> int:
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif result.get("status") == "delegated":
        skill = result.get("delegate_skill") or t("cli_provenance.repo_skill")
        print(t("cli_provenance.delegated", skill=skill))
    elif result.get("status") == "checked":
        label = "OK" if result.get("valid") else "NG"
        print(f"provenance check: {label} ({result.get('path', '')})")
        for item in result.get("work_path_fixed", []):
            print(
                t(
                    "cli_provenance.work_path_fixed",
                    ref=item["execution_id"],
                    before=item["from"],
                    after=item["to"],
                )
            )
        for item in result.get("work_path_skipped", []):
            print(
                t(
                    "cli_provenance.work_path_skipped",
                    ref=item["execution_id"],
                    path=item["work_path"],
                )
            )
        for message in result.get("errors", []):
            print(t("cli_provenance.check_error", message=message))
        for message in result.get("warnings", []):
            print(t("cli_provenance.check_warning", message=message))
    else:
        execution = result.get("execution_id")
        suffix = f" execution={execution}" if execution else ""
        print(f"provenance {result.get('status')}:{suffix}")
        for item in result.get("warnings", []):
            # start の警告は {"code", "message", ...} の辞書。check の警告（文字列）とは別。
            text = item.get("message", "") if isinstance(item, dict) else str(item)
            print(t("cli_provenance.check_warning", message=text), file=sys.stderr)
        if result.get("status") == "started" and execution:
            print(t("cli_provenance.finish_hint", execution=execution))
    return 0 if result.get("valid", True) else 1


def _with_finish_command(result: dict) -> dict:
    """start の結果に、続けて打つ finish の形を足す（finish は --path を受けないため写し間違えやすい）。"""
    execution = result.get("execution_id")
    if result.get("status") != "started" or not execution:
        return result
    return {
        **result,
        "finish_command": (
            f"docsweep provenance finish --execution {execution} "
            "--result <completed|partial|failed|cancelled>"
        ),
    }


def cmd_provenance(args: argparse.Namespace) -> int:
    try:
        project_dir, cfg = _context(args)
        action = args.provenance_action
        if action == "init":
            metadata = _metadata(args, cfg)
            if not getattr(args, "update", False):
                warn_if_unresolved(metadata, config=cfg, command="provenance init")
            result = initialize_document(
                _path(args.path, project_dir),
                project_dir=project_dir,
                config=cfg,
                metadata=metadata,
                update=bool(getattr(args, "update", False)),
            )
        elif action == "start":
            contexts = [part for part in re.split(r"[;,]", args.context) if part.strip()]
            warn_if_unresolved(_metadata(args, cfg), config=cfg, command="provenance start")
            result = start_execution(
                _path(args.path, project_dir),
                project_dir=project_dir,
                config=cfg,
                contexts=contexts,
                role=args.role,
                metadata=_metadata(args, cfg),
                notes=args.notes,
            )
            if isinstance(result, dict):
                result = _with_finish_command(result)
        elif action == "finish":
            evidence_refs = ";".join(
                [value for value in getattr(args, "evidence_ref", []) if value]
            ) or args.evidence_refs
            result = finish_execution(
                args.execution,
                config=cfg,
                result=args.result,
                evidence_refs=evidence_refs,
                notes=args.notes,
            )
        elif action == "check":
            result = check_document(
                _path(args.path, project_dir),
                project_dir=project_dir,
                config=cfg,
                fix_work_path=bool(getattr(args, "fix_work_path", False)),
            )
        else:  # pragma: no cover - argparse requires a known action
            raise ProvenanceError(t("cli_provenance.unknown_action", action=action))
    except (OSError, ProvenanceError, ValueError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(t("cli_provenance.error", error=exc), file=sys.stderr)
        return 2
    return _emit(result, as_json=bool(getattr(args, "json", False)))
