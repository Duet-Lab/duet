"""Help and argument parsing. No profile, project, or server imports here."""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path
from textwrap import fill

from duet.resources import read_guide

GROUPS = {
    "project": "List projects or refresh the registry",
    "ticket": "Inspect and manage tickets",
    "path": "Resolve @addresses",
    "module": "Load skill-modules and run their scripts",
    "agent": "List agents available for a job",
    "instructions": "Deploy project or agent instructions",
    "shell": "Workspace operations for client integrations",
    "shell workspace": "Open a workspace or find its folders",
    "shell path": "Find canonical addresses for the shell",
    "shell project": "Inspect the board or assign a ticket code",
    "shell tab": "Read and arrange local tabs",
    "shell page": "Manage open pages and the last page",
    "shell search": "Replace a search or save its report",
    "shell turn": "Format a plan or report without saving it",
}
TICKET = "{text, is_error, tickets}"
BOARD = "{project, workspace, owner, code, tickets, actions, inherit_from, scan_error}"
# The command map, group help, guide and examples all use this list.
COMMANDS = {
    "orient": (
        "Orient to a ticket, project, or workspace directory",
        "{kind, is_error, reading, modules, errors, text, ...}",
        "'@ART042'",
    ),
    "project list": ("List registered projects without scanning", "{projects}", ""),
    "project scan": ("Rebuild the registry and publish its caches", "{status, errors, ...}", ""),
    "ticket list": ("Browse a project or filter its tickets", TICKET, "--project Studio"),
    "ticket show": ("Inspect one or more tickets by number", TICKET, "ART042"),
    "ticket create": ("Allocate a number. Repeating creates another ticket", TICKET,
                      '"Color study" --project Studio'),
    "ticket edit": ("Change metadata. Renaming moves the folder", TICKET,
                    'ART042 --description "Compare two palettes"'),
    "ticket move": ("Change shelves. May remove local worktrees and branches", TICKET,
                    "ART042 --to work"),
    "ticket prepare": ("Create Notepad.md only if missing", TICKET, "ART042"),
    "ticket add-worktree": ("Create a local branch and worktree for this ticket", TICKET,
                            "ART042 --repo Palette --branch ART042_ColorStudy"),
    "path resolve": ("Resolve @addresses in order, including missing files", "{paths}",
                     "'@ART042/Plan.md' '@Studio'"),
    "module list": ("List installed skill-modules across bundles", "{modules}", ""),
    "module load": (
        "Print a skill-module's file map and runnable scripts",
        "{name, address, folder, entry, references, files, commands}",
        "architect:helpers",
    ),
    "module run": (
        "Run a skill-module script with @address expansion",
        "streams script output directly (no --json)",
        "genesis:instruction-craft make_portrait.py -- in.png out.png",
    ),
    "agent list": ("List agents with visibility and rank", "{agents}", "--project Studio"),
    "instructions deploy": ("Replace installed instructions for a target", "{status, ...}", "'@Studio'"),
    "shell data-path": ("Locate DuetData without the registry", "{path}", ""),
    "shell workspace folders": ("List folders for the file explorer", "{folders, errors}", "ART042"),
    "shell workspace open": ("Open or create a ticket and restore its tab", "{ticket, tab, errors}",
                             '{"existing":"ART042"}'),
    "shell path locate": ("Locate paths and their canonical addresses", "{paths}", "'@ART042/Plan.md'"),
    "shell project board": ("Show open tickets and available actions", BOARD, "Studio"),
    "shell project assign-code": ("Set a missing ticket code and rescan", BOARD,
                                  '{"project":"Studio","own":"ART"}'),
    "shell tab list": ("Read tabs. A broken layout may move to tabs.yaml.bad", "{tabs, errors}", ""),
    "shell tab new": ("Add a new empty tab", "{tab}", ""),
    "shell tab create": ("Link a ticket to a section", "{created, tab}",
                         '{"ticket":"ART042","sectionId":"sec_example"}'),
    "shell tab place": ("Move a tab on the bar or pause it", "{pinned, active}",
                        '{"tab":"ART042","to":"active","before":null}'),
    "shell page open": ("Pin a file, URL or search", "{open}",
                        '{"ticket":"ART042","page":{"file":"@ART042/Plan.md"}}'),
    "shell page close": ("Unpin a page. May delete an unpinned search report", "{open, ...}",
                         '{"ticket":"ART042","page":{"file":"@ART042/Plan.md"}}'),
    "shell page save": ("Save the last page before exiting", "{ok}",
                        '{"ticket":"ART042","page":{"thread":"thr_example"}}'),
    "shell search replace": ("Replace an open search definition, not its report", "{open}",
                             '{"ticket":"ART042","page":{"search":"s_example","in":["@Studio"],"query":"red"}}'),
    "shell search save": ("Save a search report without running the search", "{address}",
                          '{"ticket":"ART042","search":"s_example","text":"---\\nformat: \\"duet-search-results/1\\"\\nsearch: \\"s_example\\"\\n---\\n"}'),
    "shell turn plan": ("Format a plan for one turn", "{text}", '{"items":["Check","Write"],"current":0}'),
    "shell turn report": ("Validate and echo a report", "{text}", '{"report":"### Results"}'),
}
DETAILS = {
    "orient": "Read only. Accepts any mix of workspace directories, @Project, and TICKET or @TICKET "
              "(defaults to the current directory). Walks up from subfolders to the enclosing ticket or "
              "project, or falls back to the meta-enterprise root outside projects.",
    "project list": "Roots follow settings; other projects are alphabetical. Use id and parent_id within this response.",
    "project scan": "Walk all configured roots. An incomplete walk leaves the previous registry intact. "
                    "If sandboxed, request access to all blocked folders together. Check errors even on success.",
    "ticket list": "Use --project, --code or a parent number. Filters combine. A desk can inherit its "
                   "owner's tickets. The overview summarizes the archive; use --shelf archive for the list. "
                   "The listing is in text, not the affected tickets array.",
    "ticket show": "Results follow the input order. A batch succeeds if at least one ticket was found.",
    "ticket create": "Use --project, --code or --parent. They must agree. Only tasks can have a parent. "
                     "A desk is added automatically unless a parent or additional context is supplied. "
                     "If the response is lost, do not retry blindly. Check all three shelves of the actual "
                     "owner, then inspect candidates with duet ticket show NUMBER. Names are not unique.",
    "ticket edit": "Pass at least one change. Omitted fields stay as they are. Do not set and clear the same field.",
    "ticket move": "Read first: duet ticket show ART042. Closing or shelving can remove local worktrees and "
                   "branches. Parking options require --to backlog. If interrupted, check the ticket and Git "
                   "state before retrying.",
    "ticket add-worktree": "Use only at the user's request, one repo at a time. The ticket must be in work. "
                           "Starts from the parked branch or a fresh origin/main. An identical retry reuses the worktree.",
    "path resolve": "Quote each @address. Use @Palette.git for the main clone, @Palette.wt-ART042 for the "
                    "ticket worktree. A ticket number survives renames and moves. Inspect each item for error "
                    "or for path, root, exists, nearest, ticket and optional branch_lines.",
    "module list": "Read only. Lists every installed <bundle>:<module> across active bundles with its source @address.",
    "module load": "Read only. Resolves <bundle>:<module> from installed bundles and prints its entry file, "
                   "references, assets, and runnable commands. Read the entry file whole before acting.",
    "module run": "Resolves <bundle>:<module> from installed bundles, expands @address and --opt=@address "
                  "arguments (use @@ for a literal leading @) to local absolute paths, and runs .py (uv), "
                  ".ts (Deno with first-line permissions), or Godot project folders.",
    "instructions deploy": "Only with permission. Use an agent name, @Studio or a project path such as ./Studio, "
                           "or @Studio/instructions/palette for a bundle. Without --ticket this can update "
                           "multiple environments. Inspect status, warnings and errors; symlinks may be skipped.",
    "shell workspace open": "Send existing, or project with new (a name) or home: true (the project's Curator). "
                            "Optional instead replaces an empty tab. Check ticket.number before errors. "
                            "Repeating new can create a second ticket.",
    "shell project assign-code": "Use project with own (a code) or inherit (the owner's name). Check scan_error.",
    "shell tab create": "Optional instead replaces an empty tab. Repeating returns the existing tab.",
    "shell tab place": "Use active, pinned or basket. Omit before for no preference; null means the end.",
    "shell page open": "Requires a local tab. Use file, url, or a caller-supplied search ID with in and query.",
    "shell page save": "Requires a local tab. Use file, thread, search, or url with optional scroll. Last save wins.",
    "shell search replace": "Requires a local tab. Supply the whole search including in; omitted filters reset. "
                            "Does not reopen a closed search.",
    "shell search save": "Requires an open search. Supply its ID and a UTF-8 report up to 16 MiB, including "
                         "the marker below. Replaces the previous report.",
    "shell turn plan": "Optional current is the zero-based active step (default 0); len(items) marks all done. "
                       "Optional fmt: md (default), html, line or plain.",
    "shell turn report": "The first nonempty line must be a level-3 Markdown heading.",
}
SETUP = {"backend": ("status", "start", "stop", "restart", "deploy"), "host": ("update",), "vsix": ("update",)}
GUIDES = {"projects": ("orient", "project"), "tickets": ("ticket",),
          "paths": ("path",), "agents": ("agent", "instructions")}
