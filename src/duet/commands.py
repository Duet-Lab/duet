"""One-shot calls into the same operations that serve Duet clients."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from dataclasses import asdict

from duet import backend, locks
from duet.core import access, config, hints, turns
from duet.core.db import DatabaseManager
from duet.core.services import modules as module_service
from duet.core.services.agent_templates import AgentDeployError
from duet.core.services.entities import EntitiesService
from duet.core.services.modules import ModuleServiceError
from duet.core.services.navigator import UnknownProject
from duet.core.services.orientation import OrientationService
from duet.core.services.resolve_paths import Resolution, render_markdown
from duet.core.services.tabs.service import TabsService
from duet.core.services.tabs.store import TabError
from duet.core.services.tickets.model import TicketError, TicketStorageError, parse_number
from duet.core.shell import Shell, check_fields
from duet.usage import UsageError

TICKETS = {
    "ticket list": "tickets", "ticket show": "tickets", "ticket create": "new_ticket",
    "ticket edit": "edit_ticket", "ticket move": "move_ticket", "ticket prepare": "prepare_ticket",
    "ticket add-worktree": "add_worktree",
}
SHELL = {
    "shell workspace folders": Shell.folders, "shell workspace open": Shell.open_ticket,
    "shell path locate": Shell.resolve, "shell project board": Shell.board,
    "shell project assign-code": Shell.assign_code, "shell tab list": Shell.list_tabs,
    "shell tab new": Shell.new_intent, "shell tab create": Shell.create,
    "shell tab place": Shell.place, "shell page save": Shell.save_page,
    "shell page open": Shell.open_page, "shell page close": Shell.close_page,
    "shell search replace": Shell.update_page, "shell search save": Shell.search_results,
}
# Even listing tabs can move a malformed layout aside.
READ_ONLY = {
    "orient", "project list", "ticket list", "ticket show", "agent list", "path resolve",
    "module list", "module load",
    "shell path locate", "shell project board", "shell workspace folders",
}


def run(name: str, fields: dict, machine: bool) -> tuple[dict, str | None]:
    """Return the original response body and an optional human-readable rendering."""
    token = hints.terminal.set(not machine)
    try:
        return _run(name, fields)
    finally:
        hints.terminal.reset(token)


def run_module_command(fields: dict) -> int:
    """Resolve `<bundle>:<module>` and execute `<script>` directly, streaming its own output."""
    data = config.get_duet_data_path()
    access.require_cli_access(data, "module run")
    locks.configure(data)
    db = DatabaseManager()
    try:
        try:
            db.open_existing()
        except sqlite3.Error as error:
            raise RuntimeError(f"Cannot open the project registry: {error}. Run duet project scan.") from error
        orientation = OrientationService(db)
        with db.snapshot():
            project_folders = orientation._build_workspace_folders()
            repos_path = config.get_repos_path()
            module = module_service.locate_module(fields["module"], project_folders, repos_path)
            expanded_args = module_service.expand_module_arguments(fields["args"], orientation.resolve_paths)
            plan = module_service.plan_module_run(module, fields["script"], expanded_args)
    finally:
        db.close()
    return _execute_module_run(plan)


def _execute_module_run(plan: module_service.RunPlan) -> int:
    env = {**os.environ, **plan.env}
    try:
        completed = subprocess.run([plan.command, *plan.args], env=env)
        return completed.returncode
    except FileNotFoundError:
        hint = module_service.INSTALL_HINTS.get(plan.command, "")
        suffix = f" {hint}" if hint else ""
        print(f"Error: `{plan.command}` is not installed or not on PATH on this machine.{suffix}", file=sys.stderr)
        return 127
    except KeyboardInterrupt:
        return 130


def _run(name: str, fields: dict) -> tuple[dict, str | None]:
    if name.startswith("shell turn "):
        plan = name == "shell turn plan"
        required = "items" if plan else "report"
        allowed = {"items", "current", "fmt"} if plan else {"report"}
        if required not in fields or fields.keys() - allowed:
            raise UsageError(f"Invalid input fields. See: duet {name} --help")
        try:
            text = turns.turn_plan(**fields) if plan else turns.turn_report(**fields)
        except ValueError as error:
            raise UsageError(str(error)) from error
        return {"text": text}, text
    if name in SHELL:
        try:
            check_fields(SHELL[name].__name__, fields)
        except ValueError as error:
            raise UsageError(f"{error}. See: duet {name} --help") from error
    data = config.get_duet_data_path()
    if name == "shell data-path":
        path = str(data.resolve())
        return {"path": path}, path
    access.require_cli_access(data, name)
    locks.configure(data)
    if name not in READ_ONLY:
        backend.check_writer(data)
    db = DatabaseManager()
    try:
        entities = EntitiesService(db, cache_dir=data / "data")
        if name == "project scan":
            result = entities.run_scan()
            return result, _scan_text(result)
        if name == "shell project assign-code":
            # Unlike other requests this operation forces a rescan after the edit.
            if not db.db_path.is_file():
                raise RuntimeError("No project registry. Run duet project scan first.")
            db.init()
        else:
            try:
                db.open_existing()
            except sqlite3.Error as error:
                raise RuntimeError(f"Cannot open the project registry: {error}. Run duet project scan.") from error
        orientation = OrientationService(db)
        if name == "project list":
            rows = entities.get_projects()
            return {"projects": rows}, _project_text(rows)
        if name == "orient":
            return orientation.orient(
                targets=fields.get("targets"),
                ticket=fields.get("ticket"),
                additional_folders=fields.get("additional_folders"),
            )
        if name in TICKETS:
            result = orientation.ticket_action(TICKETS[name], **fields)
            return vars(result), result.text
        if name == "path resolve":
            paths = orientation.resolve_paths(fields["addresses"])
            return {"paths": [_path(item) for item in paths]}, render_markdown(paths)
        if name == "module list":
            with db.snapshot():
                return module_service.list_modules(
                    orientation._build_workspace_folders(),
                    config.get_repos_path(),
                    bundle=fields.get("bundle"),
                )
        if name == "module load":
            with db.snapshot():
                return module_service.load_module(
                    fields["module"],
                    orientation._build_workspace_folders(),
                    config.get_repos_path(),
                )
        if name in ("agent list", "instructions deploy"):
            if "ticket" in fields:
                fields["ticket"] = parse_number(fields["ticket"])
            if name == "agent list":
                agents = orientation.list_agents(**fields)
                return {"agents": agents}, _agent_list_text(agents)
            result = orientation.deploy_instructions(**fields)
            return result, _deploy_text(result)
        shell = Shell(orientation, entities, TabsService(orientation))
        if name == "shell page save":
            fields["wait"] = True
        return SHELL[name](shell, **fields), None
    finally:
        db.close()


def _agent_list_text(agents: list[dict]) -> str:
    if not agents:
        return "No agents found."
    offered = sorted((a for a in agents if a["visible"] and not a["retired"]), key=lambda a: a["rank"])
    specialists = sorted((a for a in agents if not a["visible"] and not a["retired"]), key=lambda a: a["name"].casefold())
    retired = sorted((a for a in agents if a["retired"]), key=lambda a: a["name"].casefold())

    lines: list[str] = []
    for a in offered:
        origin = f" (offered by @{a['offered_by']})" if a.get("offered_by") else ""
        desc = f" — {a['description']}" if a.get("description") else ""
        lines.append(f"{a['name']}  rank {a['rank']}{origin}{desc}")
    for a in specialists:
        desc = f" — {a['description']}" if a.get("description") else ""
        lines.append(f"{a['name']}  hidden (@{a['owner_project']}){desc}")
    for a in retired:
        lines.append(f"{a['name']}  retired (@{a['owner_project']})")
    return "\n".join(lines)


def _deploy_text(result: dict) -> str:
    status = result.get("status", "ok")
    if status == "unknown":
        return f"Unknown deploy target ({result.get('reason', 'unrecognized')})."
    mode = result.get("mode", "deploy")
    deployed = result.get("deployed") or {}
    lines: list[str] = []
    if mode == "bundle":
        bundle = result.get("bundle", "")
        ag = ", ".join(deployed.get("agents_deployed") or ()) or "none"
        pr = ", ".join(deployed.get("projects_deployed") or ()) or "none"
        lines.append(f"Deployed bundle {bundle}: agents [{ag}], project folders [{pr}].")
    else:
        where = result.get("path") or "project folder"
        mods = ", ".join(deployed.get("modules_deployed") or ())
        mod_tail = f" (catalog modules: {mods})" if mods else ""
        lines.append(f"Deployed {mode} instructions to {where}{mod_tail}.")
    for warn in result.get("warnings") or ():
        lines.append(f"Warning: {warn}")
    for err in result.get("errors") or ():
        lines.append(f"Error: {err}")
    return "\n".join(lines)


def _path(item: Resolution) -> dict:
    if item.error:
        return {"address": item.path, "error": {"code": item.error_code, "message": item.error}}
    nearest = None
    if item.nearest:
        nearest = {"address": item.nearest[0], "path": str(item.nearest[1])}
    row = {"address": item.path, "path": str(item.absolute), "root": str(item.base), "exists": item.exists,
           "nearest": nearest, "ticket": asdict(item.ticket) if item.ticket else None}
    if item.branch_lines:
        row["branch_lines"] = item.branch_lines
    return row


def _scan_text(result: dict) -> str:
    lines = [f"Scan {result['status']}: {result.get('reason') or str(result.get('entities_count', 0)) + ' entries'}."]
    lines.extend(json.dumps(error, ensure_ascii=False) for error in result.get("errors", []))
    return "\n".join(lines)


def _project_text(rows: list[dict]) -> str:
    lines = []
    for row in rows:
        code = row.get("ticket_code") or "-"
        path = row.get("absolute_path") or row["path"]
        lines.append(f"@{row['name']}  {code}  {path}")
        if row.get("manifest_error"):
            lines.append(f"  {row['manifest_error']}")
    return "\n".join(lines) or "No projects registered. Check your roots and run duet project scan."


def failure(error: Exception) -> dict:
    if isinstance(error, ModuleServiceError):
        code = "NOT_FOUND" if error.code in ("unknown_module", "unknown_script", "unknown_bundle", "missing") else "REFUSED"
    elif isinstance(error, AgentDeployError):
        code = error.code
    elif isinstance(error, config.ConfigError):
        code = "CONFIG_ERROR"
    elif isinstance(error, UnknownProject):
        code = "NOT_FOUND"
    elif isinstance(error, TicketStorageError):
        code = "UNAVAILABLE"
    elif isinstance(error, (TabError, TicketError)):
        code = "REFUSED"
    elif isinstance(error, (OSError, RuntimeError, backend.BackendError, sqlite3.Error)):
        code = "UNAVAILABLE"
    else:
        return {"error": f"{type(error).__name__}: {error}", "code": "UNAVAILABLE"}
    return {"error": str(error) or type(error).__name__, "code": code}
