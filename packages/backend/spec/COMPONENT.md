# Backend

Python HTTP backend serving REST API and MCP endpoint for Duet.

> Domain model (projects, manifests, invariants), pointer file, DuetData/DuetConfig layout, cross-component contracts: see [/spec/PRODUCT.md](/spec/PRODUCT.md). This file documents only what Backend itself owns and exposes.

## Purpose

Backend adapts [Duet operations](../../../spec/PRODUCT.md#command-line) to HTTP and MCP. It owns the server process, transports, request limits, automatic scans, and file watching. The package in `src/duet/core/` owns the project registry and all operations on projects, tickets, instructions, and workspace files. The adapters import it directly. Neither accepts command lines or paths to CLI input files.

The `duet backend` commands own the server lifecycle. A deployment includes a matching copy of the package in `DuetData/backend/duet/`. Running `python server.py` from a checkout uses that checkout's `src/`.

## Architecture

### Module Map

```
server.py (entry point, lifecycle)
    │
    ├── mcp_handler.py       MCP tools, service getters
    ├── watcher.py           declaration watcher (context.json, INDEX.md frontmatter), auto-rescan
    └── duet.core/           src/duet/core in the checkout
        ├── shell.py         local request fields and calls shared with the CLI
        ├── turns.py         plan and report formatting
        ├── services/
        │   ├── orientation.py   OrientationService — live `orient` distiller, legacy MCP `get_orientation`, `# Current Workspace` sections, agent & project deployment
        │   ├── modules.py       `duet module` discovery, file map (`load`), argument `@address` expansion, and `RunPlan` computation (process launch stays in CLI `commands.py`)
        │   ├── entities.py      EntitiesService — /projects (/workspaces), /scan
        │   ├── agent_build.py   bundle & agent discovery (`<Project>/instructions/<bundle>/`), in-place `duet module` catalog generation, standalone `skills` staging
        │   ├── agent_templates.py Mustache static partial graph (`parts/LEVEL-name.md`, `..` normalization, unescaped Markdown rendering)
        │   ├── deploy_instructions.py  deploy `GeneralPurpose` into project folders and the chosen agent into BB environments (replacement or additive `keep_coding_instructions`), standalone `skills` and `mcp_servers`
        │   ├── at_paths.py      alpha-path grammar: form, repo/project heads, containment
        │   ├── resolve_paths.py agent-facing alpha-path resolver (DuetData / UserData / repos / projects / tickets) behind `resolve_paths`
        │   ├── tickets/         ticket operations behind `tickets`, `new_ticket`, `move_ticket`, `edit_ticket`, `add_worktree`;
        │   │                    `branches.py` ticket branches, `branch_info.py` branch fields and answers, `git.py` the only git runner
        │   ├── tabs/            Workspace Tabs of the BB shell (`DuetData/workspaces/bb`): `store.py` files and the bar, `service.py` what a tab shows,
        │   │                    `pages.py` the open pages and the last one, `locks.py` one deploy at a time in one place
        │   ├── navigator.py     the BB shell's navigator: a project's board, assigning a ticket code, opening a ticket
        │   └── manifest.py      strict reader of a project: context.json v4 + INDEX.md frontmatter
        ├── scanner.py           hierarchy scan, strict reader
        ├── description.py       INDEX.md frontmatter, project descriptions, legacy Markdown utility
        ├── db.py                SQLite operations
        ├── config.py            read-only configuration
        ├── pointer.py           pointer file reader
        ├── aliases.py           @alias resolver
        ├── fileio.py            atomic_write(), replace_file(); replace, unlink and rmtree that get past the Windows read-only attribute
        └── normalization.py     NFC paths

mcp_stdio_bridge.py          separate process: stdio ⇄ /mcp for Claude Desktop (stdlib only)
claude_wrapper.py            separate process: in front of every `claude` launch of the Claude Code VS Code extension (stdlib only)
```

### Module Responsibilities

| Module | Does | Does NOT |
|--------|------|----------|
| `server.py` | HTTP routes, lifecycle, DI init, logging setup | Domain logic |
| `mcp_handler.py` | MCP tool registration, service getters | DB access |
| `services/*.py` | Domain logic, atomic file writes | Direct HTTP, MCP |
| `scanner.py` | Hierarchy scan (strict), `git_repos` → N product_repo while Drive project recursion continues; a repo declared by several projects under one name and address is registered once; keeps each registered project's `INDEX.md` frontmatter for the watcher; `find_workspace_folders`, the same walk that refuses to pass over what it can't read | HTTP, config writes, manifest upgrades |
| `services/manifest.py` | Strict parsing of a project's declarations: `context.json` v4 (optional `skills`, `modules` as full alpha paths `@<Project>/instructions/<bundle>/modules/<name>`, `mcp_servers`; rejects retired `agent`, `system_prompt`, `default_agent`, `workspace_type`) and `name`, `icon`, `ticket-code` from the frontmatter of its `INDEX.md`; compose the text of an `INDEX.md` with a `ticket-code` line added | Migrations (Host owns), writing files |
| `services/modules.py` | Locate active `<bundle>:<module>` across installed bundles, build file & runnable-command maps (`load_module`, `list_modules`), expand `@address` arguments, and return `RunPlan` for `.py`, `.ts`, and Godot scripts | Starting processes (`commands.py` runs `RunPlan` in CLI), HTTP, DB |
| `services/agent_build.py` | Discover agents across `<Project>/instructions/<bundle>/agents/<Name>.md`, resolve transitive `modules` + `requires` in place, render `{{{duet.catalog}}}` for `duet module load` / `duet module run`, stage standalone skills | Direct client config writes |
| `services/deploy_instructions.py` | Materialize `skills` (`.claude/skills/<name>/` + `.agents/skills/<name>/`, from `SKILL.md` dirs or bundle `main.md` modules), a compiled agent (`GeneralPurpose` in a project folder with `# Duet Intro` + `# Current Workspace`, or the chosen agent in a BB environment with `# Current Workspace`; withdraws any legacy `.duet/modules/` or `.duet/modules.json`) and `mcp_servers` in a target folder; idempotent | HTTP, @-path resolution policy, DB |
| `services/at_paths.py` | The one grammar of alpha paths, shared by deploy and `resolve_paths`: parse `@<head>/<rest>`, find the repo dir (under `DuetData/repos`) or project (→ its Drive folder) a head stands for, keep the target inside it; refuse `.` / `..` segments | Tickets, file copy, HTTP, DB |
| `services/resolve_paths.py` | Resolve agent alpha paths incl. the data folder (`@DuetData`), the person's home folder (`@UserData`) and tickets (`@DUE009`), explain every failure, render the tool's Markdown | DB (gets projects from `OrientationService`), HTTP, manifest writes |
| `services/tickets/` | List, create, move and edit tickets; own the ticket folder name and the `INDEX.md` frontmatter; atomic writes with rollback; give a ticket its branch and worktrees and remove them when it is closed or shelved; the three rules of tickets project, owner and project of a ticket | DB (gets projects from `OrientationService`), HTTP, manifest writes, anything below the frontmatter |
| `services/tabs/` | Own `DuetData/workspaces/bb`: tab files, the order of the bar, colors, deploy locks; write a tab's open pages and its last page into its ticket's folder | BB sections and threads (the plugin's), HTTP, ticket changes |
| `services/navigator.py` | What the navigator shows and does, as functions without HTTP: the board, `ticket-code` of a project that has none, taking, creating and finding a ticket to open | HTTP, tabs, changing or removing a code |
| `services/tickets/git.py` | The one place the Backend starts a process: git, for ticket branches | Anything but running git and parsing its output |
| `watcher.py` | Watch `context.json` and the frontmatter of the `INDEX.md` beside it, debounce, trigger rescan | DB, HTTP, config |
| `description.py` | Read the frontmatter of an `INDEX.md` and the explicit project description in it; legacy Markdown utility | DB, HTTP |
| `db.py` | SQLite CRUD | Domain rules |
| `pointer.py` | Read pointer file | Write pointer |
| `aliases.py` | Resolve `@alias` → absolute path | Config management |
| `config.py` | Read pointer + settings + machine config, path getters | Write config files |
| `mcp_stdio_bridge.py` | Standalone stdio ⇄ HTTP forwarder to `/mcp`, launched by Claude Desktop | Import any backend module or the MCP SDK |
| `claude_wrapper.py` | Standalone program the Claude Code extension starts in place of `claude`: adds `--agent <name>` to a new chat an agent tile in the Claude card of the extension's chat chooser (`duet.chats.open`) asked for and to a resumed chat, logs every launch of a project window, then becomes `claude` | Import any backend module or a package outside the standard library; write to stdout; fail a launch |

### Boundaries (CRITICAL)

| Rule | Why |
|------|-----|
| `services/` never imports `server.py` | Layer isolation |
| `scanner.py` never imports `mcp_handler` | Domain isolation |
| `config.py` never writes files | Read-only contract |
| `db.py` never validates domain rules | Just CRUD |
| Among the server's modules only `services/tickets/git.py` starts a process (git), by a list of arguments without a shell, with `git -C <folder>`, `GIT_TERMINAL_PROMPT=0`, `LC_ALL=C` and a timeout on every call (minutes for `fetch`, seconds for local commands); `tests/test_branches.py` checks that no other module mentions `subprocess`, except the modules it names as outside the server (`claude_wrapper.py`) | The ticket branch operations made the Backend run a program for the first time; one module keeps the boundary visible: no credential prompt can hang the server, and git's output reaches an agent only in the text of an error |
| `claude_wrapper.py` is not part of the server: it starts `claude` with `os.execvp` (POSIX) or `subprocess.Popen` (Windows), and no server module imports it (`tests/test_claude_wrapper.py` checks that) | It is the program in front of `claude`, so starting `claude` is its job; `tests/test_branches.py` exempts it by name from the one-process-runner check, with the reason in a comment |

### Key Decisions

| Decision | Rationale |
|----------|-----------|
| Python (not TS) | Native sqlite3, DuckDB, LanceDB support |
| HTTP (not stdio) | One process owns DB, no race conditions |
| Services layer with DI | Testability, separation of concerns |
| Pointer-based config | Reads pointer → settings.json + {machine}.json |
| Strict reader | Backend never silently coerces malformed declarations — Host owns migrations, `INDEX.md` without `name` is a scan error, not a folder-name fallback |

## Surface

### REST Endpoints

| Method | Path | Contract |
|--------|------|----------|
| GET | `/health` | `{ status, version, uptime_seconds, pid }` — `version` is the snapshot taken when the app was created (`config.running_version`), not VERSION as it is now; MCP `health` reports the same |
| POST | `/stop` | `{ status: "stopping" }`, triggers shutdown |
| GET | `/duet-data-path` | `{ path: "/absolute/path" }` |
| GET | `/projects` (alias `/workspaces`) | `{ projects: [WorkspaceEntity], workspaces: [WorkspaceEntity] }` — every registered project. `WorkspaceEntity` is `{ id, type: "workspace", name, icon, path, absolute_path, parent_id, meta, description, git_repos, reference_repos, ticket_code, manifest_error }`: `git_repos` / `reference_repos` are maps or `null`, `manifest_error` says why when declarations on disk can't be read (`null` otherwise), `description` comes live from the `INDEX.md` frontmatter, `ticket_code` is `ticket-code` as the last scan read it — a code (`"DUE"`), `"inherit"`, or `null` — so a client computes a tickets project from `ticket_code` and `parent_id` without reading files. Also written to `DuetData/data/workspaces.json`. **Order: roots in `root_workspace_folders` config order; non-root siblings alphabetical by `name`** — see /spec/PRODUCT.md → Invariants |
| GET | `/agents` | `{ agents: [{ name, icon, description, owner_project, bundle, path, source, keep_coding_instructions, visible, rank, offered_by, retired }] }`, sorted by name. Discovers all bundle agents across registered projects (`path` = `DuetData/agents/<Name>`). `visible` says whether the new-thread form offers the agent, `rank` orders the offered ones (ascending) and `offered_by` names the project whose `agents` offers each — the nearest one that declares it (both `null` when not visible). With `?ticket=<TICKET>`, the offered agents are those the manifests in `ContextTree(<TICKET>)` declare in `agents`: the ticket's own projects first, then their parents, grandparents and so on, a `meta: true` project last; at equal distance the more deeply nested project first; `project` entries count only in the owner and additional projects (`services/focus.py:context_agents`). With `?project=<NAME>`, they are those of a ticket created from that project now (`services/navigator.py:planned_ticket`): the same rows as `?ticket=` gives for the ticket `POST /navigator/open` makes there. 404 for an unknown project, 409 when no ticket can be created from it, 400 with both. Without either, every declared agent is offered. `retired` or `visible: false` in frontmatter always hides |
| POST | `/scan` | `{ status, entities_count, duration_ms, errors[] }` |
| POST | `/deploy-instructions` | Body: `{"target"?: "@Project" | "<AgentName>" | "/abs/path", "agent"?: "<AgentName>", "workspace_path"?: "@Project", "ticket"?: "ABCX01"}`. Deploys a project folder (`@Project` or `/abs/path`: `GeneralPurpose`, its `skills` and `mcp_servers`), an instruction bundle (`@Project/instructions/<bundle>`), a base agent (`<AgentName>`: `DuetData/agents/<AgentName>` + active bar tabs), or a BB Workspace Tab environment (`agent` / `target` + `ticket`: `DuetData/workspaces/bb/<code>/<ticket>/<AgentName>` with `# Workspace`, inherited `ContextTree` skills, MCP servers and project `modules`, returning `path`). The former `focus_tab` is refused with 400. Returns `{ status: "ok", mode, notes, deployed, warnings, errors, path? }` or `{ status: "unknown", reason }` — see Deploy Instructions below |
| GET | `/tabs` | Every Workspace Tab with its place, ticket, open pages and last page — see [Focus tabs](#focus-tabs) |
| POST | `/tabs/new-intent`, `/tabs/create`, `/tabs/place`, `/tabs/save-page` | Add a New workspace tab, create the tab of a ticket, move a tab on the bar or pause it, remember its last page — see [Focus tabs](#focus-tabs) |
| POST | `/tabs/open-page`, `/tabs/close-page`, `/tabs/update-page`, `/tabs/search-results` | Keep a page open in a tab's sidebar, close it, change an open search, or keep its results — see [Focus tabs](#focus-tabs) |
| POST | `/focus/folders` | Body `{ticket}` → `{folders, errors}`: the folders of a focus ticket for a shell to show, from the context the `# Workspace` section is written from (`services/focus.py:focus_folders`). A folder is `{address, path, kind, exists}`; `kind` is `ticket`, `worktree`, `project`, `product`, `reference`, `duet-data` or `user-data`, in that order; the last two are the machine's own folders `@DuetData` and `@UserData`, shown beside every ticket's. A repo with conflicting addresses is named nowhere. An unknown ticket is 409 |
| POST | `/paths/resolve` | Body `{addresses}` → `{paths}`: alpha paths for a shell that shows files — see [Alpha-path resolution](#alpha-path-resolution-resolve_paths) |
| POST | `/tickets/{action}` | JSON object of MCP action arguments → `{text, is_error, tickets}`. Each affected ticket reports `number, name, shelf, folder, owner, branch, worktrees, parked` and its own `additional_projects` array (including `[]`) or `null` without one. See [Ticket tools](#ticket-tools). Unknown action: 404. Non-object body: 400. Operation failure: 200 with `is_error: true`. |

### MCP Tools

The canonical Streamable HTTP endpoint is `/mcp`. Both `/mcp` and `/mcp/` reach the same session manager directly, without an HTTP redirect, including follow-up requests for an existing session.

| Tool | Returns |
|------|---------|
| `duet_data_path` | string directly |
| `turn_plan` | Plan text as unstructured content (prototype: one turn's checklist, stateless; `fmt` picks `md` / `html` / `line` / `plain`; `structured_output=False` keeps the client from showing a `{"result": ...}` envelope) |
| `resolve_paths` | Markdown text, one `### <path>` section per requested alpha path (see [Alpha-path resolution](#alpha-path-resolution-resolve_paths)); `structured_output=False`; empty list → `INVALID_PARAMS` |
| `turn_report` | The given report text unchanged, as unstructured content (prototype: one agent report on preparing the answer, free-form Markdown chosen by the caller; the first non-empty line must be a `### ` heading with text, otherwise `INVALID_PARAMS`; `structured_output=False` for the same reason as `turn_plan`) |
| `orientation` | English Markdown for a focus ticket alone or a window, see [Orientation](#orientation); `structured_output=False`. |
| `tickets` | Markdown: an overview of a project's tickets (a desk's are its tickets project's), a filtered list (`shelf`, `parent`), or one or more tickets by number (see [Ticket tools](#ticket-tools)); read-only; `structured_output=False` |
| `new_ticket` | Markdown: the new number, folder, stable `@NUMBER` address and the frontmatter written; not idempotent |
| `move_ticket` | Markdown: the new folder, the worktrees and branches removed, and, when a close or reopen date was recorded, the updated frontmatter; optional `parked` (map repo → parked branch, backlog only); idempotent (see [Ticket branches](#ticket-branches)) |
| `edit_ticket` | Markdown: what changed (with the previous values) and the updated frontmatter; idempotent |
| `prepare_ticket` | Markdown: the ticket's folder and whether its notepad was created; idempotent (see [Ticket tools](#ticket-tools)) |
| `add_worktree` | Markdown: the ticket card with its branch and worktree paths, the base the branch started from, the unpushed commits of the local `main` it was created without (`ignore_local_commits`), and the updated frontmatter; one call, one repo; idempotent (see [Ticket branches](#ticket-branches)) |
| `project_tree` | Flat list of registered projects linked by `id` / `parent_id` (`type: "project"`, projecting the same registry records as `GET /projects` without `manifest_error`) — with repository declarations and `ticket_code`; folders without their own manifest are not separate records |
| `deploy_instructions` | `deploy_instructions(target)` — deploys an agent by name (`"Genesis"`), an instruction bundle (`"@Nexus/instructions/duet-core"`) or a project folder (`"@DuetLab"` or absolute path), returning the same success report or an MCP error with the diagnostic from `POST /deploy-instructions`; runs `OrientationService.deploy_instructions` in a worker thread — see [Deploy Instructions](#deploy-instructions) |
| `scan` | dict directly |
| `health` | `{ status, version, uptime_seconds }` |

**Project discovery:** `project_tree` replaces `workspace_tree`, `business_tree`, and `contexts`; none of the old MCP tool names is registered. `GET /projects` (with compatibility alias `GET /workspaces`), the `workspaces.json` cache and `EntitiesService.get_workspaces()` serve the registry to Extension, Host, and Duet Shell.

**Format note:** REST wraps in `{ key: value }` (extensibility); MCP returns data directly (AI convenience).

**Contracts:**
- `/stop` is REST-only and not an MCP tool: the backend is stopped with `duet backend stop`, which also checks that the process has exited.
- Errors: `McpError` with JSON-RPC codes (`INVALID_PARAMS` -32602, `INTERNAL_ERROR` -32603).
- Empty result returns `[]`, not exception.

### MCP stdio bridge

`mcp_stdio_bridge.py` lets a client that can only launch stdio MCP servers reach `/mcp`. Claude Desktop is the one such client: Host registers `<DuetData>/.venv` Python + `<DuetData>/backend/mcp_stdio_bridge.py http://127.0.0.1:<port>/mcp/` in its `claude_desktop_config.json` (Host spec, *AI Clients*). It is not part of the server process — Desktop starts one bridge per connection, and the bridge talks to the running backend over HTTP like any other client.

| Contract | Behavior |
|----------|----------|
| Wire | Newline-delimited JSON-RPC on stdin/stdout, UTF-8; each message is POSTed to the URL as is. The answer (plain JSON, or SSE `data:` lines) is written back; `202` produces no output |
| Session | `Mcp-Session-Id` from the `initialize` answer and `MCP-Protocol-Version` from its result are sent on every later message; `DELETE` ends the session when stdin closes |
| Backend not up | Connection failures are retried for 30 s (Desktop starts at login, often before the backend has been started; a deploy restarts it) |
| Backend restarted | A `404` (session forgotten) makes the bridge replay the client's own `initialize` on a new session, send `notifications/initialized`, and resend the request once; the replay's answer is not shown to the client. Concurrent requests share one replay. A failed replay keeps the stale session id, so the next message meets `404` again and retries (a message with no id gets `400`, which would never trigger a retry); a client `initialize` that failed is replayed before the next message |
| Failure | Any request the backend cannot answer still gets a JSON-RPC error (`-32603`) on its own id — never silence. Diagnostics go to stderr (Desktop: `mcp-server-duet.log`) |
| Concurrency | Requests run in parallel threads, so a long tool call does not hold up the rest; `initialize`, notifications and responses are forwarded in order |
| Not covered | The server→client GET stream: the backend answers with plain JSON (`json_response=True`) and never pushes on its own |

Standard library only, so it runs on any venv regardless of the installed MCP SDK version. Deployed with the rest of `packages/backend` (`**/*.py`). Tests: `tests/test_mcp_stdio_bridge.py` (against a fake `/mcp` that can forget sessions).

### Claude wrapper (`claude_wrapper.py`)

The program that the Claude Code extension for VS Code starts in place of `claude` (setting `claudeCode.claudeProcessWrapper`), in every window and every VS Code fork on the machine (DUE069). It gives a chat the agent an agent tile in the Claude card of the Duet extension's chat chooser (`duet.chats.open`) asked for, and keeps that agent when the chat is resumed. The card's plain chat («Обычный чат») publishes a request with no agent, which the wrapper takes and answers without changing the launch: the plain tab then owns a request of its own and cannot take the one of a tile pressed right after it. The launch request it serves, its renames and its `result:` lines are a protocol shared with the Extension: see [`extension/spec/COMPONENT.md` → Agent chats (DUE069)](../../extension/spec/COMPONENT.md).

**How it runs.** Host copies the deployed `claude_wrapper.py` into an immutable release `DuetData/bin/claude-wrapper-releases/<release id>/` and builds the launcher `DuetData/bin/claude-wrapper[.exe]` that the setting names (Host spec, *Deploy Service*). The launcher runs `<DuetData>/.venv` Python `-I -S <release>/claude_wrapper.py <claude binary> <claude arguments…>`. The script finds DuetData from its own path (the parent of `bin/`); a script that is not in a `bin/claude-wrapper-releases/<id>/` folder launches `claude` unchanged and logs nothing. Standard library only, no backend import, Python 3.10 or later: the file is run alone.

**Parsing rules.**

| Input | Rule |
|-------|------|
| Arguments | The words of `sys.argv`, never joined into a string. A chat: the two adjacent words `--input-format`, `stream-json`. A resume: a word `--resume=<id>` or the pair `--resume`, `<id>`. Agent already chosen: the word `--agent` or a word starting with `--agent=` (`--agents` is not one) |
| Project | The launch's working folder (the window's first folder) is a Duet project when its `context.json` is a JSON object with a numeric `version` (`true`, `NaN` and `Infinity` are not numbers). The name is the `name` field of its `INDEX.md`, read by the Extension's rule (`core/intents/tickets.ts` `parseWorkspaceFrontmatter`, `core/pathUtils.ts` `frontmatterValue`, the final trim of `readWorkspaceManifest`) so that both compute the same launch folder: the first 8 KB, a cut character becomes U+FFFD; one BOM dropped; lines split by `\r?\n`; the first line is `---`; up to the next `---`, lines `name\s*:<value>`, the last one wins; the value is trimmed, a trailing `\s+#…` dropped, trimmed, one pair of equal quotes `"`, `'` or `` ` `` dropped, trimmed; empty, `null` and `~` are no name. Whitespace, `.` and `$` mean what they mean in JavaScript, not in Python. The cases both readers must agree on: `tests/shared/workspace-name-cases.json` |
| Launch folder | `DuetData/workspaces/<name>/chatLaunches/`; the wrapper creates it (`700`) and its log (`600`) when they are missing. A name that cannot name a folder (empty, `.`, `..`, a path separator, a leading dot, a control character — the Extension's `launchFolderNameProblem`) has no launch folder: unchanged, nothing logged |
| Pending request | `<deadline>_<8 hex>.txt`, deadline `YYYYMMDDHHmmss` UTC; valid while the current UTC time in whole seconds is not past the deadline |
| Request | UTF-8 lines `key: value`, split at the first `:`, key and value trimmed, the first line of a key wins; `protocol` must equal the wrapper's `PROTOCOL` (1); no `agent` line is the plain chat's request; an `agent` line is non-empty (`agent empty` otherwise), without control characters |
| Session agent | `${CLAUDE_CONFIG_DIR:-~/.claude}/projects/*/<session id>.jsonl` (found by file name, so the project folder name rule is not repeated), read line by line: the first line that parses as a JSON object with `"type": "agent-setting"` and a non-empty string `agentSetting`; a name with a control character (NUL among them) or one that cannot be encoded as an argument (a lone surrogate) is no agent. The record is not the first line of a real history; a fork's history starts with the records of its original, so a fork resumes with the original's agent |

**Algorithm**, on every launch ("unchanged" is `claude` with the original arguments):

1. The working folder is not a Duet project, or its name cannot name a launch folder → unchanged, nothing logged.
2. Open the project's `wrapper.log`; if that fails, unchanged, and no request is taken.
3. Agent already chosen → unchanged (`already-agent`).
4. Not a chat → unchanged (`not-chat`). Pending requests are not touched.
4a. A config probe — the chat arguments with `CLAUDE_CODE_CONFIG_PROBE` in the environment, which the Claude extension sets on its service launches that only read cloud sessions (2.1.332 makes them on every window open, seen in real logs) → unchanged (`config-probe`). Pending requests are not touched.
5. A resume → with the session agent, `--agent <name>` (`resume-agent <name>`); without a usable one, or when the id is not a UUID, unchanged (`resume-no-agent`).
6. A new chat → pending requests by name (deadline first), expired ones skipped; the first one renamed to `_<id>.txt` is this launch's. The wrapper appends `--- taken <ISO 8601 UTC with ms> pid <pid>`, then exactly one line: `result: agent-added` and launches with `--agent <agent>` (`new-chat-agent <id> <agent>`); for a request with no `agent` line (the plain chat's), `result: no-agent` and launches unchanged (`new-chat-plain <id>`); or `result: error <reason>` and launches unchanged (`new-chat-error <id> <reason>`). A request of another protocol gets `result: error protocol <its protocol> unsupported, wrapper protocol 1`, with an `agent` line or without; an `agent` line that is there but empty gets `result: error agent empty`. Nothing else is written to the request. Both lines are written before `claude` starts, so `agent-added` and `no-agent` confirm the choice of arguments, not the start: if the final arguments then fail to start and the original ones are started instead, only the line on stderr shows it.
7. No pending request → unchanged (`new-chat-default`): the chat gets the default agent of the project's settings.

`--agent <name>` is appended at the end, as two words. Any failure of the wrapper's own logic launches unchanged and logs `wrapper-error <message>` when the log is open. Nothing is written to stdout before `claude` starts: stdout carries stream-json to the extension.

**Environment.** `claude` gets the environment the launcher got. Python's C locale coercion (PEP 538), which `-I` keeps on, sets `LC_CTYPE` (to `C.UTF-8`) before the script runs when the locale is `C` or unset. The script's contract: when `DUET_WRAPPER_LC_CTYPE` is in its environment (empty: `LC_CTYPE` was unset; `set:<value>`: it was set, perhaps to empty), before anything else it sets `LC_CTYPE` back to that value or removes it, and drops the marker, so neither the log nor `claude` sees the coerced value or the marker. The POSIX launcher is expected to set the marker just before it runs Python (Host spec, *Deploy Service*). Without the marker (a launcher that does not write it, Windows, which has no coercion) the environment is left as Python has it.

**Starting `claude`.** POSIX: `os.execvp` — the process becomes `claude`, with the same pid and streams. Windows has no such replacement, so `claude` runs as a child (`subprocess.Popen` with a list of arguments, which quotes them for the C runtime, and `CREATE_NO_WINDOW`, because the extension starts the launcher hidden) with the inherited streams, working folder and environment; the wrapper waits and exits with its exit code; the launcher's job object ends the tree when the tab closes. When the final arguments cannot start (any exception, such as a word the system cannot pass), the original arguments are started instead, after a line on stderr; a child that has started is never started again. A `claude` that cannot be started with its original arguments either: a line on stderr, exit code 127.

**Log** `chatLaunches/wrapper.log`, one block per launch, written with one `write` so blocks of concurrent launches do not mix:

```
=== 2026-11-28T15:30:00.912Z pid 81808 release 0123456789abcdef
cwd: /Users/me/Desk
arg 0: /…/claude
arg 1: --output-format
…
arg 6 [+]: --agent
arg 7 [+]: Socrates
env CLAUDE_CONFIG_DIR=/Users/me/.claude
…
decision: new-chat-agent 20261128153015_7f3a91c2 Socrates
```

Every argument and the whole environment are logged with their values, unmasked (the files are the user's own, `600` in a `700` folder). Words the wrapper added are marked `[+]`; line breaks inside a value are written `\n` (`\r` for CR); a value that is not valid Unicode is backslash-escaped. A log past 512 KB becomes `wrapper.log.1` (the previous `.1` is deleted) before the next block: at most two files of about half a megabyte, so the recent history stays and nothing piles up that nobody cleans. The log is looked at again just before the rename, and renamed only when it is still past the limit and still the same file, so a log another wrapper has just rotated and started anew never replaces `.1`. A lost log block never undoes a request already served.

Tests: `tests/test_claude_wrapper.py` — the script copied into a temporary release folder and run with `python -I -S` in front of a fake `claude` that prints its arguments, pid and stdin.

### Orientation

Contract — what the tool answers for which folder: [PRODUCT.md → Orientation](../../../spec/PRODUCT.md#orientation). Logic: `services/orientation.py`, `OrientationService.get_orientation(path, additional_folders, key, interpretation, ticket)`. Every result is prefixed with the user name from `config.get_user_name()`, including repo, outside-Duet and unregistered-folder results. The getter rereads shared settings on every call, defaults only an absent `user_name` to `Human`, and validates a configured value with `normalize_user_name` (the shared user-name rule from the contract) without writing. Below is only what the contract does not say.

**Failures.** `path` is absolute. One worker thread holds the registry snapshot through rendering. Bad arguments, a 30-second timeout, a failed snapshot or unreadable shelves return `isError: true` with the reason. Individual data errors are Markdown, not a failed call.

**Current Workspace sections and `orient`.** `OrientationService.tab_section(number)` and `base_section()` build the stable `# Current Workspace` tail written into BB ticket workspace folders and base agent folders (pointing sessions to `duet orient '@<number>'` or `duet orient` without baking expiring absolute paths); `deploy_instructions.project_section(project)` writes `# Duet Intro` + `# Current Workspace` into project folders. `OrientationService.orient(targets, ticket=..., additional_folders=...)` distills live orientation across any mix of directories, `@Project`, and ticket targets, walking up from subfolders, extracting tickets from BB tab folders and ticket worktrees, checking `$MetaEnterprise` (`"meta": true`) live on disk, and rendering the project hierarchy (`services/focus.py`), active project `modules`, repositories, branches, diagnostics, and ordered `Startup reading`.

**Window.**

- **Check order.** `path` — the window's first folder — is NFC-normalized and resolved; `DuetData/repos` is checked before the root project folders.
- **`resolve_workspace(folder)`** is the one rule "folder → project", shared with Deploy Instructions: the window is a Duet project window only when its first folder **is** a project folder — the folder that holds `context.json` and is registered. The folder's path relative to its root project folder must equal a project's `drive_path` exactly (`db.find_by_drive_path`); there is no "nearest project up the tree". A folder inside a project — a ticket's folder, a direction without its own manifest, any deeper subfolder — resolves to `None` and is answered exactly as a folder outside Duet: no project, no ticket of work, no calibration. A folder under `DuetData/repos` resolves to `None` and gets the repo or worktree answer.
- **Names after `@`** are the registered entity names (`МетаЛаб`), not folder names (`!МетаЛаб`).
- **Paths and reading order.** The answer names, in this order, and asks to read the entry points (`INDEX.md`) of, in the same order:
  1. the root project — `(root project folder)`, step "Read root project entry point";
  2. for a project with `ticket-code: inherit` (a desk), its tickets project — the nearest ancestor with a code of its own, never a desk or a project without a code in between — `(tickets project — the tickets this project works on live here)`, step "Read tickets project entry point";
  3. the active project — `(active project folder — this session's system prompt and skills are deployed here)`, step "Read project entry point"; a root project that is itself active is named once as `(active root project folder — …)`, step "Read root project entry point";

  then the active project's repos, and, with a ticket of work, a last step "Read ticket entry point" for the ticket's `INDEX.md`. The owner of a ticket of work is usually one of these and then gets no line of its own; a ticket of another owner adds the owner after the active project — `(ticket owner project — the ticket of work lives here)`, step "Read ticket owner project entry point" — because its entry point holds the rules for its tickets (`test_ticket_of_another_owner_as_second_folder`, `test_owner_already_listed_gets_no_second_line`). A project that fills two roles is listed once with both labels joined by `; ` (a desk whose tickets project is the root). Other intermediate parents — projects without a code, desks between a desk and its tickets project — are never named nor read (`test_intermediate_parents_are_not_listed`, `test_desk_inside_a_desk`): the entry points carry what they say.
- **Ticket code.** One line after the paths: `**Ticket code:** \`DUE\`` for a code of its own; for a desk, `` **Ticket code:** `DUE`, inherited from `@DuetLab`: this project works on its tickets``; for `inherit` with no coded ancestor, `**Ticket code:** Error: …` naming the configuration error. It is the one thing about tickets an agent can't learn elsewhere.
- **Meta root project.** Its own answer adds `**Other root projects** (this root project is meta: it manages the others):`, one line per other root in `root_workspace_folders` order with its entry point's file name.
- **The window's ticket.** `additional_folders` are walked in order (`_window_ticket`), and the first **ticket folder** among them is the window's ticket folder; folders before it that are no ticket folders (repos, worktrees, the owner) are skipped. A folder is a ticket folder when its own name parses as a number (`DUE063` or `DUE063_*`), it lies on a `work/`, `backlog/` or `archive/` shelf (up to three grouping levels, `archive/202611/…`), the folder above that shelf is a registered project folder, and the number's code is that project's own `ticket-code` (`_ticket_folder`). It is the window's ticket whoever owns it, and the search does not go on down the list.
- **Any ticket in any project.** A ticket of another owner — the window's ticket folder or an explicit `ticket` — is the ticket of work like a ticket of the window's own tickets project (`tickets(number=…)` describes any ticket too). A first folder that is no project folder — a repo, a ticket's worktree, a folder inside a project, outside Duet — allows no ticket of work at all, whichever way the ticket is passed: the answer ends with one line instead, ``Ticket `@DUE063` is no ticket of work here, because this folder is no project folder: open a project to work on it (its owner project is `@DuetLab`); `tickets(number="DUE063")` gives its card.`` (for a window ticket folder: ``The window's ticket folder `@DUE063` is no ticket of work here, because this folder is no project folder: open a project …``); an explicit `ticket` that can't be found gives `**Ticket:** Error: …` there.
- **`ticket`.** An explicit `ticket` wins over the window's; when both are given and differ, one line before the ticket section says so: ``**Note:** the window's ticket folder is `@DUE062`, but `ticket` names `DUE063`; this answer is about `DUE063`.`` The ticket section (`views.ticket_orientation`) follows the plain answer and comes before calibration: number, name, ticket type (`task`, `initiative`, `routine`), state, owner project, additional projects with their source and diagnostics, the folder, and its branch block (see [Ticket branches](#ticket-branches)) or a line saying it has no branch and its work goes to `main` of the main clones. A ticket that can't be found gives `**Ticket:** Error: …` in that section; the rest of the answer stays.
- **Repo answer.** The repo is the first path segment under `repos`; the `repos` folder itself is answered as outside Duet. A ticket's worktree, `<alias>.wt-<ticket number>`, is answered as ``Not a project folder: this path is inside the worktree of a ticket.``: its own line `@<alias>.wt-<number>` (worktree of ticket `@<number>`) with its path, the main clone `@<alias>.git` beside it, and the worktree's `README.md` to read. Any other `X.wt-N` folder stands for `X.git`. `Declared by` is read from the manifests on disk of every project in the DB, because a shared repo has only one `product_repo` row (see Scanner).
- **Calibration.** `OrientationService._calibration` builds the block the contract describes ([PRODUCT.md → Orientation](../../../spec/PRODUCT.md#orientation), "Calibration") and `get_orientation` appends it after a blank line. The calibration file is found when `resolve_workspace` picks a project for `path` with a readable manifest: every project folder runs `GeneralPurpose` (`deploy_instructions.PROJECT_FOLDER_AGENT`), whose source `<Project>/instructions/<bundle>/agents/GeneralPurpose.md` is found by `find_agent`, and the sibling `<stem>-calibration.md` is read as UTF-8 with the deployer's frontmatter shape. Keys are compared after NFC, `strip` and `casefold`. Any read or parse failure gives no common reading, never an error, because orientation is the session gate.
- **Not registered.** A configured root project folder, or a folder with `context.json` inside one, that the DB has no project for — the manifest is invalid, or the first scan has not finished — is answered with ``Not a project folder: this folder has a manifest or is a root project folder, but no project is registered for it. Run `scan` and call `orientation` again.`` Any other folder inside a root is answered as outside Duet.

### Ticket tools

Six operations let an agent work with tickets in one call each instead of listing folders, counting numbers and editing frontmatter by hand: `tickets` (read), `new_ticket`, `move_ticket`, `edit_ticket`, `add_worktree` and `prepare_ticket` (write). They have two entry points over one implementation: the MCP tools of those names for agents, and `POST /tickets/{action}` for the shells (the Extension, the Duet Shell plugin). Logic: the `services/tickets/` package; each operation takes a `TicketEnv` first — the registered projects (`WorkspaceRef`: name, folder, and the parent's name from the registry), today's date and `DuetData/repos` — which `OrientationService.ticket_action` builds from the DB, the machine's local date and `config.get_repos_path`. Ticket folders and their `INDEX.md` are written only here, also for the navigator. Two other places write to a project's Drive folder: the [navigator](#navigator) adds a `ticket-code` to the project's own `INDEX.md`, and the [focus tabs](#focus-tabs) keep `bb-open-pages.yaml` in the ticket's folder.

**Model.** A ticket is a folder `<number>_<Name>` under a project's `work/`, `backlog/` or `archive/`, found by the same walk as `resolve_paths` (`list_ticket_folders`), so a number the tools consider free is one the resolver can't find. Its metadata is the YAML frontmatter of its `INDEX.md`. The tools own the ticket's name and the frontmatter. The name lives in the folder name and in the title heading (the first `# ` line) of `INDEX.md`, and a rename changes both — where the heading contains the old name; a heading that doesn't mention it is left alone and reported. Everything else below the frontmatter is never modified. The frontmatter is edited line by line (`frontmatter.py`), never re-serialized, so untouched lines, comments, line endings and the body stay byte for byte.

**Ready to work in.** `prepare_ticket(ticket)` makes the folder of an existing ticket ready: today that means it has the person's notepad, `Notepad.md`. A missing one is created exclusively (never over a file that is there, whatever the case of its name on this disk) with the heading the Extension writes, `# DUE017 · Intent Switcher · Notepad`, or `# DUE017 · Notepad` for a ticket without a name, and an empty line; the folder itself is never created. An existing notepad is never touched, not even its heading: the file is the person's. Something under that name that isn't a file is refused, and a heading that couldn't be written after the file was created is reported as such. A shell calls it when the person enters the ticket, so a notepad that was deleted comes back; creating a ticket doesn't call it. Idempotent: a ready ticket answers "No changes."

**Frontmatter.** `new_ticket` writes `folder-type: ticket`, `ticket-type` (`task`, `initiative`, or `routine`), optional icon and description, `opened`, optional `additional-projects` and `parent`. An array is a block of quoted addresses, even for one item, or `[]`. The parser accepts block and flow sequences of strings without aliases. It parses the relevant top-level fields separately so unrelated legacy values need not be valid YAML. An unclosed header, a duplicate requested key or an invalid value is not absence.

**Two rules** (`model.py`, the same ones the Extension applies):

- *Tickets project* of a project W: W when its `INDEX.md` gives a code of its own; with `ticket-code: inherit` (W is a desk), the nearest ancestor by the registry's `parent_id` with a code of its own — a desk or a project without a code in between is skipped, never a tickets project — none is an error naming W; with no `ticket-code`, W has no tickets, also an error that says how to declare one. Codes are read live from `INDEX.md`, never from the DB, so a code added a moment ago works at once.
- *Owner* of a ticket: the project on whose shelf its folder lies, found by the code of its number.

**Owner and desks.** Context can include any registered ordinary project. It does not expand the owner and desk set used for branches (`model.allowed_workspaces`).

**Rules the tools enforce.** Numbers: one past the highest in use, per ticket type (`DUE001` tasks, `DUEX01` initiatives, `DUEA01` routines); gaps are never reused. Names: PascalCase (`naming.py`); the extension has no copy of this rule and creates and moves tickets through `POST /tickets/{action}`. An empty name makes a ticket with just its number. Parent: only a task has one, and it must be an open initiative or routine of the same owner. Dates: moving to the archive appends today to `closed`, moving out appends to `reopened`; a single date is a scalar, more are a list, nothing is overwritten. An initiative or routine can't be closed while a ticket under it is open.

**Contract.**

- Every operation returns a `Result(text, is_error, tickets)`; `tickets` is the affected tickets as data, for clients that are programs. MCP maps `is_error` to `isError: true`; the text of a failure starts with `Error:` and says how to fix it. A batch lookup (`tickets(number=[...])`) that resolves at least one ticket is a success that names the numbers that failed.
- An error means nothing changed. Writes validate first, write `INDEX.md` atomically (temp file + `os.replace`), and roll back a folder move when the write after it fails. A new ticket appears whole: its folder is put together on the shelf as `.duet-new-ticket`, which no list of tickets shows, and then renamed. A crash before the rename leaves no ticket and the number free, and the next creation on that shelf removes the leftover: only the files a creation writes. Anything else in that folder stays, and the creation is refused with the folder's name. A rename never replaces a folder with something in it: if someone has just taken the place, the next number is used. If the rollback itself fails, the message describes the exact state left on disk. Removing a ticket's worktrees can fail halfway and can't be undone; that follows the rule of partial failures in [Ticket branches](#ticket-branches).
- An `INDEX.md` that can't be read (I/O error, invalid UTF-8) is not an empty one: the ticket is listed as unreadable and can't be modified, and a folder that can't be listed fails the call rather than producing a partial list.
- `move_ticket` and `edit_ticket` are idempotent: asking for the state a ticket is already in succeeds with "No changes". `new_ticket` is not: a caller that doesn't know whether its call went through must look with `tickets` before calling again.
- Reads and writes share one lock (`model.disk_lock`): a read holds it while it lists the folders, a write for its whole duration. Without it a read that overlaps a move can find the ticket in neither place or in both. Taking the lock has a 20-second deadline, so an operation stalled on the drive makes the next ones fail with an error instead of queueing behind it forever.
- A move of a ticket's folder — with the `INDEX.md` write and the rollback that go with it — also holds that ticket's folder lock (`model.folder_lock`), and so does every file Duet writes into the folder whose place depends on where it is (the open pages). The lock is per ticket and reentrant, so no such file lands between a move and its rollback. A plain move takes it inside `disk_lock`. Closing or shelving a ticket with branches takes it before it removes any worktree or branch (`branches.FOLDER_WAIT_SECONDS`, 20 s, while only the ticket's lock is held) and holds it until the move is written, taking `disk_lock` inside: a busy folder stops the operation while nothing has been removed. Waits differ by who waits: a plain move holds `disk_lock` while it waits, so it waits at most `MOVE_FOLDER_WAIT_SECONDS` (2 s) and then fails with «the drive may be stalled», rather than hold up every other ticket operation, which also keeps the two orders from blocking each other; opening or closing a page waits 20 seconds (`LOCK_TIMEOUT_SECONDS`); the front page, written by a thread of its own, waits as long as it takes.
- One-line fields (`description`, `icon`) are collapsed to a single line before they are written, and a description is limited to 300 characters. Frontmatter is split on line feeds only, never on U+2028 and similar, so pasted text can't turn into an extra field.
- Word rules (DUE039): a ticket name is two words, three only when two can't name it — four or more are rejected; a description is the fewest words that carry what the ticket is for — up to 5 pass silently, 6 or 7 succeed with a `Note:` in the response, 8 or more are rejected. Words are what stands between spaces, and a one-character word is not counted (`naming.count_words`), so a dash or a single-letter preposition never uses up the limit. One constant per rule feeds the warning and the error, so both repeat the rule rather than a bare number.
- `edit_ticket(routine_type=...)` writes a routine's class into `routine-type` (DUE039): lower case, words joined by hyphens (`project-curation`), only on a routine; `""` removes it. `new_ticket` creates the routine, this call names its class; inside the server `writes.create_ticket` writes both at once. The value is a key matched exactly by the Extension (`findRoutine`) and by work skills; the Backend keeps no list of values.
- A rewritten `INDEX.md` keeps its permissions. A read-only flag doesn't stop the tools: nothing in Duet sets it on a ticket, and where Duet does use it (deployed instruction files) it means "managed by Duet", which the frontmatter is. On Windows, where the read-only attribute refuses a replace, `write_index` clears it on the old file first (`fileio.replace_over_read_only`); the new file carries it again.
- `tickets(number=[...])` gives each number its own section; a number that fails gets an `Error:` section and the first line counts the successes. The call is an error only when every number fails. Writes take one ticket per call.
- The MCP tools run the operation in a worker thread (`mcp_handler._ticket_tool`). Tickets live on a cloud-synced drive where a read can stall, and FastMCP would otherwise run a sync tool on the event loop and freeze every client. `tickets` gives up after 30 seconds with an error; writes have no deadline, because abandoning one halfway would leave its outcome unknown.
- Unknown arguments are rejected, with the same message on both entry points: `services.tickets.check_arguments` names the argument, suggests the closest valid one and lists the rest, and also refuses wrong types and missing required arguments. FastMCP's argument model ignores extra keys by default, so `mcp_handler._reject_unknown_arguments` wraps each tool's validation to run that check first and publishes `additionalProperties: false`; a misspelled argument can't fall back to a default on a tool that writes to disk.

**Projects in the tools.**

- `tickets(project="", code="", number="", parent="", shelf="")`: `project` is any registered project; its tickets project is listed. For a desk the overview heading reads `### Tickets of DuetLab (DUE), inherited by DuetDev`, and the other views (`shelf`, `parent`) start with the line `Tickets of DuetLab (DUE), inherited by DuetDev.` A `code` that contradicts the tickets project of `project` is an error; so is a `number` or `parent` of another owner.
- `new_ticket`: `project` requests a number (`ticket_type` defaults to `"task"`). If `additional_projects` is omitted or null, a child inherits. Only a parentless ticket requested through an ordinary desk gets that desk as its own list.
- `edit_ticket`: omission or null of `additional_projects` leaves the stored field alone. Both writes accept unique bare project addresses as an array, `[]` to stop inheritance, or `""` for no field. The owner is refused: it is always part of the context. Compare stored arrays in order, never the inherited values.
- `tickets(number=…)` and window orientation show the list in effect from `workspaces.effective_workspaces`, its source and diagnostics, and nothing for a ticket with only its owner. Follow parent numbers on the owner's loaded shelves, including the archive, only until the first list. Missing, ambiguous, cyclic and unreadable links leave the result unknown. An invalid address in a valid array does not hide other positions.
- Calls with the old argument names (`workspace`, `additional_workspaces`, `business`, `work_type`, `area`) are refused like any unknown argument.

**Arguments.** `parked` of `move_ticket` is an object of strings; `check_arguments` checks the type of each key and value, and the MCP schema publishes it as an object with string values. Values with a fixed set (`shelf`, `to`, `ticket_type`) are published as an `enum` in the schema but accepted as plain strings, so that `"Archive"` reaches the service: it normalizes the case and answers an unknown value in the tools' own error format instead of a validation dump.

**Tests.** `tests/test_ticket_cases.py` runs every folder under `tests/ticket_cases/` (a starting tree, a call, the expected response, the expected changes on disk; index in `tests/ticket_cases/CASES.md`); every case also has a desk `DuetDev` with `ticket-code: inherit` registered beside its tree. Behavior changes start there: the case first, then the code. The same file holds `TestWorkspaces` (the three rules with several projects: desks, a desk inside a desk, context outside the owner), `TestRollback` (failed writes, file permissions), `TestConcurrency` (reads during moves), `TestMcpBoundary` (strict arguments, `isError`, timeouts) and `TestFrontmatter`; the REST entry point is covered by `tests/test_api.py::TestTicketsEndpoint`. To check behavior on the real cloud drive rather than a local temp folder, point pytest's `--basetemp` at a scratch folder on the drive that lies outside every root workspace.

### Ticket branches

A ticket in work may get a short-lived branch when the user asks for one. The rules of working in branches are the skill's (`@duet-work.git/skills/duet-work/references/git-working-in-branches.md`); this is the server's part. Logic: `services/tickets/branches.py` (operations, locks, checks), `branch_info.py` (the fields and the block every answer shows), `git.py` (the git calls).

**Fields.** Only these operations write them; `new_ticket` and `edit_ticket` don't accept them. They follow `parent` in `FIELD_ORDER`.

```yaml
git-branch-name: ABC001_ShortName     # one branch name in every repo of the ticket
git-branch-repos:                     # the repos that have it, each with a worktree
  - Duet
  - duet-work
git-parked-branches:                  # per repo, where the next resume starts
  Duet: ABC001_parked-saved-work
```

`git-branch-repos` is written like any list (one value inline, more as items); the map is read and written by `Frontmatter.get_map` / `set_map`, one indented `repo: branch` line per entry. Map keys are repo aliases, not field names, so `Igor.source` or an alias starting with a digit reads back as written. The server writes and erases the first two fields together; a ticket with only one of them is refused by `add_worktree` and by closing and shelving, because a missing list doesn't prove that nothing is left.

**Names.** A ticket branch is the full ticket number, `_`, and Latin letters and digits (`DUE054_TicketBranches`); a parked branch is the number, `_parked-`, and lowercase words joined by hyphens (`DUE054_parked-branch-workflow`). Both also pass `git check-ref-format --branch`. The forms can't meet: a ticket branch has no hyphen. The server checks the form; choosing the name from the ticket's intent is the agent's job.

**Repos.** A ticket branches only in repos its owner knows: a repo is allowed when it is in `git_repos` of the ticket's owner or of one of its desks — the projects where its tickets are worked on (`allowed_repos`). A project nested in the owner is not a desk by being nested: one without a code works on no tickets, and one with a code of its own owns its own tickets, so its repos are not given to the outer owner's tickets. Duet_Genesis is nested in DuetLab but has a code of its own, `DGN`, so a `DUE` ticket can't mark branches in `Genesis.git`, which only Duet_Genesis declares; Duet_Genesis branches its own `DGN…` tickets there because it declares it. A repo both need is declared by both. `reference_repos` never are. The main clone is `DuetData/repos/<alias>.git`, always on `main`; the worktree is `DuetData/repos/<alias>.wt-<ticket number>`.

**`add_worktree(ticket, repo, branch, ignore_local_commits=false)`.** The ticket must be in `work` with a readable `INDEX.md`, the repo allowed, the name right, and equal to `git-branch-name` when that is set. The clone must exist and be a git repository. A retry — the worktree of this clone on this branch registered at the path, and both fields naming it — is "No changes" without touching the network. Anything else already there is an error and nothing is adopted: a folder at the path that isn't that worktree, a branch of that name without the worktree, a repo listed in the fields without its worktree. The base is the repo's entry in `git-parked-branches` when there is one (it must exist locally; a missing one is an error, never a fallback to `main`), otherwise `origin/main` right after `git fetch origin main`. Ticket branches are never based or rebased on unpushed work: it protects against local amend and squash, which the user does routinely before publishing. So on the `origin/main` path, when the local `main` of the clone has commits that aren't in the fetched `origin/main` (`git log <origin/main>..refs/heads/main`), the call is refused by default: the error lists them, newest first, as short sha and subject, one per line (at most 20, then a count of the rest), repeats the rule, and tells the agent to show it to the user before anything else. The refusal guards the user's attention, not the repo: it is the moment the user decides whether to start this ticket now or first finish and push what is in `main`. With `ignore_local_commits=true` the branch starts from `origin/main` anyway, and the answer lists the commits it doesn't have. A local `main` that is only behind `origin/main` has nothing unpushed and passes; the parked-branch path doesn't look at `main`; the server never moves the local `main`. `git worktree add --no-track -b <branch> <path> <base>` creates it, and only then are the fields written; a failed write removes the worktree and the branch again.

**`move_ticket` with a branch.** A ticket without branch fields and a call without `parked` take the plain path, entirely under one hold of `disk_lock`. A ticket whose fields are set, moved to `archive` or `backlog`, takes the branch path:

1. The ordinary checks of the move.
2. For each repo in `git-branch-repos`: the target is the parked branch named in `parked`, or `origin/main` after a fetch; the worktree must be registered at its path on the branch, `git status --porcelain --untracked-files=normal` must be empty (with `-c status.showUntrackedFiles=normal`, so a user setting can't hide a new file), and the branch tip must be an ancestor of the target. The checked tip is kept. The first failure is an error naming the repo and the condition; nothing is removed.
3. Under `disk_lock` the move is checked again and the fields compared with the ones checked.
4. Repo by repo, in field order: the tip still equals the checked one and the worktree is clean; `git worktree remove` without `--force` and with the same setting, so git refuses a worktree with an untracked file; `git update-ref -d refs/heads/<branch> <checked tip>`; then one write of `INDEX.md` drops the repo from `git-branch-repos` and, when shelving, sets or drops its entry in the map. For the last repo the same write erases both fields, records `closed` when closing, and moves the folder.

The branch is deleted with `update-ref` and the checked tip as the old value, a compare-and-delete: an agent's commit in the worktree after the check makes git refuse, and the branch stays with the new work (measured on git 2.54.0). The worktree goes first, because `update-ref` doesn't check whether a worktree has the branch. The server never deletes a commit it didn't check, and never discards, squashes or resets work. Closing leaves the parked branches and the map alone. Moving a ticket to `work` creates no worktree; reopening one doesn't restore its branch.

**Partial failures.** The fields stay the truth until the server itself has removed a repo's resources. A failure before step 4 changes nothing. A failure in step 4 names the repo, the worktree path, the branch, the checked tip, and what was already removed: a refused `worktree remove` (a locked worktree) leaves everything as it was; a refused `update-ref` leaves the branch with a tip the server didn't check and no worktree; a failed write leaves the fields naming a repo whose worktree and branch are gone. In each case the agent puts the repo back with git as the fields name it and retries; repos already removed have left the fields, so a retry doesn't need them back. The skill carries no recipes: the error carries the facts.

**`parked`** (backlog only) is a map repo → parked branch; an entry means "the base of the next resume" in that repo. For a repo with the branch, the named parked branch must match the form and exist, and becomes that repo's target in step 2; a repo with the branch that isn't named was discarded or merged, and its entry is dropped. For a repo without the branch, `""` drops the entry, the current value changes nothing (so a retry after a partial failure passes), and anything else is an error. A call with `parked` on a ticket without branch fields takes the parked path under the ticket's lock: it checks the map by the same rules and writes it with the move in one write of `INDEX.md`; a ticket already in `backlog` gets only the map written ("Updated parked branches of …", or "No changes").

**Unreadable `INDEX.md`.** Shelving a ticket whose `INDEX.md` can't be read is an error ("can't confirm that … has no branch"): shelving a ticket with a branch without its check would lose the branch from the records. Moving it to `work` works as before; to `archive` it never did.

**Locks and order.** Git work can take minutes and never runs under `disk_lock`, whose waiters give up after 20 seconds. A branch operation holds a lock per ticket for its whole length, and a lock per main clone while git runs in it, always in that order, ticket first; `disk_lock` is taken only briefly inside them, never the other way round; a ticket's folder lock is taken inside `disk_lock` by a plain move and around it by a move with branches (see the folder lock above). Waiting for them is limited to the fetch timeout plus a minute, then "another branch operation is still running". `move_ticket` reads the fields under `disk_lock`; with fields present it lets go, takes the ticket's lock and reads the ticket again. The fields disappear only in the last step, so a call over a ticket whose removal is unfinished also takes the branch path and waits. All these locks live in the server process; an agent's git in a terminal is not stopped by them, which is why the branch is deleted conditionally.

**Answers.** Every answer that returns a ticket shows the same block (`branch_info.block_lines`), only for a ticket with branch fields:

```markdown
**Branch:** `ABC001_ShortName`
* `Duet`: `@Duet.wt-ABC001` — `/…/DuetData/repos/Duet.wt-ABC001`
**Parked branches** (no worktree):
* `Duet`: `ABC001_parked-saved-work`
```

The card (lookup by number, and the answers of `new_ticket`, `move_ticket`, `edit_ticket`, `add_worktree`) shows it after the `INDEX.md` address and leaves the three fields out of its field list; a list indents it under the ticket's line; `resolve_paths` adds it after the ticket's type and state line; `orientation(ticket=…)` ends its ticket section with it. A worktree whose folder is missing is marked so. `@<alias>.git` always means the main clone; a worktree has its own address, `@<alias>.wt-<number>`, because `resolve_paths` takes any folder under `repos` as a head.

**Tests.** `tests/test_branches.py` builds a bare `origin`, main clones in `repos` and a project in a temporary folder, with git isolated from the user's configuration, and covers creation and its refusals, closing and shelving with their refusals and partial failures, the cycles of the parked map, and the answers.

### Focus tabs

A Workspace Tab is the place of one ticket in the BB shell. Its files are in `DuetData/workspaces/bb` ([PRODUCT.md → File layout](../../../spec/PRODUCT.md)); BB keeps the threads and their section. The Duet Shell plugin draws the bar and keeps appearance preferences on the client. There are no MCP tools for tabs.

**Routes.** They take JSON from this machine only: a request from another address, with a foreign `Host`, or with the `Origin` of any web page is refused with 403. A malformed body is 400, a request that can't be carried out 409, ticket folders that can't be read in time 503; the answer is `{error, code}`.

| Route | Body | Answer |
|-------|------|--------|
| `GET /tabs` | — | `{tabs, errors}`. Pinned tabs, then active ones, in their order on the bar, then the Basket, last paused first. A tab: `ticket`, `place` (`pinned`, `active`, `basket`), `sectionId`, `name`, `icon`, `color`, `shelf`, `paused`, `page`, `open`, `projects`, `errors`. `projects` names the projects the ticket belongs to: its additional projects, its own or its parent's, in their order, then the owner; an address that leads nowhere is left out, and the list is empty for a New intent tab and a ticket that can't be found |
| `POST /tabs/new-intent` | — | `{tab}`: a New intent tab at the end of the active row |
| `POST /tabs/create` | `ticket`, `sectionId`, `instead`? | `{created, tab}`. An existing tab is returned as it is, with `created: false` |
| `POST /tabs/place` | `tab`, `to`, `before`? | `{pinned, active}`. Only for tabs on the bar: for one in the Basket, or a pause of a pin, nothing changes. `before` names the neighbor to stand in front of, `null` the end of the row; without it a tab already in the row stays where it is |
| `POST /tabs/save-page` | `ticket`, `page` | `{ok}`, before the page is on disk |
| `POST /tabs/open-page`, `POST /tabs/close-page` | `ticket`, `page` | `{open}`, once the list is on disk. `page` is `file` or `url`; a thread is refused, BB's section keeps those. Doing it again changes nothing, the order included; the page to close need not exist any more. `page` may also be a search: opened with its whole definition, closed by `{search: id}`. Closing a search that is open deletes its report, `searches/<id>.md`, unless that report is itself pinned in this ticket: the answer adds `deleted` (the addresses actually deleted) and, when the page closed but the report couldn't be deleted, `deleteError`. The list is written first and the report deleted after it, under the same folder lock; only a plain file in a plain `searches` folder that starts with the report marker and names this search is deleted, and closing a search that isn't open deletes nothing |
| `POST /tabs/update-page` | `ticket`, `page` | `{open}`, once the list is on disk. `page` is the whole definition of a search; it replaces the open search with that ID in its place. A search that isn't open stays closed: a change that comes after the close must not bring it back |
| `POST /tabs/search-results` | `ticket`, `search`, `text` | `{address}`, once the report is on disk: the results of an open search as `searches/<id>.md` in the ticket's folder. `text` must start with `---\nformat: "duet-search-results/1"\n` and hold at most 16 MiB. The path is built from the checked ID; under the folder lock the search must still be open, only `searches/` is ever created, and a `searches` that is a link or leads out of the ticket's folder is refused. A failed write keeps the previous report. Closing the search deletes the report unless it is pinned (see `close-page`) |

- **Nothing about the ticket is stored with the tab.** The name is the title heading of its `INDEX.md`, else the folder name. The icon is the ticket's, else its parent's, its first additional project's, its owner's, else 🧭. Only tickets that have tabs, their parents, and the workspaces they name are read, and the poll takes the ticket codes from the last scan; `POST /tabs/create` and `POST /navigator/open` read them live. Once `/navigator/open` has created a ticket, its answer always has the number, whatever fails next: without it the person would create a second one. A ticket that can't be found leaves the tab in place with the reason in `errors`.
- **One replacement of `tabs.yaml` decides where a tab is** (`TabStore`). A tab the file doesn't list is in the Basket, so losing the file loses no tab. A file that makes no sense is renamed to `tabs.yaml.bad` and reported until the person deletes it; a read that merely fails changes nothing. `paused` is written before a tab leaves the bar, cleared after it returns, and ignored in between. A broken `tab.yaml` is reported and never rewritten; other edits keep its unknown fields and comments. In `tabs.yaml` a comment beside a ticket number, or above it, moves with it.
- **A New intent tab** is where a ticket is being chosen. It has none yet, so it has no folder, section, or last page, and `GET /tabs` returns it with `ticket: null` and its ID as `new`. It is a line `new-1` in the active row of `tabs.yaml`, with its color under `newIntents` in the same file. It moves in the row like any tab, can't be pinned, and is gone once it leaves the bar. `instead` in `/navigator/open` and `/tabs/create` names the one where the ticket was chosen: the ticket's tab takes its place in the same replacement of the file, and a new tab its color too. If that ticket is on the bar already, its tab stays where it is and the New intent tab goes. A tab from the Basket keeps its own color while that is free. A request that fails leaves the New intent tab.
- **A `sectionId` that two tabs name opens neither:** both are returned without it.
- **Colors** are names, not RGB values, both in `color` (on disk and on the wire) and in `tabs.yaml`'s `newIntents`. The primary names are `red`, `orange`, `yellow`, `green`, `teal`, `blue`, `purple`, and `pink`. Only after these are taken does Duet use `lilac`, `navy`, and `forest`. The first choice is random. After that, maximize the distance to the nearest occupied color in OKLab, pins included, using Joy's RGB values regardless of the client's mood. When all eleven are taken, use the least frequent one. A returning tab keeps its name if free. Changing a window's mood never changes a file. This palette is independent of the VS Code extension.
- **Tabs and tickets don't wait for each other.** The lock of the tab files covers only local reads and replacements. `disk_lock` may be held for long by a stalled drive, so `/tabs/place` and `/tabs/save-page` never take it, and each of the tab routes has worker threads of its own. Order: a tab's deploy lock, then briefly `disk_lock` or the lock of the tab files. The one wait between them is a ticket's folder lock: a page written into a ticket waits while that ticket's folder moves.
- **Open pages** are `bb-open-pages.yaml` in the ticket's folder, two keys, either of which may be missing. `open` lists what the person keeps open in the sidebar, in the order of its rows: `file` (an alpha path to a document or a folder, in one spelling: NFC, `/` only, no trailing separator) or `url`. A row may also be a search: `search` (its ID, `s_` and 6–32 lowercase letters or digits, given by the shell), `in` (1–50 alpha paths, each kept under its one address and listed once), `query` (one line, up to 1000 characters), `regex`, `case`, `word` (booleans), `include` and `exclude` (up to 50 masks); every field but `in` has a default and they are written in that order. A search is one row by its ID: two definitions under one ID make the file unreadable, the same text twice is a repeat. Opening a search that is open changes nothing; `update-page` changes it. `front` is the page that stood in the main area last: any of those, or `thread`, with `scroll` for a `url`. In `front` a search is only `{search: id}`; one that isn't in `open` is no page to return to, so `GET /tabs` answers `page: null` for it, also while it waits in memory. The ticket's own `Notepad.md` is always open and is never written to `open`: asked to open it, Duet changes nothing, and one written by hand is dropped on reading, as is a repeat. A file of the earlier form, a list of one page, is read as that page in `front`. Every write goes one way (`PageWriter._update`): under the ticket's folder lock (`model.folder_lock`), never `disk_lock` or the deploy lock — find the folder, read the file, change one key, replace the file. Duet's own moves wait for that lock; a folder that is gone has been moved by something else, so the file is looked for and read again: no folder is not no file, and an empty list written into the new place would lose what is open. The front page is accepted into memory and written from a thread of its own; until it is written, `GET /tabs` returns it from memory in place of `front` alone — `open` and a file that can't be read are always as the disk has them. A failing write is retried and reported in `errors`. A change of `open` returns once it is on disk and waits for the lock 20 seconds at most. A file that can't be read is never replaced: opening or closing a page is refused with the reason, and the front page stops being retried. A key set twice is such a file: which of two `open` lists is meant is anyone's guess. Duet keeps every `file` under its one address (`canonical` of `POST /paths/resolve`), however the shell reached it: the same file is never open twice, and both the row and the front page outlive a move of their ticket. An address that leads nowhere any more is kept as written, and a row closes under the address it has as well as under its one address.

Tests: `tests/test_tabs.py`, deploys into tabs in `tests/test_deploy_tool.py::TestTabs`.

### Navigator

`services/navigator.py` serves the page under the plus in the BB shell: choose a project, then a ticket to open. The functions take a `TicketEnv`, return plain data and raise `TicketError` on refusal. They are not MCP tools.

- **`board`** — the owner, its code, its tickets in `work` and `backlog`, and the possible actions. It writes nothing. A project without a code gets `own`, and `inherit` when one above has a code of its own. While the registry doesn't agree with the disk about the owner, or the owner is uncertain, the tickets are shown without actions and `scan_error` says why.
- **Whose tickets a project works on** is read from the disk: up its folders to the nearest code. Declarations on the way that can't be read, a repeated `name` or `ticket-code`, or a wrong value in it are a refusal. `create` and `open_home` check, right before the write and under the same `disk_lock`, that the chosen project is still in its folder under its name and that the registry names the same owner. The ticket service goes by the registry, so until a scan has seen a nearer owner, a ticket would land with the previous one. `TicketEnv.scanned_codes`, the codes as the last scan read them, also shows a code that is on disk but not in the registry.
- **`assign_code`** writes the `ticket-code` of a project that has none, its own or `inherit`. A code is never changed or removed here, and a field with a wrong value is not a missing one.
  - Under `disk_lock` everything is checked on disk, since the registry may be older: the manifest can be read and has the name the person chose, the field is still missing, the code is free, the owner named is still the nearest (`scanner.workspace_chain`). A workspace on the way up that can't be read is a refusal: it may be the nearest.
  - An unclosed or repeated field, or a header that can't be read, is a refusal, and so is a file that someone saved while the checks ran.
  - A code of its own also needs a complete walk of all roots (`scanner.find_workspace_folders`): the scan passes over what it can't read, and a taken code would look free. A code that would take desks from their owner is refused with their names. Whose a desk is follows the scan's rules, where a project with a broken manifest doesn't count; the same is checked as if every manifest were repaired. `CON`, `PRN`, `AUX` and `NUL` are refused too: Windows can't use them as folder names.
  - One line is added at the end of the frontmatter, its value in quotes, since YAML reads a bare `YES` as a boolean. Every other byte and the permissions stay.
  - Then a forced scan, and a check that it has read the code. If not, the code is written all the same, and the answer says so in `scan_error`. The answer then names the owner chosen in the call and offers no actions. Otherwise the board in it comes from the registry as it is after the scan. Repeating the call only scans.
- **`take`** opens a ticket by number: from `backlog` it goes to `work`, with the shelf checked under the same hold of `disk_lock` as the move; an archived one stays (`branches.take_ticket`).
- **`create`** makes a task in `work`, without a parent, as `new_ticket` does. It hands over the code of the owner it has just confirmed, so a manifest that fails to be read once is a refusal, not a ticket of the business above.
- **`open_home`** opens the Curator: a routine of the class `project-curation` on the owner's shelves, told apart by its own `additional-projects` — none for the business, the desk alone for a desk. The first by number in `work`, else in `backlog`. Finding and creating `<Project>Curation` happen under one hold of `disk_lock`, so two windows get one Curator. Moving it from `backlog` happens under the hold it was chosen in; one with branch fields is chosen again after waiting for its ticket lock. A routine in `work` or `backlog` whose `INDEX.md` can't be read, or a Curator whose own list is damaged, is an error even beside a healthy Curator; a routine folder without `INDEX.md` is not a Curator. The Extension applies the same rule (`isOwnRoutine`). A Curator that is only in the archive is reported.

Tests: `tests/test_navigator.py`.

### Alpha-path resolution (`resolve_paths`)

The MCP tool `resolve_paths(paths)` resolves the alpha paths agents write (normative grammar: [PRODUCT.md → @Alias Resolution](../../../spec/PRODUCT.md#alias-resolution)). Logic: `services/resolve_paths.py`; `OrientationService.resolve_paths` feeds it the projects from the DB, `<DuetData>/repos` and the DuetData folder itself. One call takes a list; every address gets its own result, and a failure in one never fails the call.

- **Head order:** `DuetData` (the data folder) → `UserData` (the person's home folder, `Path.home()`; for files of no project — downloads, documents) → repo dir under `DuetData/repos` → project name (canonical DB name, NFC; input is NFC-normalized) → ticket number `^[A-Z]{3}(\d{3}|[A-Z]\d{2})$`. `DuetData` and `UserData` are agent-only, like ticket heads, so deploy declarations don't accept them. `..` escaping the matched root is refused.
- **Tickets:** the owner is the one project whose `INDEX.md` frontmatter declares that code as its own `ticket-code` (`inherit` is not a code); codes are read **live** from `INDEX.md` on each call (not from the DB), so a code added a moment ago works without waiting for the watcher's rescan. The folder `<number>` / `<number>_*` is searched in the owner's `work/`, `backlog/`, `archive/` with up to 3 grouping levels (`archive/2026/09/`), never inside another ticket folder; state = first status dir; ticket type by the number's letter (`X` initiative, `A` routine, none task), kept as `TicketInfo.letter`; archive month from `YYYYMM` or `YYYY/MM`. The ticket line reads `Task DUE002, closed (archived September 2026). Owner project: DuetLab.`
- **Path form:** the absolute path is built on the root as configured — the root project folder from the machine config, `<DuetData>/repos`, the DuetData folder from the pointer — and is never resolved, so a root reached through a symlink (on macOS, the cloud folder through `~/Google Drive`) keeps that form in the answer. Symlinks are resolved only to check that the target stays inside its root. Ticket folders and deploy declarations (`resolve_at_path`) follow the same rule.
- **Missing file:** the absolute path is still returned (the agent may be creating it), with the nearest existing folder as an alpha path and an absolute path.
- **Refusals** (stable `error_code`; the message is in English, says what to do, and is rendered after `Error:`): `not_alpha_path`, `dot_segment` (a `.` or `..` segment anywhere in the address), `unknown_head` (suggests an exact-case name when only the case differs), `escapes_root` (the target leaves its root, e.g. through a symlink), `root_unavailable` (the registered folder of a project is not there — moved, or on an unmounted drive; only that address fails, the rest of the call resolves), `ticket_not_found`, `ticket_ambiguous` (two folders with one number), `ticket_code_conflict` (code declared by 2+ projects), `ticket_code_unregistered` — the tool searches every project for the folder and names its `INDEX.md` and the exact line `ticket-code: XYZ` to add to the frontmatter; when the folder sits in a workspace with another code, it says so instead.
- **Output:** Markdown, no JSON, no resolution chain (decided in DUE009).
- **For a shell that shows files:** `POST /paths/resolve {addresses}` (`locate_paths`) answers with one record per address, in order: `address` as asked, then either `path`, `root` (the folder it must stay inside, which the shell checks again after resolving symlinks), `exists` and `canonical`, or `error` with its `code`. `canonical` is the one address of the file, the rule the Extension's Copy @-Path follows: inside a ticket folder of a project with a code of its own, `@<number>/…`; otherwise from the deepest registered project that holds the path; otherwise a repo dir; otherwise `@DuetData`; otherwise `@UserData`, which holds most of the rest — a step of the shell's own, since the Extension doesn't know `@UserData` yet. So the same file reached through a parent project and by its ticket number has one address to copy, keep open and compare. Folders are compared with symlinks resolved, and symlinks below the head are not followed: the name is the address. Below `@UserData` they are: it holds the links to cloud drives (`~/Dropbox` → `~/Library/CloudStorage/Dropbox`), and a project reached through one keeps its own address; a place no other head claims keeps the `@UserData` address it was asked by. Ticket codes come from the last scan, because a shell asks on every folder it opens; a code the scan doesn't have yet is read from disk. Only a folder is a head: a file `work/DUE009_notes.md` is a file of its project. `canonical` is checked by resolving it: when it doesn't lead to the same place — a number two folders carry, a folder the shelves' walk skips — the address as asked is returned instead.

### Deploy Instructions

`POST /deploy-instructions` and the MCP tool `deploy_instructions(target)` materialize compiled bundle agents (`<Project>/instructions/<bundle>/agents/<Name>.md`) with their skill-modules, standalone `skills`, and `mcp_servers`. Idempotent — safe to call on every window open or BB thread launch. Targets:
1. **Project folder** (`target` / `workspace_path` is `@<Project>` or an absolute project path): resolves via `resolve_workspace` and installs `GeneralPurpose` (`PROJECT_FOLDER_AGENT`, which must be additive, else `AgentDeployError` before any write) ending with `# Duet Intro` (`duet guide intro`) and `# Current Workspace`, withdraws any legacy Duet-generated `.duet/modules/` copies (preserving `.pruned/` backups and hand-written files), and installs the declared `skills` and `mcp_servers` into the project's Drive folder. Modules are resolved in place via `duet module`. A project folder is deployed lazily, only when asked for: by the Extension for a window's first folder, or by an explicit `deploy_instructions`; a scan deploys nothing. Installing over an agent that a retired `agent` key once installed withdraws that agent's files.
2. **Base agent** (`target` / `agent` is `"<AgentName>"`, without `ticket`): builds `<AgentName>` via `services/agent_build.py`, installs it into `DuetData/agents/<AgentName>/` (with empty standalone `skills=[]`, its module source addresses in `.duet/modules.json`), and then updates any existing `<AgentName>` folder in active BB Workspace Tabs on the bar (`DuetData/workspaces/bb/<code>/<ticket>/<AgentName>/`).
3. **BB Workspace Tab agent** (`agent` / `target` is `"<AgentName>"`, with `ticket`): bootstraps `DuetData/agents/<AgentName>/` under `(ticket, <AgentName>)` deploy lock if missing, then installs `<AgentName>` into `DuetData/workspaces/bb/<code>/<ticket>/<AgentName>/` with `OrientationService.tab_section(ticket)` (`# Workspace`) appended, the standalone `skills` and `mcp_servers` inherited down `ContextTree(ticket)` (`focus.context_workspace_declarations`), and the project `modules` inherited down the same tree (`focus.context_workspace_modules`) joining the agent's own in its catalog, returning `path`.

**BB module index** (see [Shared skill-modules in BB](../../../spec/PRODUCT.md#shared-skill-modules-in-bb)). The deployment preflight checks names across the installation (`services/bundle_names.py`). It visits agent bundles and their imports, project declarations and transitive dependencies, even outside the selected ticket. The catalog checks command names in the specific environment. Write only `<environment>/.duet/modules.json` for the modules themselves, as `{"modules":{"bundle:module":"@Project/instructions/bundle/modules/module"}}` (0444). The BB plugin resolves the indexed address on the thread host. It reads the entry and resources directly and runs scripts from their source locations. BB modules are read in place, without rendering or copying. A redeploy rebuilds a damaged index.

**Agent & module compilation** (`services/agent_build.py`, `services/agent_templates.py`). Bundle discovery walks `<Project>/instructions/<bundle>/agents/*.md` (skipping `*-calibration.md`) across all registered projects, enforcing global agent-name uniqueness (`duplicate_agent`). `agent_build.py` resolves the transitive closure of `modules` + `requires` (all `@`-paths, rejecting conflicting `@`-paths on the same full `<bundle>:<module>` name), enforces `parts/<LEVEL>-<name>.md` heading-prefix discipline (`H2-`, `H3-`, `H4-`, `TXT-`), disables Mustache HTML escaping, renders `{{{duet.catalog}}}` (`## Modules and commands` + `### Commands` using `duet module load` / `duet module run`, where an explicit command that declares `!help` or `!памятка` takes both names and replaces the built-in one) and per-provider conditionals (`duet.provider.{claude,codex,antigravity}` and `provider.{claude,codex,antigravity}`). Modules are checked in place (`services/modules.py` resolves `duet module list | load | run` directly from active bundles) and are never copied into `.duet/modules/` or `.duet/modules.json`. Bundle deployment (`_deploy_bundle`) preflights affected agents, checks every module in the bundle, and validates affected already-deployed project manifests before writing any target on disk, then refreshes affected base agents and their active-tab folders, the agents in active tabs whose `ContextTree` projects give them an affected standalone skill or module (`context_workspace_modules` with `collect_agent_dependencies`), and the project folders that pass `_has_duet_deploy` whose own `skills` use the bundle or whose `GeneralPurpose` depends on the bundle. It never adds `GeneralPurpose` to a folder nobody opened through Duet: the other project folders take a new `GeneralPurpose` at their next lazy deploy. Client adapters install replacement mode (`keep_coding_instructions: false`) or additive mode (`keep_coding_instructions: true`; `.claude/output-styles/<Name>.md` + `outputStyle`, Codex `.duet-instructions.md` or per-project `.duet-instructions-<hash8>.md` inside nested git repos + `AGENTS.override.md` coexistence when `AGENTS.md` is present, Antigravity `excludeDefaultComponents: false`), preserving and restoring pre-existing user config values via `.duet/prompt-state.json`. For the input layout, error codes and exact failure boundary, see [PRODUCT.md → Deploy Instructions](../../../spec/PRODUCT.md#deploy-instructions).

<a id="tab-folders"></a>**Tab folders.** An agent started in a BB Workspace Tab runs in `DuetData/workspaces/bb/<code>/<ticket>/<agent>`. The folder itself records that the agent is used there; there is no list to fall out of step with the disk (`TabStore.agent_folders`). With `ticket` (not offered by the MCP tool) the deploy goes only there. The tab must exist; the agent's folder is created once the agent has built. Without it, the agent is built and installed into `DuetData/agents/<agent>` and then, side by side, into each of its folders whose tab is on the bar. That is asked under the tab's lock, so a tab on its way back from the Basket is not missed; neither is one whose first deploy is still running and has no folder yet. A tab that is busy or slow doesn't hold up the others. Tabs in the Basket are skipped and updated when they come back. In a tab the prompt ends with `OrientationService.tab_section` of the ticket (`# Workspace`); `DuetData/agents/<agent>` gets the prompt alone. Legacy folders under `DuetData/intents/bb/` are left untouched on disk so older non-archived BB threads keep their working directories.

**@-path resolution** (`services/at_paths.py`): `parse_at_path` takes `@<head>/<rest>` apart (`/` and `\` both separate segments, empty segments are dropped, text is compared in NFC), `find_base` resolves `<head>` to either a repo directory `<DuetData>/repos/<head>` (when it exists) or a project named `<head>` (→ that project's Drive folder), `join_under` keeps the target inside it, checking on resolved forms but returning the path unresolved. A `.` or `..` segment is refused anywhere in the address, because nothing needs one and leaving it to `Path.resolve()` once let `@..` reach the parent of the repos dir. `resolve_at_path` is those three for deploy declarations: a malformed, dotted, unknown or escaping entry resolves to `None` (warning + skip). The `resolve_paths` tool calls the same three and adds only the `@DuetData` and `@UserData` heads, ticket heads and its explanations; `tests/test_resolve_paths.py::TestSameGrammarAsDeploy` pins that both give one answer on every address with a repo or workspace head. `@DuetData`, `@UserData` and ticket heads are not accepted in deploy declarations.

**skills** (byte-for-byte copy into two targets: `<target>/.claude/skills/<name>/` for Claude Code and `<target>/.agents/skills/<name>/` — the cross-client convention):
- Absent key → not managed at all (either target). Present (even `[]`) → manage.
- Each declared @-path must be a directory containing `SKILL.md`; deploy-name = source dir name.
- Reserved name `.pruned` and deploy-name collisions are skipped with a warning.
- Not deployed, at any depth of the skill: directories named `tests`, `evals`, `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache` (`SKILL_EXCLUDED_DIRS`) — the skill's own test suite, eval set and dev caches, which a client never needs. Only directory names match, so a file `tests.md` or a singular `test/` still ships. A copy of them left by an earlier deploy is removed on the next one, like any entry the source dropped.
- Mirroring is **incremental**: a file is written only when its bytes differ, via temp-file + rename; entries the source dropped are removed. Project folders live on Drive, where deleting a file means "moved to Drive trash" and deploy runs on every window open — rebuilding the tree unconditionally filled the user's trash with every skill, many times a day.
- Deployed files are **read-only**: `0444`, or `0555` when the source file has the user x-bit (a skill may ship scripts meant to be run directly). The whole tree is Duet-managed, so a hand edit here is reverted on the next window open; the source is the thing to edit. Directories keep their default mode, since the prune pass has to unlink inside them. On Windows the mode is the read-only attribute alone, and it refuses a replace or a delete that POSIX leaves to the directory; the deploy goes through `fileio.replace_over_read_only`, `unlink_read_only` and `rmtree_read_only`, which clear the attribute on the one file in the way and put it back if the operation fails after all. A file whose bytes already match but whose mode doesn't is `chmod`-ed in place, never rewritten — a catch-up deploy over an existing tree costs no Drive revision.
- Prune (per target): any `<target>/skills/<x>` not in the declared set is moved into `<target>/skills/.pruned/<name>` (backup) before removal; `.pruned` is never itself pruned.

Project rules are read from INDEX after `orientation`, not generated into client files. The `instructions` and `memory` manifest fields have no consumers. The deploy leaves existing client instruction files untouched.

**Prompt** (the compiled prompt of a bundle `agent`; one prompt for three clients — normative description in [PRODUCT.md → Agent client installation](../../../spec/PRODUCT.md#agent-client-installation-keep_coding_instructions)):
- `_prompt_from_parts` checks the source and prepares a `_Prompt`. `_claude_frontmatter` double-quotes `name` and `description`, because Claude Code drops an agent whose name is not text and YAML 1.2 reads some plain strings of PyYAML as numbers (`1e3`). It cuts the other fields out of the source text by the positions of `yaml.compose` and never dumps them: PyYAML reads YAML 1.1, so a dump would turn `yes` into `true` and the text `"1e3"` into a number. The result must parse to exactly the expected fields; otherwise the prompt is unusable for every client. A `---` anywhere in that YAML makes the prompt unusable for every client, in agent mode before anything is written.
- `_install_prompt` writes each client's file and then its key. `_write_managed_if_changed` writes the file: read-only `0444`, `.bak` for a hand-written predecessor, no rewrite when already up to date. It returns False when a symlink blocks the file, and then the key stays as it was.
- `_banner` builds the banner of prompts and skills, with the version when there is one. A version never changes ownership, because `_is_generated` looks only at the start of the banner.
- `_is_generated` is the one test of whose a prompt file is: `<!-- AUTO-GENERATED by Duet from ` right after the frontmatter, or at the start of a file without one. It decides about keys, removal, retirement and `.bak`.
- Claude Code: `_selected_claude_agent` gives the generated agent file that `agent` names. The value must match the prompt name rule (`\w[\w.-]*`), so it can't lead out of `.claude/agents/`. It is read before the key changes, and `_retire_claude_agent` marks it afterwards, unless it is the same file as the new agent (`samefile`: names that differ only in case or Unicode form). An agent whose key could not be changed is not marked. `_delete_retired_claude_agents` runs on every install and withdrawal and looks only at files directly in `.claude/agents/`. `_retired_on` takes a plain date, which PyYAML reads as a `date`, and a quoted one. `RETIRED_FIELD`, `RETIRED_DAYS` and `RETIRED_NOTICE` hold the contract; the Extension reads the same field name (`agents.ts:RETIRED_FIELD`) and the same banner test (`agents.ts:duetGenerated`), so it offers no generated agent for a new chat.
- Codex: `_drop_toml_top_key` removes `model_instructions_file` when its value is exactly `CODEX_KEY_VALUE`, with or without the comment. `_remove_codex_instructions` then removes the file, unless `config.toml` still leads to it (paths are compared, so `./duet-instructions.md` counts) or can't be read.
- Antigravity: `_agy_agent` writes `name`, `description`, `mainAgent: true`, `subagent: false`, `excludeDefaultComponents: true`, `inheritMcp: true` and `tools` (`AGY_AGENT_TOOLS`), block lists indented under their key; then the banner and the source body. `_prune_generated_agy_agents` removes the other generated agents after a rename or withdrawal, with a directory left empty.
- `.claude/settings.json` and `.codex/config.toml` are shared with the user: `_set_json_key` / `_set_toml_top_key` edit only Duet's key and leave the rest, including the line endings of the TOML and the file mode. An existing file keeps whatever mode it has; a file Duet creates gets a plain `0644`. A TOML edit is accepted only if `tomllib` parses the result to exactly the expected data; otherwise the file is left untouched with a warning. Unparseable files likewise; on withdrawal they give no warning, since a workspace without a prompt of Duet's has nothing to withdraw.
- Declared-but-unusable source → warning, current deployment left as is.

**mcp_servers** (normative description in [PRODUCT.md → MCP servers](../../../spec/PRODUCT.md#mcp-servers-mcp_servers)):
- Works in both modes and doesn't select one. `manifest.py` checks only that the value is an object, so one bad entry doesn't take the project out of the registry. `_valid_servers` checks the entries before anything is installed and warns about each skipped one, `mcp_servers: <name>: <problem>; skipped`. In agent mode these are the only `warnings`, and they don't stop the install.
- `_write_mcp_json` owns `.mcp.json` and `.agents/mcp_config.json` whole. It compares data, not text, so a file with the right data is not rewritten; an unreadable one is replaced.
- `_set_toml_mcp_tables` owns every `mcp_servers` table of `config.toml`. `_edit_mcp_tables` cuts the tables that are not exactly as Duet writes them, sub-tables included, and appends the missing ones; blank lines and comments after a cut table's last key stay. A removed banner is restored. Inline tables, dotted keys and a multi-line string that holds a look-alike header fail the `tomllib` check, and the file is left untouched with a warning. This edit and that of the prompt key are independent.

**Response:**
- `{ status: "ok", mode, deployed: { skills_deployed: [...], skills_pruned: [...], agents_skills_deployed: [...], agents_skills_pruned: [...], modules_deployed: [...], modules_pruned: [...], system_prompt_written: [...], system_prompt_withdrawn: [...], mcp_servers_deployed: [...], mcp_servers_pruned: [...] }, warnings: [...], errors: [...] }` when the first path is a project folder. `modules_deployed` lists the agent's catalog `<bundle>:<module>` names (resolved in place via `duet module`), and `modules_pruned` lists any withdrawn legacy generated copies or dropped index entries. `system_prompt_written` includes an agent marked as retired, `system_prompt_withdrawn` one deleted after its 30 days. `mcp_servers_deployed` lists the declared servers at least one client has after the deploy, in manifest order, `mcp_servers_pruned` the servers removed from at least one client; both are empty without the key.
- `errors` lists the symlinks the deploy refused to follow, one string per symlink: `symlink: <path relative to the project folder> — …`. `_SymlinkGuard` enforces the rule [PRODUCT.md → Deploy Instructions](../../../spec/PRODUCT.md#deploy-instructions) states: `blocked(path)` checks every component from the project folder down to a path before it is written, replaced or deleted; prune loops report a symlinked entry instead of following it, except in `.claude/agents/`, where a symlink is the user's agent and is skipped silently; `links_under` / `rmtree` keep a directory that holds a symlink: an old `.pruned` backup, a stale directory in a mirrored skill, a directory where the source now has a file, and a skill to be pruned, which stays in place rather than move to `.pruned`, since a relative link would point elsewhere from there. Managed files are written through `_write_if_changed`, whose temp file has a random, exclusively created name, never a fixed `<name>.tmp` that could be a link. Each symlink is reported once per deploy, so a symlinked `.claude` behind skills, agent and settings is one error. A blocked path leaves its leg undeployed; the other legs go on, and `status` stays `ok`. A client's key follows its prompt file: when the file is blocked, the key is left as it was.
- `{ status: "unknown", reason: "not_a_project_folder" | "no_project_manifest" }` when the first path is not a project folder, or the project's manifest can't be read.
- `400` (`BAD_REQUEST`) on invalid JSON body or a `workspace_path` that is not one path; `422` (`CONFIG_ERROR`) on backend config error; `422` (`AGENT_BUILD_ERROR`) when the instruction build fails before deployment.

## Behaviors

### Scanner

- Reads `root_workspace_folders` from `DuetConfig/settings.json` in declared order (Host renamed the key from `root_context_folders` in settings schema v3; Backend reads only the new one).
- Resolves `@aliases` via `{machine}.json` (see /spec/PRODUCT.md → @Alias Resolution).
- Strict reader: never writes manifests; a project is a folder with `context.json` v4 whose `INDEX.md` frontmatter gives `name`. `name`, `icon` and `ticket-code` are read only from that frontmatter, never from `context.json`; `ticket-code` is three uppercase Latin letters, `inherit`, or absent, and is stored in the `ticket_code` column as written. Folders without `context.json` are traversed silently. The ticket shelves `work/`, `backlog/` and `archive/` directly inside a folder with `context.json` are not traversed at all, whatever its `ticket-code`: ticket folders are never projects, and assigning a code must not hide one. Inside a plain folder they are traversed as any other; `version != 4` produces `unrecognized_manifest_version`; a folder with `context.json` whose `INDEX.md` is missing, has no frontmatter or no `name` produces `missing_workspace_name` and is not registered (its subfolders are still scanned). `folder-type: project` is not checked.
- Stores results in `DuetData/data/entities.db` (native sqlite3). The walk builds the registry in an in-memory staging database and, once it completes, swaps it in with `DatabaseManager.replace_all`: one transaction under the connection's lock, with fresh ids from the table's sequence and remapped `parent_id` links. A single read therefore sees the previous registry or the new one, never a half-built one, and a walk that fails leaves the previous registry in place. Every row gets a new id on each swap, so an operation that reads several times — a project, then its chain of parents by id — must not straddle a swap: the public `OrientationService` operations (`get_orientation`, `resolve_paths`, `ticket_action`, `deploy_instructions`) run inside `DatabaseManager.snapshot()`, which pins that thread's reads to a private copy of the registry (SQLite online backup, taken under the lock) and holds no lock while the operation reads files.
- Deterministic order: `readdir` results sorted by name for reproducible scans.
- A configured root must be a readable project, not just an existing directory. Listing failures, unreadable declarations, a listed declaration that disappears before reading, or a disconnected root invalidate the walk. Keep checking other folders to report failures together, then refuse before `replace_all`. An empty initial installation can scan an empty list; an empty list cannot erase an existing registry. Diagnostics for malformed but readable nested declarations and collisions still apply. The CLI checks access before dispatch, but this rule is enforced by the scanner even on startup, a watcher event, or a forced scan.

**`/scan` behavior:**

An incomplete walk returns HTTP 503 (`UNAVAILABLE`), not a successful scan of a subset. It neither publishes the caches nor advances the watcher's frontmatter snapshot. A subsequent GET can return the previous rows with live manifest errors but must not cache such a degraded list.
- **One scan at a time.** Every scan — `POST /scan`, the MCP tool `scan`, the manifest watcher, the initial scan at startup — goes through `EntitiesService.run_scan`, which holds a lock for the whole scan and its cache write. Before DUE067 the initial scan and a `POST /scan` arriving during it ran together on one table, each found the other's rows, and `scan.json` filled with false `name_collision` errors. A call made while a scan runs waits for it, then: if a scan that started after the call has completed, it returns that scan's result, because that scan saw everything the call asked for; otherwise the debounce below applies; otherwise it scans.
- **Debounce:** if last scan completed < 5 seconds ago, returns `{ status: "skipped", reason: "recent_scan", entities_count: 0, errors: [] }`. `run_scan(force=True)`, for a caller that has just changed a declaration, always scans once its turn comes. All scan responses conform to `ScanResult` shape (via `make_scan_result()` factory).
- **Off the event loop.** HTTP, the watcher and startup run the scan through `asyncio.to_thread`, and the MCP tool `scan` through `anyio.to_thread`, so `/health` and other requests are answered while a scan walks cloud drives (typically 1–5 seconds) or waits for the running one.
- **Scan errors** in response: `{path, reason_code, description}`. Codes: `name_collision`, `repo_collision` (one repo name declared with different addresses; the same name with the same address is one shared clone, registered once under its first declarer), `invalid_manifest`, `unrecognized_manifest_version`, `missing_workspace_name` (path: the `INDEX.md`), `invalid_workspace_index` (unreadable or invalid frontmatter, or a `name` that is not a non-empty string: not registered; an `icon` that is not a string: field dropped, workspace kept), `invalid_ticket_code` (field dropped, workspace kept), `ticket_code_collision` (one per code declared by 2+ workspaces; `inherit` is not a code and never collides; all stay registered). Backend never writes manifests; Host owns missing-file creation and version upgrades.
- **Cache.** A completed scan writes `scan.json` and `workspaces.json` into `DuetData/data/` inside `run_scan`, under the scan lock, so every scan path writes them, the MCP tool included (`EntitiesService(db, cache_dir=…)`). `workspaces.json` has a second writer, `GET /workspaces`; both go through `EntitiesService.publish_workspaces`, which reads the registry and writes the file under one publish lock, so an older registry never overwrites a newer one. `GET /workspaces` runs it in a worker thread, because descriptions are read from `INDEX.md` files.
- **Watcher.** `run_scan_with_cache()` in `server.py` runs the scan in a worker thread and then brings the manifest watcher in line with the root project folders, after a completed and after a skipped call alike: a scan of new roots may have completed through another path. `POST /scan`, the watcher, startup and the MCP tool `scan` all go through it; the MCP tool reaches it through `mcp_handler.set_scan_runner`, registered at startup. It is the only place that starts the watcher: startup does not start it again with the roots it read before its scan, which would undo a change of roots made during that scan.

### Manifest Watcher

Watches root project folders for changes to project declarations: `context.json`, and the frontmatter of the `INDEX.md` beside it (`name`, `icon`, `ticket-code`, `description`). On a change — auto-rescan.

**Library:** `watchfiles` (async-native, Rust notify-rs). OS-level events: FSEvents (macOS), inotify (Linux), ReadDirectoryChangesW (Windows).

| Event | Action |
|-------|--------|
| Backend startup | If `root_workspace_folders` non-empty → initial scan + start watcher |
| `context.json` changed | Debounce 10s → `run_scan_with_cache()` |
| A project's `INDEX.md` frontmatter changed | Debounce 10s → `run_scan_with_cache()` |
| `INDEX.md` body changed, or any `INDEX.md` outside a project folder (tickets) | Nothing |
| `POST /scan` completes | If folders changed → restart watcher |
| Backend shutdown | Stop watcher |

**Debounce:** 10s (watchfiles `debounce` parameter). On top of `EntitiesService` 5s debounce (10s > 5s, always passes).

**Filter:** `ManifestFilter` passes only files named `context.json` or `INDEX.md`. For each debounced batch, `needs_rescan` (off the event loop, since it reads files on a cloud drive) decides: a `context.json` change always rescans; an `INDEX.md` change rescans only when its folder has `context.json` (or had one at the last scan) and its raw frontmatter block differs from the one the last completed scan read. The scanner keeps those blocks (`Scanner.index_frontmatters`, real path → block — real, because FSEvents reports paths with symlinks resolved while roots are configured through them), `EntitiesService.index_frontmatters` holds the last completed scan's, and the watcher reads them through the `frontmatters` callable it is given. An `INDEX.md` the last scan could not use (no `name`) has no snapshot, so any change to it rescans.

**Folder tracking:** watcher watches specific folder paths. When `root_workspace_folders` change (add/remove via settings), `maybe_restart()` compares current vs new list and restarts if different.

**Data flow:** declaration changed → watcher → scan → `scan.json` / `workspaces.json` updated → Host file watcher on `DuetData/data/` → UI refresh. No new IPC or endpoints.

Implementation: `watcher.py`.

### JSON Cache Pattern

Backend writes operation results to `DuetData/data/` as JSON files (atomic). Host's file watcher on `DuetData/data/` picks up changes and refreshes wizard state without HTTP polling. Extension does **not** consume these files — it uses HTTP (`GET /workspaces`, `POST /scan`, `POST /deploy-instructions`) directly.

| File | Source | Consumer |
|------|--------|----------|
| `DuetData/data/scan.json` | every completed scan (`EntitiesService.run_scan`) | Host wizard |
| `DuetData/data/workspaces.json` (`{ workspaces: [WorkspaceEntity] }`) | `GET /workspaces` / every completed scan | Host wizard |

Both project lists (`projects.json` and `workspaces.json`) are refreshed together by a completed scan or a GET that can acquire `project-scan.lock` immediately. When the lock is busy the GET reads without publishing. The CLI list never publishes. Each cache file is replaced in one step from a temporary file in the same directory (`fileio.atomic_write`).

### Description Extraction

`read_frontmatter(path)` parses the YAML frontmatter of a Markdown file (the manifest reader uses it for a project's `name`, `icon`, `ticket-code`). `read_workspace_description(folder)` reads only the `description` of the project's `INDEX.md` frontmatter. It returns the nonempty string, normalized to one line, or `None` for missing/invalid metadata. Invalid YAML, unreadable files, and invalid UTF-8 do not break the tree. There is no manifest, heading, body, or README fallback. Both `project_tree` and `GET /projects` (`GET /workspaces`) use this live reader. Repository README handling in orientation is unchanged.

`extract_description()` remains a legacy Markdown utility; project listings no longer call it.

### Database Schema

```sql
CREATE TABLE entities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT,                  -- 'workspace' | 'product_repo' | 'reference_repo'
    name TEXT,                  -- globally unique (see /spec/PRODUCT.md → Invariants)
    icon TEXT,
    drive_path TEXT UNIQUE,
    parent_id INTEGER REFERENCES entities(id),
    git_url TEXT,               -- populated only on product_repo / reference_repo rows
    meta INTEGER DEFAULT 0,     -- 1 = meta project (e.g. @Nexus)
    ticket_code TEXT            -- workspace rows: `ticket-code` as written (code, 'inherit') or NULL
);
CREATE UNIQUE INDEX idx_name ON entities(name);
```

`git_url` is never set on `workspace` rows — the URL lives in the `git_repos` map on disk and on `product_repo` children. The column stays on `product_repo` / `reference_repo` rows as the per-clone URL. `meta` and `ticket_code` are added by `_migrate_add_column` to an older database; rows of the pre-DUE063 type `context` are renamed to `workspace` when the database is opened, and the next scan rewrites everything anyway.

`id` is identity, not ordering — `id ASC` happens to reflect scanner insertion order today, but the API contract for `/workspaces` defines display order explicitly (see Surface → `/workspaces`).

### Config Reading Order

```
pointer.py → ~/.org.ve68.duet
config.py  → DuetConfig/settings.json + {machine}.json
           → DuetData/backend/VERSION
```

**Backend-specific contracts:**
- `config.py` is read-only — never writes config files.
- `aliases.py:resolve_alias()` fails fast on unresolved alias (`AliasNotFoundError`).
- `config.get_version()` raises `ConfigError` if VERSION file not found.

### Lifecycle

**Startup:**

```
1. Read pointer file
2. setup_logging() → RotatingFileHandler
3. Validate config (VERSION, port, settings)
4. db.init()
5. Create services (DI)
6. init_services()
7. Initial scan + start manifest watcher (if root_workspace_folders non-empty)
8. Start uvicorn
```

**Shutdown:**

```
1. Receive SIGTERM/SIGINT or POST /stop
2. Set shutdown_event
3. Stop manifest watcher
4. db.close()
5. Exit
```

**Single-instance contract.** One server per DuetData, for as long as it runs: at start, after the config is validated and before uvicorn, the server takes an operating-system lock on `DuetData/.locks/server.lock` (`instance.py`: `flock` on macOS and Linux; on Windows `msvcrt.locking` on one byte at 1 MiB, so the record before it stays readable) and writes `{"pid": ..., "port": ..., "lock_protocol": 1}` there. A second server of the same DuetData — on another port after the config changed — fails to take it, logs which process holds it, and exits 1. The lock goes with the process however it ends; there is no stale-lock cleanup. The `duet backend` command reads the record when the configured port is closed: a holder on that port is the server starting or stopping, one on another port is reported instead of starting a second. Besides, every changing command holds `DuetData/.locks/backend.lock`, a server counts as ours only when `/duet-data-path` names this DuetData, and port binding refuses a second `uvicorn` on the same port (`EADDRINUSE`). The server's pid comes in `/health`.

### Dependency Injection

```python
# server.py lifespan
db = DatabaseManager()
orientation_service = OrientationService(db)
entities_service = EntitiesService(db)
init_services(orientation_service, entities_service, _start_time)

# Usage (anywhere)
get_orientation_service().get_orientation(path, additional_folders)
```

**Contract:** services initialized once in lifespan. Never create new instances elsewhere.

### Logging

```
DuetData/backend.log  ← RotatingFileHandler
  Max size: 5 MB
  Backups: 1 (backend.log.1)
  Format: YYYY-MM-DD HH:MM:SS [LEVEL] message
```

## Engineering

### Python Environment

Use a separate environment for this component. Install `packages/backend/requirements-dev.txt` there. The root `uv` environment only needs the CLI dependencies and pytest. For `npm run verify`, put the backend environment's Python and Node.js from `.nvmrc` on PATH.

### Testing

```sh
cd packages/backend
python -m pytest
```

**Three systems.** `.github/workflows/backend-test.yml` runs the suite on macOS, Windows and Linux on every push that touches the adapter or the shared package. Tests hold on all three:

- Text is read and written with `encoding="utf-8"`. `python -X warn_default_encoding -m pytest -W error::EncodingWarning` finds a call that leaves it to the system.
- Paths are built and compared as `Path`, not as strings with `/`. A tool answers with the paths of its system; `test_ticket_cases.with_root_placeholder` turns them into the `{root}/a/b` form of `expected.md`.
- File modes are compared through `tests.fixtures.mode_here`: Windows reports only `0444` or `0666`. A test that needs a mode to stop a reader or a writer is skipped there.
- `tests/.gitattributes` keeps test data byte for byte as committed, whatever `core.autocrlf` says.

```
tests/
├── conftest.py          # Centralized fixtures
├── fixtures/
│   ├── entities.py      # EntityFactory
│   └── filesystem.py    # DuetDataBuilder, ManifestBuilder (a project: context.json + INDEX.md), HierarchyBuilder
└── test_*.py
```

| Fixture | Purpose |
|---------|---------|
| `duet_data` | Creates DuetData structure |
| `db` | DatabaseManager with test.db |
| `client` | Async HTTP test client (ASGI) |
| `EntityFactory` | Create Entity objects with defaults |
| `DuetDataBuilder` | Build custom DuetData structure |

**Contracts:**
- All tests use `tmp_path`. Never write to real DuetData.
- A rule the Extension implements too is tested against one shared case file in `/tests/shared/` (the project name rule: `workspace-name-cases.json`), read by the tests of both.
- Tests that start `claude_wrapper.py` give it an environment built from scratch, with `HOME` and `CLAUDE_CONFIG_DIR` inside `tmp_path`.
- Use `EntityFactory` instead of raw `Entity()` construction.

### Running

```bash
python server.py                                          # reads ~/.org.ve68.duet
DUET_POINTER_FILE=/tmp/test-pointer python server.py      # test override
```

Backend has no standalone build — bundled into Host's `extraResources` (see [`host/spec/COMPONENT.md` → Engineering](../../host/spec/COMPONENT.md)).

### File Map

Paths for shared operations below are relative to `src/duet/core/`; server scripts are in `packages/backend/`.

| Concept | File |
|---------|------|
| HTTP endpoints | `server.py` |
| MCP tools | `mcp_handler.py` |
| MCP stdio bridge | `mcp_stdio_bridge.py` |
| Claude wrapper: project name, request claim, session agent, log, launch | `claude_wrapper.py` (`read_workspace_name`, `claim_request`, `serve_request`, `session_agent`, `usable_agent`, `decide`, `open_log`, `log_block`, `restore_lc_ctype`, `launch`) |
| Project folder → project, window ticket, orientation answer | `services/orientation.py` (`resolve_workspace`, `_window_ticket`, `_ticket_folder`, `get_orientation`) |
| Entity listing | `services/entities.py` |
| Hierarchy scan | `scanner.py:_scan_workspace()` |
| Project reader (context.json v4 + INDEX.md frontmatter) | `services/manifest.py:read_manifest()` |
| Navigator: board, ticket code, opening a ticket | `services/navigator.py` |
| Complete walk of all projects, the live chain above one | `scanner.py:find_workspace_folders()`, `workspace_chain()` |
| Deploy skills, prompt and MCP servers | `services/deploy_instructions.py:deploy_instructions()` |
| `@<name>/<rest>` resolution | `services/at_paths.py` (`parse_at_path`, `find_base`, `join_under`, `resolve_at_path`) |
| Agent alpha paths, tickets | `services/resolve_paths.py:resolve_paths()`, `OrientationService.resolve_paths()` |
| Ticket tools | `services/tickets/` (`views.py` read, `writes.py` write, `branches.py` branches and `move_ticket`, `branch_info.py`, `git.py`, `frontmatter.py`, `naming.py`, `model.py` incl. the three project rules), `OrientationService.ticket_action()` |
| Project description, INDEX.md frontmatter | `description.py:read_workspace_description()`, `read_frontmatter()` |
| Declaration watcher | `watcher.py:ManifestWatcher`, `needs_rescan()` |
| Scan serialization + cache | `services/entities.py:EntitiesService.run_scan()`; worker-thread wrapper `server.py:run_scan_with_cache()` |
| Registry swap | `db.py:DatabaseManager.replace_all()`, staging in `scanner.py:Scanner.scan()` |
| Atomic file write | `fileio.py:atomic_write()`; one-step replacement for tab files, `replace_file()` |
| Replacing and deleting read-only files on Windows | `fileio.py:replace_over_read_only()`, `unlink_read_only()`, `rmtree_read_only()` |
| SQLite schema | `db.py:_init_schema()` |
| Config reading | `config.py` |
| Pointer reading | `pointer.py` |
| Alias resolution | `aliases.py` |
| Logging setup | `server.py:setup_logging()` |