PROSE_GUIDES = ("intro", "concepts", "modules")
EXIT = "Exit: 0 success, 1 operation failed, 2 usage error."
_TICKET_HINT_RE = re.compile(r"^[A-Z]{3}(?:\d{3}|[A-Z]\d{2})$", re.IGNORECASE)


class UsageError(ValueError):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError(f"{message}. Nothing changed. See: {self.prog} --help")


def overview(group: str = "") -> str:
    lines = [f"duet {group} — {GROUPS[group]}" if group else
             """Duet — Work with projects, tickets, and agents.

Start with what you have
  New to Duet?       duet guide intro
  Orient to work     duet orient '@ART042'   (or duet orient .)
  A ticket number    duet ticket show ART042
  An @address        duet path resolve '@ART042/Plan.md'
  A skill-module     duet module load architect:helpers""", "", "Commands"]
    for name, (summary, _, _) in COMMANDS.items():
        if name.rpartition(" ")[0] == group:
            if group == "ticket" and name == "ticket create":
                lines.append("\nWrites")
            lines.append(f"  {name.split()[-1]:15}{summary}")
    for name, summary in GROUPS.items():
        if name.rpartition(" ")[0] == group:
            lines.append(f"  {name.split()[-1]:15}{summary}")
    if not group:
        lines.extend(["  guide          Read the Duet introduction and handbook chapters",
                      "", "Setup during migration: backend, host, vsix",
                      "More: duet guide     All commands: duet guide commands"])
    else:
        lines.append(f"\nDetails: duet {group} <command> --help")
    return "\n".join(lines)


INPUT_COMMANDS = {
    "shell project assign-code", "shell workspace open", "shell tab create", "shell tab place",
    "shell page open", "shell page close", "shell page save", "shell search replace", "shell search save",
    "shell turn plan", "shell turn report",
}


def example(name: str) -> str:
    sample = COMMANDS[name][2]
    if name in INPUT_COMMANDS:
        return f"duet {name} --input - --json\n  stdin: {sample}"
    return f"duet {name} {sample}".rstrip()


def guide_chapters_block() -> str:
    return (
        "Chapters (duet guide <chapter>)\n"
        "  intro     Core Duet rules and startup orientation\n"
        "  concepts  Projects, meta-enterprises, tickets, addresses, and modules\n"
        "  projects  Orient a workspace and manage the project registry\n"
        "  tickets   Inspect, create, edit, and move tickets\n"
        "  paths     Resolve @addresses on this machine\n"
        "  modules   Load skill-modules and run module scripts\n"
        "  agents    Discover agents and deploy instructions\n"
        "  json      Use Duet in scripts\n"
        "  commands  List all commands including integrations and setup"
    )


def guide(args: list[str]) -> str:
    if not args or args in (["--help"], ["-h"]):
        return f"{read_guide('intro')}\n\n{guide_chapters_block()}"
    if len(args) == 1 and args[0] in PROSE_GUIDES:
        return read_guide(args[0])
    if args == ["json"]:
        return ("Append --json to a command for one UTF-8 object on stdout. Progress goes to stderr.\n"
                "Example: duet ticket show ART042 --json\n"
                "Read the command's --help for its response shape. Check individual results in a batch.\n"
                "Errors keep their operation's shape or use {error, code}. Setup commands use {error}.\n"
                f"{EXIT} Never infer that it is safe to retry a write from the exit code alone.")
    if args == ["commands"]:
        lines = [f"duet {name:26} {row[0]}" for name, row in COMMANDS.items()]
        lines += ["duet guide [chapter]", "duet help <command>"] + [f"duet {group} {action}"
                     for group, actions in SETUP.items() for action in actions]
        return "\n".join(lines)
    if len(args) != 1 or args[0] not in GUIDES:
        target = args[0] if args else ""
        if target.startswith("@") or target in (".", "..") or "/" in target or "\\" in target or _TICKET_HINT_RE.fullmatch(target):
            raise UsageError(
                f"Unknown guide chapter {target!r}. `duet guide` shows static chapters; "
                f"to orient to a live ticket, project, or folder, run: duet orient '{target}'"
            )
        raise UsageError("Unknown guide chapter. See: duet guide")
    return "\n\n".join(f"{example(name)}\n{fill(DETAILS.get(name, summary), 78)}"
                        for name, (summary, _, _) in COMMANDS.items() if name.split()[0] in GUIDES[args[0]])


def _owner(parser):
    parser.add_argument("--project", help="registered project name")
    parser.add_argument("--code", help="owner's three-letter ticket code")


def _metadata(parser):
    parser.add_argument("--parent", metavar="NUMBER", help="open initiative or routine")
    parser.add_argument("--icon", help="ticket icon")
    parser.add_argument("--description", help="up to seven words; aim for five")
    context = parser.add_mutually_exclusive_group()
    context.add_argument("--additional", metavar="@PROJECT", action="append", dest="additional_projects",
                         help="replace the whole list; repeat for each project")
    context.add_argument("--no-additional", action="store_const", dest="additional_projects", const=[],
                         help="store an empty list to stop inheritance")
    context.add_argument("--omit-additional", action="store_const", dest="additional_projects", const="",
                         help="omit the field or remove it to allow inheritance")


def parser_for(name: str) -> Parser:
    summary, shape, _ = COMMANDS[name]
    notes = [f"Example: {example(name)}"]
    if name == "ticket create":
        notes += [f"  duet ticket list --code ART --shelf {shelf}" for shelf in ("work", "backlog", "archive")]
    notes.append(f"JSON: {shape}. {EXIT}")
    parser = Parser(prog=f"duet {name}", allow_abbrev=False, argument_default=argparse.SUPPRESS,
                    description=summary + ".\n" + fill(DETAILS.get(name, ""), 78),
                    epilog="\n".join(notes), formatter_class=argparse.RawDescriptionHelpFormatter)
    add = parser.add_argument
    if name in INPUT_COMMANDS:
        add("--input", required=True, metavar="FILE|-", help="read one UTF-8 JSON object from FILE or stdin (-)")
    elif name == "orient":
        add("targets", nargs="*", metavar="TARGET",
            help="workspace folders, @Project, or TICKET / @TICKET (default: current directory)")
        add("--folder", dest="additional_folders", metavar="PATH", action="append",
            help="another window folder; repeat in order")
        add("--ticket", metavar="NUMBER", help="explicit ticket number")
    elif name in ("path resolve", "shell path locate"):
        add("addresses", nargs="+", metavar="ADDRESS")
    elif name == "module list":
        add("--bundle", help="filter by installed bundle name")
    elif name == "module load":
        add("module", metavar="BUNDLE:MODULE", help="full module name, e.g. architect:helpers")
    elif name == "module run":
        add("module", metavar="BUNDLE:MODULE", help="full module name, e.g. genesis:instruction-craft")
        add("script", metavar="SCRIPT", help="script file or Godot folder in the module's scripts/ directory")
        add("args", nargs="*", metavar="ARG", help="arguments passed to the script (put -- before script flags)")
        return parser
    elif name == "agent list":
        choice = parser.add_mutually_exclusive_group()
        choice.add_argument("--ticket", metavar="NUMBER", help="agents for this ticket")
        choice.add_argument("--project", help="preview a new ticket without creating one")
    elif name == "instructions deploy":
        add("target", metavar="TARGET")
        add("--ticket", metavar="NUMBER", help="agent only: install into this existing tab")
    elif name == "shell project board":
        add("project", metavar="PROJECT")
    elif name.startswith("ticket ") or name == "shell workspace folders":
        if name in ("ticket list", "ticket show", "ticket create"):
            _owner(parser)
        else:
            add("ticket", metavar="NUMBER")
        if name == "ticket list":
            add("--parent", metavar="NUMBER|unsorted", help="filter by parent or list ungrouped tickets")
            add("--shelf", choices=("work", "backlog", "archive"))
        elif name == "ticket show":
            add("number", metavar="NUMBER", nargs="+")
        elif name == "ticket create":
            add("name", nargs="?", metavar="NAME", help="up to three words")
            add("--unnamed", action="store_true", help="allocate a number without a name")
            add("--type", dest="ticket_type", choices=("task", "initiative", "routine"), help="default: task")
            add("--shelf", choices=("work", "backlog"), help="default: work")
            _metadata(parser)
        elif name == "ticket edit":
            add("--name", help="rename the ticket (up to three words)")
            add("--routine-type", help="lowercase words joined by hyphens; routines only")
            add("--clear", action="append", choices=("parent", "icon", "description", "routine-type"))
            _metadata(parser)
        elif name == "ticket move":
            add("--to", required=True, choices=("work", "backlog", "archive"))
            add("--park", action="append", metavar="REPO=BRANCH", help="record an existing parked branch; repeatable")
            add("--drop-parked", action="append", metavar="REPO", help="forget a parked branch; repeatable")
        elif name == "ticket add-worktree":
            add("--repo", required=True, help="one repository alias")
            add("--branch", required=True, help="NUMBER_Name using English letters and digits")
            add("--ignore-local-commits", action="store_true", help="only with explicit permission to omit local commits")
    add("--json", action="store_true", help="print one JSON object")
    return parser


def show_help(argv: list[str]) -> None:
    """Print help for a group or command without ever executing a command."""
    name = ""
    args = list(argv)
    while not name or name in GROUPS:
        if not args:
            print(overview(name))
            return
        word = args.pop(0)
        candidate = f"{name} {word}".strip()
        if not word or word != word.strip() or " " in word or candidate not in GROUPS and candidate not in COMMANDS:
            choices = [key.split()[-1] for key in (*GROUPS, *COMMANDS) if key.rpartition(" ")[0] == name]
            near = difflib.get_close_matches(word, choices, n=1)
            prefix = f"duet {name}".rstrip()
            hint = f"Did you mean '{prefix} {near[0]}'?" if near else f"See: {prefix} --help"
            raise UsageError(f"Unknown command {word!r}. {hint}")
        name = candidate
    parser_for(name).parse_args(["--help"])


def parse(argv: list[str]) -> tuple[str, dict] | None:
    """Resolve only literal command names. No option or verb abbreviations."""
    name = ""
    args = list(argv)
    while not name or name in GROUPS:
        if not args or args in (["-h"], ["--help"]):
            print(overview(name))
            return None
        word = args.pop(0)
        candidate = f"{name} {word}".strip()
        if not word or word != word.strip() or " " in word or candidate not in GROUPS and candidate not in COMMANDS:
            choices = [key.split()[-1] for key in (*GROUPS, *COMMANDS) if key.rpartition(" ")[0] == name]
            near = difflib.get_close_matches(word, choices, n=1)
            prefix = f"duet {name}".rstrip()
            hint = f"Did you mean '{prefix} {near[0]}'?" if near else f"See: {prefix} --help"
            raise UsageError(f"Unknown command {word!r}. {hint}")
        name = candidate

    parser = parser_for(name)
    if name == "module run":
        if not args or args[0] in ("-h", "--help") or (len(args) == 1 and args[0] != "--" and args[0].startswith("-")):
            parser.parse_args(["--help"])
            return None
        if len(args) >= 2 and args[1] in ("-h", "--help") and not args[0].startswith("-"):
            parser.parse_args(["--help"])
            return None
        if args[0].startswith("-"):
            parser.error(f"unrecognized option {args[0]!r} before MODULE")
        if len(args) < 2 or (args[1].startswith("-") and args[1] != "--"):
            if len(args) < 2:
                parser.error("the following arguments are required: SCRIPT")
            parser.error(f"unrecognized option {args[1]!r} before SCRIPT; put -- after SCRIPT to pass flags to the script")
        if args[1] == "--":
            parser.error("the following arguments are required: SCRIPT")
        module_name, script_name = args[0], args[1]
        rest = args[2:]
        if rest[:1] == ["--"]:
            rest = rest[1:]
        if not _valid_module_token(module_name):
            parser.error("expected a module name <bundle>:<module> (for example genesis:instruction-craft), not a path")
        if not script_name.strip() or "/" in script_name or "\\" in script_name or script_name in (".", ".."):
            parser.error("expected a script file or Godot folder name in scripts/, not a path")
        return name, {"module": module_name, "script": script_name, "args": rest}

    seen = set()
    for arg in args:
        if arg == "--":
            break
        flag = arg.partition("=")[0]
        if flag.startswith("--") and flag not in ("--folder", "--additional", "--clear", "--park", "--drop-parked"):
            if flag in seen:
                parser.error(f"duplicate option {flag}")
            seen.add(flag)
    fields = vars(parser.parse_args(args))
    fields.pop("json", None)
    if "input" in fields:
        path = fields["input"]
        try:
            raw = sys.stdin.buffer.read() if path == "-" else Path(path).read_bytes()
            fields = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError) as error:
            parser.error(f"cannot read --input: {error}")
        if not isinstance(fields, dict):
            parser.error("--input must contain a JSON object")
    else:
        _prepare(parser, name, fields)
    return name, fields


def _valid_module_token(value: str) -> bool:
    """Syntax check for module specifiers (`<bundle>:<module>` or bare `<module>` for a bundle hint)."""
    import unicodedata

    if not value or any(ch.isspace() for ch in value) or "/" in value or "\\" in value:
        return False
    parts = value.split(":")
    if len(parts) not in (1, 2):
        return False
    token_re = re.compile(r"^\w[\w.-]*$", re.UNICODE)
    return all(
        bool(p)
        and p == unicodedata.normalize("NFC", p)
        and p not in (".", "..")
        and bool(token_re.fullmatch(p))
        for p in parts
    )


def _prepare(parser, name, fields):
    for key, value in fields.items():
        if isinstance(value, list) and any(not item.strip() for item in value):
            parser.error(f"empty value for {key.replace('_', '-')}")
        if key != "additional_projects" and isinstance(value, str) and not value.strip():
            parser.error(f"empty {key.replace('_', '-')}")
    if name == "module load" and not _valid_module_token(fields["module"]):
        parser.error("expected a module name <bundle>:<module> (for example genesis:instruction-craft), not a path")
    if name == "instructions deploy":
        target = fields["target"]
        if not target.startswith("@") and (target in (".", "..") or "/" in target or "\\" in target):
            fields["target"] = str(Path(target).absolute())
    if name == "orient":
        resolved_targets = []
        for item in fields.get("targets", []):
            stripped = item.strip()
            if stripped.startswith("@") or _TICKET_HINT_RE.fullmatch(stripped):
                resolved_targets.append(stripped)
            elif stripped in (".", "..") or "/" in stripped or "\\" in stripped or Path(stripped).exists():
                resolved_targets.append(str(Path(stripped).absolute()))
            else:
                resolved_targets.append(stripped)
        fields["targets"] = resolved_targets
        if "additional_folders" in fields:
            for folder in fields["additional_folders"]:
                if folder.startswith("@"):
                    parser.error("expected a folder path after --folder, not an @address; pass @addresses as positional TARGET arguments")
            fields["additional_folders"] = [str(Path(p).absolute()) for p in fields["additional_folders"]]
    if name in ("ticket list", "ticket create") and not (
            fields.get("project") or fields.get("code") or fields.get("parent", "").lower() not in ("", "unsorted")):
        parser.error("specify --project, --code or a parent number")
    if name == "ticket show" and len(fields["number"]) == 1:
        fields["number"] = fields["number"][0]
    if name == "ticket create":
        if fields.pop("unnamed", False) == ("name" in fields):
            parser.error("pass either NAME or --unnamed")
        fields.setdefault("name", "")
    if name == "ticket edit":
        for field in fields.pop("clear", []):
            key = field.replace("-", "_")
            if key in fields:
                parser.error(f"conflicting changes for --{field}")
            fields[key] = ""
        if len(fields) == 1:
            parser.error("specify at least one change")
    if name == "ticket move":
        parked = {}
        for pair in fields.pop("park", []):
            repo, _, branch = pair.partition("=")
            if not repo.strip() or not branch.strip() or repo.strip() in parked:
                parser.error("use --park REPO=BRANCH once per repo")
            parked[repo.strip()] = branch
        for repo in fields.pop("drop_parked", []):
            if not repo.strip() or repo.strip() in parked:
                parser.error("specify each repo only once")
            parked[repo.strip()] = ""
        if parked:
            if fields["to"] != "backlog":
                parser.error("parking options require --to backlog")
            fields["parked"] = parked
