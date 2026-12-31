# Duet Product Spec

Система управления знаниями и делами, построенная на дуэте Человека и ИИ.

> Read this FIRST when entering the monorepo. Component specs reference this file and never duplicate the domain.

Duet is an organizational technology for indie creators: in the age of AI their creative abilities need an organization of work to match. What sets it apart is that it keeps the user's projects (`project folders`) in a **tree with several roots**, not in a flat list. The usual AI environments — Claude and ChatGPT projects, Cursor, Codex, Antigravity — keep a flat list, which works while a person has up to five projects. With fifty projects, each holding its own tickets (tasks, initiatives, routines), a flat list no longer fits in anyone's head, and a tree holds a life far better. Live work runs in multi-root **workspaces** assembled around a ticket or a project window. A session still reads only the entry files that `orientation` or the BB `# Workspace` section names — its meta-project, root project, a desk's tickets project, its own project — not every ancestor in between (see [Orientation](#orientation)).

## Components

```
┌─────────────────────────────────────────────────────────────────┐
│             AI Clients (external, MCP consumers)                │
│  Claude Code · Codex · Antigravity · Claude Desktop             │
│  Posit Assistant (Positron; experimental)                       │
└──────▲────────────────────────────────────────────▲─────────────┘
       │ MCP (HTTP; stdio bridge for Desktop)       │ reads configs
       │                                            │ + merged
       │                                            │ instructions
       │                                            │ (written by Host)
┌──────┴──────────────┐                  ┌──────────┴──────────────┐
│ Backend (Python)    │ ◀── `duet` ──────│ Host (Electron tray)    │
│ HTTP API + MCP      │  deploys, starts │ Wizard, client setup    │
│ Uses duet.core      │                  │ Single writer of every  │
│ Strict reader of    │                  │ config (pointer,        │
│ configs & manifests │                  │ DuetConfig, manifests,  │
└──────▲──────────────┘                  │ AI client files)        │
       │ HTTP                            └─────────────────────────┘
       │
┌──────┴──────────────┐
│ Extension (VS Code) │
│ Tree views, commands│
│ Thin HTTP client    │
└─────────────────────┘
```

| Component | Package | Language | Role | Spec |
|-----------|---------|----------|------|------|
| **Host** | `packages/host` | TypeScript/Electron | Tray app. Writes pointer file. Runs `duet backend` to deploy and start the backend; installs the machine's Claude wrapper. Configures AI clients | [`spec/COMPONENT.md`](../packages/host/spec/COMPONENT.md) |
| **Extension** | `packages/extension` | TypeScript/VS Code | UI (tree views, commands). Thin client over Backend HTTP API; opens workspace windows of projects and of tickets | [`spec/COMPONENT.md`](../packages/extension/spec/COMPONENT.md) |
| **Backend** | `packages/backend` | Python | HTTP and MCP adapters, server lifecycle, and automatic rescans | [`spec/COMPONENT.md`](../packages/backend/spec/COMPONENT.md) |
| **CLI** | `src/duet` | Python | The [command line](#command-line), shared operations and storage, and setup commands for Host, the backend and the extension | [`README.md`](../README.md#installing), [Backend Lifecycle & Version](#backend-lifecycle--version) |

**Platform instructions.** Duet ships its platform introduction (`duet guide intro`) and static handbook chapters (`duet guide`) inside `src/duet/resources/guides/`. Instruction bundles live inside project folders under `<Project>/instructions/<bundle>/`, declaring reusable skill-modules (`modules/<name>/`), Mustache prompt fragments (`parts/<LEVEL>-<name>.md`), and agents (`agents/<Agent>.md`). Every project folder runs `GeneralPurpose`, an additive layer over the client's own coding instructions ending with `# Duet Intro` and `# Current Workspace`; an agent of its own is chosen for a BB thread. A project declares standalone `skills` for the clients and bundle `modules` for the agents of its tickets in `context.json`. Duet builds base agent folders (`DuetData/agents/<Agent>/`) and BB ticket workspace folders (`DuetData/workspaces/bb/<code>/<ticket>/<Agent>/`); see [Deploy Instructions](#deploy-instructions).

## Command line

`duet` runs the Python package in `src/duet`. Both the terminal and the HTTP/MCP adapters call the same operations in `duet.core`. Neither client starts a second interpreter to execute an operation. The command reads the installation pointer (`DUET_POINTER_FILE` or `~/.org.ve68.duet`) but doesn't need a port, a server version, a server environment, or a source checkout. Host still handles initial setup. Use `duet guide commands` for the complete command list and `duet help <group> <action>` for arguments.

| Entry point | Behavior |
|---|---|
| `guide [CHAPTER]` | Offline platform handbook (`intro`, `concepts`, `modules`, `projects`, `tickets`, `paths`, `agents`, `json`, `commands`). Requires neither `DuetData` nor a running server. |
| `orient [TARGET …]` | Live context distiller across any mix of workspace directories, `@Project`, and `TICKET`/`@TICKET` (plus `--folder` / `--ticket`). Walks up from subfolders to an enclosing ticket or project, extracts the ticket from BB tab folders and ticket worktrees, or falls back outside projects to garden root via the configured `$MetaEnterprise` (`"meta": true`). JSON: `{kind, is_error, reading, modules, errors, warnings, text, ...}`. |
| `module list/load/run` | Discover, map, and execute skill-modules directly from active `<Project>/instructions/<bundle>/modules/<module>` sources without `.duet/modules` copies or `.duet/modules.json` index files. `run` expands `@address` and `--opt=@address` arguments (`@@` for a literal `@`) and launches `.py` (`uv`), `.ts` (`deno`), and Godot project folders directly. |
| `project list`, `project scan` | Read the existing registry without updating caches, or walk the configured roots and publish the registry and caches. A missing registry requires an explicit scan. The server still watches project declarations; a one-shot command never starts a watcher. The scan debounce is local to a running process. |
| `ticket list/show/create/edit/move/prepare/add-worktree` | The same [ticket operations](../packages/backend/spec/COMPONENT.md#ticket-tools) used by the extension. JSON: `{text, is_error, tickets}`. The array is for affected tickets, not a structured listing. A desk can inherit its owner's code. On edit, omitting context preserves it, repeated `--additional` replaces it, `--no-additional` stops inheritance, and `--omit-additional` removes the field. |
| `path resolve ADDRESS…` | JSON: `{paths}`, in order including repeats. Each item contains `address` and either `error: {code, message}` or `path, root, exists, nearest, ticket` and optional `branch_lines`. A known root can yield a path that does not exist. `nearest` is null or `{address, path}`; `ticket` is null or `{number, letter, state, owner, archive_month}`. |
| `agent list`, `instructions deploy` | Discover agents or install instructions. A deploy can update many environments; inspect the status, warnings and errors, including skipped symlinks. |
| `shell` | Local integrations: board, code assignment, opening a workspace, workspace folders, canonical paths, tabs, pages, search reports, data path, and stateless turn formatting. For complex requests use `--input FILE` or `--input -` for one UTF-8 object with the [HTTP fields](../packages/backend/spec/COMPONENT.md#focus-tabs). A page save waits for disk; HTTP still acknowledges its in-memory queue. Concurrent saves keep the last position written, not the order of requests. |

**Output.** Text goes to stdout, diagnostics to stderr. With `--json`, stdout contains one UTF-8 object, including on errors. The command reuses HTTP bodies when available. Original response text is preserved in JSON; terminal hints use CLI syntax. Exit 0 includes partial ticket lookups, per-address errors, and scan diagnostics; inspect the results. Exit 1 indicates an operation error (including `is_error: true`), exit 2 invalid invocation. Errors without their own response use `{error, code}`. The setup commands (`backend`, `host`, `vsix`) retain their separate contract. An interrupted write can have taken effect. In particular, check all three shelves of the owner and inspect the candidates before repeating a create.

**Folder access.** Project, ticket, agent, instruction, path, orientation and shell operations check that the process can list DuetData and each root from the installation's settings and read both root declarations. No recursive walk is needed for this check. Unavailable folders are reported together before dispatch (exit 1, `{error, code}` with `--json`). If the pointer or configuration is unreadable, the roots may not be known yet. Help, version, guides, data path, stateless turn formatting and setup commands are independent of the project tree. A successful check does not grant access, guarantee write permissions or guarantee that a drive stays mounted. Even a ticket lookup takes an exclusive lock. Existing lock files can be opened read-only. If the file is missing, Duet needs permission to create it in `DuetData/.locks`; it never continues without the lock.

Scans from every client must also complete the actual walk. An inaccessible root or subtree cannot replace a shared registry or its caches. Recovery means restoring access and scanning again; do not silently reduce the configured root set.

**Concurrent access.** The terminal and server use exclusive OS locks in the local `DuetData/.locks/` directory. Never remove a lock file to unlock it. Its presence doesn't indicate a running operation. The OS releases the lock when the handle closes or the process exits.

| File | Protected operation |
|---|---|
| `tickets.lock` | Read ticket shelves; choose a number and publish the folder; change metadata or a project code. Not held across Git work. |
| `ticket-folder-ART042.lock` (one per number) | Move the ticket folder or update its pages and search reports. |
| `ticket-worktrees.lock` | Change Git worktrees and their ticket records. External Git commands don't take this lock. |
| `workspace-tab-layout.lock` | Read and update the local tab layout. No project drive reads inside it. |
| `instructions-deploy.lock` | Coordinate deployments across processes. Within one process different tabs can still deploy concurrently. |
| `project-scan.lock` | Scan and publish registry caches. Ordinary SQLite reads don't wait for the walk. |

These locks do not coordinate machines or make a folder rename and an INDEX update atomic together. If a process dies between the two, inspect the folder and its frontmatter. No operation replays a previous request automatically. A running server without the file-lock marker blocks CLI writes. Do not start an old server during a write. The lifecycle locks below are separate.

## Domain

### Glossary

| Term | Definition |
|------|------------|
| **Entity** | Node in `entities.db`: `workspace` (project folder row), `product_repo`, or `reference_repo` |
| **Project** | Folder on Drive carrying `context.json` v4 and an `INDEX.md` (`folder-type: project`) whose frontmatter gives its `name`. Generalizes enterprise, business, and business desk. Roles are inferred from declarations, not from a separate enum |
| **Workspace** | The multi-root working environment of an active ticket or project window (`DuetData/workspaces/…` in VS Code; `DuetData/workspaces/bb/<code>/<ticket>/<Agent>/` in BB, shown in a Workspace Tab) |
| **Root project** | Project without a parent, listed in `root_workspace_folders` |
| **Meta project** | The root project with `meta: true`, first in `root_workspace_folders` (e.g. `@Nexus`). Its window also shows the other roots, and agents declared in its bundles are globally visible across all tickets |
| **Manifest** | `context.json` v4 inside a project folder; the project's `name`, `icon` and `ticket-code` live in the frontmatter of its `INDEX.md` |
| **Chain** | Path from a root project down to the current project |
| **Ticket** | Folder `<number>_<Name>` on a shelf (`work/`, `backlog/`, `archive/`) of the project that owns it; `ticket-type` `task`, `initiative` or `routine`. See [Tickets](#tickets) |
| **Owner** | The project on whose shelf a ticket's folder lies |
| **Tickets project** | The project whose tickets a project works on: itself when its `ticket-code` is a code of its own, the nearest ancestor with a code of its own when it is `inherit` (desks and projects without a code in between are skipped) |
| **Desk** | A project with `ticket-code: inherit`: an environment of its own that works on the tickets of its tickets project (DuetDev on the tickets of DuetLab) |
| **`additional-projects`** | Optional ordered array of projects the work on a ticket involves besides its owner. The owner is always part of the context and is never listed. |
| **Instruction bundle** | Folder `<Project>/instructions/<bundle>/` holding `agents/`, `modules/`, `parts/`, and optional `spec/` |
| **Agent** | A compiled persona defined by `<Project>/instructions/<bundle>/agents/<Name>.md`, deployed into `DuetData/agents/<Name>/` and BB workspace environments. Every project folder gets `GeneralPurpose` |
| **Alias** | Key in a project's `git_repos` map — the github repo name (e.g. `Duet`), no `.git` suffix |
| **Product** | A git repo a project declares in `git_repos`, addressed as `@<alias>.git` (worktrees `@<alias>.wt-<ticket>`, future Drive products `.gd`). Described by `spec/PRODUCT.md` in the repo (see [Spec File Naming](#spec-file-naming)) |
| **Component** | A package inside a product, described by its `spec/COMPONENT.md` |

### Projects and Hierarchy

```
root projects, in root_workspace_folders order
├── meta project (position 0, meta: true, e.g. Nexus)
│   └── instructions/<bundle>/  (global agents and skill-modules)
├── root project (parent_id IS NULL, e.g. CyberLab)
│   ├── project (can nest, e.g. DuetLab)
│   │   ├── project with git_repos (products live in repos; Drive children may still nest)
│   │   └── desk (ticket-code: inherit — works on the tickets of its tickets project, the nearest coded ancestor)
│   └── project with git_repos
└── ...
```

The user organizes their life in words of their own — enterprise, business, venture, business desk — generalized in the platform as **projects** (`folder-type: project`). A folder inside a project that has an `INDEX.md` but no `context.json` is not a project and has no entity in the registry: it uses the environment of the project that contains it. Products, instruction bundles, agents, and ticket folders are not projects either.

The MCP tool `project_tree` exposes registered projects and their repository declarations as a flat list linked by `id` and `parent_id` (`type: "project"`), derived from the same registry records as `GET /projects` (compatibility alias `GET /workspaces`) and the `DuetData/data/projects.json` (`workspaces.json`) cache, with `ticket_code` among their fields. It replaces the former MCP tools `workspace_tree`, `business_tree`, and `contexts`. (Internal SQLite / HTTP storage retains legacy schema identifiers such as `entities.type = "workspace"`, `root_workspace_folders`, and internal Python/TS classes `WorkspaceRef` / `WorkspaceEntity` so on-disk configuration and HTTP clients stay binary-compatible without exposing the old noun to agents or users.)

A project is a folder on Drive carrying `context.json` v4 and an `INDEX.md` (`folder-type: project`) that names it. Roles are inferred from its declarations:

| Role | How it's identified |
|------|---------------------|
| meta project | `meta: true` in `context.json`. Exactly one per database whenever `root_workspace_folders` is non-empty |
| root project | `parent_id IS NULL`, listed in `root_workspace_folders` |
| project with git products | `git_repos` present; scanner registers one `product_repo` per alias and still recurses through the project's Drive folder |
| desk | `ticket-code: inherit` in its `INDEX.md` |
| intermediate | none of the above |

The meta project (`@Nexus`) is the operating layer over the other root projects — a container for top-level material that spans every root, including global instruction bundles under `@Nexus/instructions/`. Other root projects hold domain trees; the meta project holds the operating layer over them, and its window shows them all.

Three entity types live in `entities.db`:

| Type | Declaration | Tree? | Notes |
|------|-------------|-------|-------|
| `workspace` (project row) | `context.json` v4 + `INDEX.md` frontmatter | yes | Project folder on Drive (`project_tree` projects `type: "project"` for agents). Carries `ticket_code` (`ticket-code` as written: a code, `inherit`, or null) |
| `product_repo` | — | no | Auto-registered for each alias in a project's `git_repos`. Entity name = `{alias}.git`. Path-resolution helper |
| `reference_repo` | — | no | Read-only clone declared via `reference_repos` |

### Manifests

`context.json` v4 carries the on-disk declaration of a project's environment. Backend is a strict reader — Host owns every migration (v1 → v2 → v3 → v4). `name`, `icon` and `ticket_code` are no longer manifest fields: they live in the project's `INDEX.md` frontmatter as `name`, `icon` and `ticket-code` (see [Project entry point and description](#project-entry-point-and-description)) and are never read from `context.json`. Examples:

```json
{ "version": 4, "git_repos": {"Duet": "git@github.com:owner/duet.git"} }
{ "version": 4,
  "git_repos": {"Duet": "git@github.com:owner/duet.git"},
  "skills": ["@Nexus/instructions/ccf/modules/save"],
  "modules": ["@Nexus/instructions/duet-core/modules/planning"] }
{ "version": 4, "meta": true }
{ "version": 4, "reference_repos": {"cookbook": "https://..."} }
```

| Field | Type | Required? | Meaning |
|-------|------|-----------|---------|
| `version` | int | required | Schema version. `4` for current backend; `version != 4` ignored with `unrecognized_manifest_version` warning |
| `meta` | bool | optional | `true` marks the meta project (see Invariants). Host migrates v1's `root` field |
| `git_repos` | map | optional | `{alias: url}` declaring product clones. When present, scanner registers N `product_repo` children while continuing to recurse through the Drive folder for nested projects. Insertion order preserved. Several projects may declare the same alias with the same URL — one shared clone (see [Repository Naming](#repository-naming)) |
| `reference_repos` | map | optional | `{name: url}` for read-only clones |
| `description` | string | legacy | Accepted by the v4 reader for compatibility, but ignored by project listings. Author descriptions in `INDEX.md` frontmatter |
| `skills` | list | optional | `@`-paths to skill dirs or bundle skill-modules (`modules/<name>`) deployed as standalone skills into `<project>/.claude/skills/` and `<project>/.agents/skills/` (see [Deploy Instructions](#deploy-instructions)) |
| `modules` | list | optional | Full alpha paths `@<Project>/instructions/<bundle>/modules/<name>` of bundle skill-modules the project gives the agents of its tickets' workspaces in BB. Inherited down `ContextTree(<ticket>)` like `skills`, but kept apart: they join the agent's own modules in its catalog and are never installed into the project folder (see [Deploy Instructions](#deploy-instructions)). A project folder declares no agent: it always runs `GeneralPurpose` |
| `agents` | object | optional | The agents the new-thread form offers in the project's tickets, in display order: `{"<Agent>": "subtree" \| "project"}`. `subtree` reaches the tickets of nested projects, `project` only the project's own tickets (as owner or additional project). An agent no project in `ContextTree(<ticket>)` declares is not offered; it can still be started by name. Order on the form: the ticket's own projects (owner and additional) first, then their parents, grandparents and so on, a `meta: true` project last; at equal distance, the more deeply nested project first (a desk before its business), then context order; within a manifest, key order. An agent several projects declare is grouped under the nearest of them, so a project lifts an inherited agent into its own group by listing it (see `GET /agents` in `packages/backend/spec/COMPONENT.md`) |
| `mcp_servers` | object | optional | The project's MCP servers, `{"<name>": {"url": "<address>"}}`, for Claude Code, Codex and Antigravity (see [MCP servers](#mcp-servers-mcp_servers)). Absent or `null` → Duet does not manage the clients' project servers; `{}` → no servers. The reader checks only that the value is an object; the deploy checks the entries |

**Validation rules** (strict reader; implementation `src/duet/core/services/manifest.py:read_manifest`):
- Keys are `snake_case`. A broken or wrongly shaped `context.json` is `invalid_manifest`, another `version` is `unrecognized_manifest_version`; the project is not registered. Retired Duet keys (`agent`, `system_prompt`, `default_agent`, `workspace_type`) are rejected as `invalid_manifest`, with a hint that a project folder always runs `GeneralPurpose` and that modules for the agents of its tickets go in `modules`; unrelated third-party keys are ignored.
- `git_repos` must be a non-empty object when present; alias and URL must be non-empty strings.
- `reference_repos` shares the alias namespace with `git_repos` — within-manifest overlap is rejected as `invalid_manifest`.
- `skills` must be a list of non-empty strings when present (shape only; `@`-path resolution happens at deploy time).
- `modules` must be a list of full alpha paths of the form `@<Project>/instructions/<bundle>/modules/<name>` when present (form only; whether the module exists is checked by the deploy that installs it).
- `INDEX.md` must give the project a `name`: a missing file, no frontmatter or no `name` is `missing_workspace_name` (path: the `INDEX.md`); frontmatter that cannot be read, or a `name` that is not a non-empty string, is `invalid_workspace_index`. Either way the folder is not registered — there is no fallback to the folder name — but its subfolders are still scanned. An `icon` that is not a string is also `invalid_workspace_index`, but only the field is dropped.
- `agents` is **field-level**: a value that is not an object of agent names to `subtree` or `project` is reported as `invalid_agents` and dropped; the project stays registered. Unknown agent names are not checked: they just offer nothing.
- `ticket-code` is **field-level**: a value that is neither three uppercase Latin letters nor `inherit` is reported as `invalid_ticket_code` and dropped, the rest of the project stays valid (a typo must not unregister the project). A code declared as its own by two or more projects is reported as `ticket_code_collision` (`inherit` is not a code and never collides); all stay registered, and ticket paths with that code do not resolve until one project keeps it.
- `folder-type: project` is written by Host and migrations; not checked by the scanner.
- No regex / Windows-reserved-name / URL-leading-`-` guards: manifests are user-written, this is intentional.

The scanner reads both files; its watcher rescans when a `context.json` changes or when the frontmatter of a project's `INDEX.md` changes, not when only its body does.

**`reference_repos`** declares read-only clones. Key = clone name, value = git URL. Cloned to `DuetData/repos/{name}.git`. Entity name includes `.git` suffix (enters global uniqueness space, shared with `git_repos` aliases).

### Project entry point and description

Every folder's entry point is its `INDEX.md`, and a project's is no exception. The file holds the purpose, navigation, local rules, and working memory of the project. Its YAML frontmatter carries `folder-type: project`, the project's `name`, `icon` and `ticket-code`, and a short, explicit `description` that adds meaning beyond the name; the description is not a status or a plan. New manifests do not declare `description`, `memory`, or `instructions`; keep local rules in INDEX or link to their sources from it. The reader no longer models or consumes `instructions` or `memory`; like other unknown keys, they are ignored. Legacy `description` parsing remains, but project descriptions come from INDEX. Duet does not generate project-memory client instruction files. `orientation` (or `# Workspace` in BB) directs agents to INDEX, and the system prompt provides the memory policy.

```yaml
---
folder-type: project
name: DuetDev
icon: 🪑
ticket-code: inherit
description: Software engineering desk for Duet
---
```

| Field | Meaning |
|-------|---------|
| `folder-type` | `project`. Written by Host and the migration; not checked by the scanner |
| `name` | Required. The project's globally unique name, the head of its alpha path (`@DuetDev`). Not the folder name: the folder `!МетаЛаб` is the project `МетаЛаб` |
| `icon` | Optional emoji. The registry defaults to `📁`, or `📦` when the manifest declares `git_repos`; the Extension's intent rows show none when the field is absent |
| `ticket-code` | Whose tickets the project keeps: its own code — three uppercase Latin letters (`DUE`); `inherit` — the tickets of its nearest ancestor with a code of its own (a desk); or absent — no tickets. Codes are added when first needed, not assigned in advance. See [Tickets](#tickets) |
| `description` | Short navigation text, read live |

`project_tree` and `GET /projects` (alias `GET /workspaces`) read `description` live from this frontmatter. A missing, blank, non-string, malformed, or unreadable value produces `null`, not a fallback to the manifest, a Markdown heading, body prose, or README. YAML strings are normalized to one line. Clients may show the project name when the description is absent. No rescan is needed to read an edited description on the next request. `name`, `icon` and `ticket-code` reach the registry through the scan, which the watcher triggers on a frontmatter change; the ticket tools and `resolve_paths` read `ticket-code` live.

Project folders have no README entry or redirect. Product repositories keep README.md and their existing repository-entry behavior. A folder with an `INDEX.md` but no `context.json` does not become a registry entity, whatever its frontmatter says.

### Tickets

A ticket is a folder `<number>_<Name>` (or just `<number>`) on a shelf of the project that owns it: `work/` (in progress), `backlog/` (waiting) or `archive/` (closed, up to three grouping levels: `archive/202611/`). The number is the owner's own `ticket-code` and three characters, where a leading letter types the ticket: `DUE063` a task, `DUEX01` an initiative, `DUEA01` a routine. Ticket folders are not projects: the scanner does not search `work/`, `backlog/` and `archive/` of any project, with a `ticket-code` or without, so a `context.json` inside a ticket — a review's snapshot of a manifest, say — registers nothing and is not reported. Folders of those names inside a plain folder, one that is no project, are searched as any other. The ticket's metadata is the frontmatter of its `INDEX.md`:

```yaml
---
folder-type: ticket
ticket-type: routine               # task | initiative | routine
routine-type: project-curation     # routines only: the class of the routine
additional-projects:               # optional; [] opts out of inheritance
  - "@DuetDev"
---
```

`additional-projects` can name any registered project except the owner, even one without a ticket code. Each adds its entry point and repositories to the ticket's context; none narrows it. Addresses are unique and quoted. A ticket with no `additional-projects` key inherits the nearest ancestor's list, including one in the archive. Its own array replaces the entire list, even when empty. A missing or ambiguous parent, a cycle or an unreadable field leaves the list unknown, not empty. The other fields — `icon`, `description`, `opened`, `closed`, `reopened`, `parent` and the branch fields `git-branch-name`, `git-branch-repos`, `git-parked-branches` — and the rules for numbers and names are the Backend's ticket tools': [backend COMPONENT.md → Ticket tools](../packages/backend/spec/COMPONENT.md#ticket-tools). There is no `business-area`. `routine-type: project-curation` marks a Curator. One without `additional-projects` is the project's own, and the project's open button opens its window instead of the project window; one that lists a desk is that desk's. Of several, the first by number in `work/` counts, else the first in `backlog/` ([extension COMPONENT.md → `duet.openFolder`](../packages/extension/spec/COMPONENT.md#duetopenfolder--open-a-workspace)).

Two rules connect tickets and projects. Backend (`services/tickets/model.py`) and Extension (`core/workspaces.ts`) apply the same ones; the Extension computes them from the registry and from paths, without asking the Backend, because a window labels itself before Backend answers.

| Rule | What it says |
|------|--------------|
| **Tickets project** of a project P | P when its `ticket-code` is a code of its own; for `inherit` (P is a desk), the nearest ancestor by `parent_id` with a code of its own — a desk or a project without a code in between is skipped and is never a tickets project; no such ancestor is a configuration error that names P; no `ticket-code` — P has no tickets |
| **Owner** of a ticket | The project on whose shelf the ticket folder lies: the folder above the nearest `work/`, `backlog/` or `archive/` up its path. Backend finds it by the code of the number |

So a desk lists, creates and works on the tickets of its tickets project: `tickets(project="DuetDev")` lists DuetLab's tickets, and `new_ticket(project="DuetDev")` creates a `DUE` ticket in DuetLab with `additional-projects: ["@DuetDev"]`. With a parent, the ticket inherits instead unless given an explicit list.

**Context and ownership.** Any project or agent can participate in a ticket. That does not move the ticket, grant permission to create branches, or change which tickets appear in the window. `add_worktree` accepts only repositories declared by the owner or a desk inheriting its tickets. An agent is a bundle persona, not a project folder.

### Windows

Duet builds every VS Code workspace window it opens by one of two rules, and the **first folder is always the project** whose deployed agent, standalone skills and working directory a session gets. Wherever the Extension needs "the project of the window" — deploying instructions, the highlight in «Все проекты», the ПРОЕКТ panel, the chat's working directory, `orientation` — it takes the first folder; there is no "meta wins" rule. A folder already in the list is never repeated.

- **The workspace window of a project P** — `DuetData/workspaces/{P}.code-workspace`: P; then its tickets project when that is not P (P is a desk); then the repos of P in `git_repos` order; then, when P is the meta project, the folders of the other root projects in tree order and `DuetData`. The window of DuetDev is «DuetDev, DuetLab, the repos of DuetDev». A project without repos gets a `.code-workspace` file too — the file is where the color of its window lives.
- **The workspace window of a ticket T** — `DuetData/workspaces/{Owner}/{Ticket folder}.code-workspace`: the owner first, the ticket folder second, then the ticket's additional projects in order, the repos with each worktree of T's branch right after its main clone (the worktree of a repo none of them declares after the last repo), and the additional folders of a meta owner. The repos follow the rule of `orientation`: each additional project brings the nearest non-empty `git_repos` up its tree, and a ticket without any takes those of the owner. A ticket of DuetLab without additional projects — «DuetLab, T, repos of DuetLab»; with `"@DuetDev"` — «DuetLab, T, DuetDev, repos of DuetDev». An address that leads nowhere is left out with a warning. A change of `additional-projects` keeps the file's path, color and tabs.

For the Extension (window identity, Корзина, «Рабочая папка», the chat chooser), a window's identity comes from the `.code-workspace` file it was opened by, not from its folders: a window opened by a ticket's file under `DuetData/workspaces/{Owner}/` is that ticket's workspace window, and a window opened by `{P}.code-workspace` is the project window of P whatever folders the user adds to it. `orientation` does not see the file: it takes an explicit `ticket`, or the first ticket folder anywhere in `additional_folders`, whoever owns it, as the ticket of work ([Orientation](#orientation)). So an agent may work on a ticket in a window the Extension treats as a project window. Missing clones are fetched before a window opens. The first folder is the default cwd for terminals and the anchor for file pickers, so the project's Drive folder (and its `INDEX.md`) anchors the session. The former `workspace_config.primary_folder` knob was removed in v4 (its migration drops the field). Builders and window behavior: [extension COMPONENT.md → Workspace Files](../packages/extension/spec/COMPONENT.md#workspace-files).

### Invariants

These rules must hold across the system. Violating any of them means the data is corrupted.

**`root_workspace_folders` is an ordered list — order is load-bearing in two ways.**

1. **Position 0 = meta project (structural invariant).** Exactly one project row in `entities.db` has `meta=1`, and it is the first element of `root_workspace_folders`. The state «list non-empty, no meta» is impossible — neither through Host UI (drag-to-position-0 is the only re-meta mechanism, the crown icon on `DuetPathsPage` is a read-only indicator) nor through direct edits to `settings.json` or `context.json` (Host's startup migration restores the invariant on the next sweep via atomic two-phase commit, see [`host/spec/COMPONENT.md` § Root Workspaces](../packages/host/spec/COMPONENT.md#root-workspaces)).
2. **List order = display order across all UI.** Backend's `/projects` (`/workspaces`) response delivers root projects in this order; Extension's «Все проекты» view preserves it without re-sorting. Non-root siblings are sorted alphabetically by `name`. The user controls display order via drag-to-position in Host's wizard, which writes back to `settings.json` and atomically rewrites both the order and the `meta` flags. Direct edits to `settings.json` are normalized on next Host start.

**Single-writer for config files.** Host is the only writer of `settings.json` and `{machine}.json`. Backend and Extension only read. Adding/removing/reordering root project folders, creating `@alias` mappings — all flows go through Host UI. Extension has no write path to these files; before any root project edit it directs the user to Host.

**Name uniqueness.** Entity names are globally unique. Conflict resolution by priority (lower number = higher priority):

| Type | Priority | Behavior on collision |
|------|----------|----------------------|
| project (`workspace` row in `entities.db`) | 2 | Claims name; existing `reference_repo` gets suffixed |
| product_repo | 3 | Suffixed if collides with a project |
| reference_repo | 5 | Suffixed (`Name (1)`) — lowest priority |

When two projects collide on name (rare), the second-comer gets the `(N)` suffix.

**Manifest ownership.** Backend never writes manifests or a project's `INDEX.md` (except adding a missing `ticket-code` line from the BB navigator). Host owns all manifest upgrades (v1 → v2 → v3 → v4) and the self-heal of empty root project folders; wherever it creates a manifest for a root it first writes the `INDEX.md` frontmatter that names the project (`folder-type: project`, `name`), so a manifest never exists without a name. Backend folders with `version != 4` are silently skipped with an `unrecognized_manifest_version` warning. See [Schema Migration Policy](#schema-migration-policy).

## On-disk Layout

### Pointer File

Path: `~/.org.ve68.duet` — flat JSON file (NOT a directory).

```json
{
  "machine": "mac_work",
  "duetDataPath": "/Users/user/DuetData",
  "duetConfigPath": "/Users/user/GoogleDrive/DuetConfig"
}
```

| Field | Type | Meaning |
|-------|------|---------|
| `machine` | string | Machine ID → maps to `DuetConfig/{machine}.json` |
| `duetDataPath` | string | Absolute path to local cache |
| `duetConfigPath` | string | Absolute path to cloud-synced config |

All 3 fields required. Missing field = not configured. Test overrides: `DUET_POINTER_FILE` (Backend), `DUET_CONFIG_FILE` (Host).

### DuetData

Local cache. Fully recoverable — can be deleted and rebuilt.

```
DuetData/
├── data/
│   ├── entities.db                # Backend's SQLite (native sqlite3)
│   ├── scan.json                  # Last scan result (atomic write)
│   └── workspaces.json            # Workspace registry cache: the payload of GET /workspaces (atomic write)
├── repos/
│   ├── {alias}.git/               # cloned repositories, the main clones: always on `main`
│   └── {alias}.wt-{ticket}/       # worktree of a ticket's branch (`add_worktree` makes it, closing or shelving removes it)
├── agents/
│   └── {Agent}/                   # base deployed folder for each agent (BB project source path, Classic BB cwd)
├── workspaces/
│   ├── {Project}.code-workspace   # VS Code window of a project: the project, its tickets project (for a desk), its repos; the meta project adds the other roots and DuetData
│   ├── {Project}/                 # one folder per project name (uppercase/Cyrillic/project names; never "bb")
│   │   ├── {Ticket folder}.code-workspace   # window of a ticket the project owns, whether it opens there or in a desk (Extension writes, rebuilt on every open by button)
│   │   └── chatLaunches/          # agent chat launches of the windows on this project (folder 700, files 600; see Agent Chat Launch)
│   │       ├── .{id}.tmp          # a request being written (Extension)
│   │       ├── {id}.txt           # a pending request (Extension publishes it)
│   │       ├── _{id}.txt          # a request taken by the wrapper, with its `--- taken` and `result:` lines
│   │       ├── _expired_{id}.txt  # a request the button expired
│   │       ├── wrapper.log        # the wrapper's log: one block per launch, with all arguments and the whole environment
│   │       └── wrapper.log.1      # the previous log, once the log passed 512 KB (at most two files)
│   └── bb/                        # Workspace Tabs of the BB shell (Backend writes)
│       ├── tabs.yaml              # `pinned` and `active`: the tabs on the bar, in order; every other tab is in the Basket. `new-1` in `active` is a New workspace tab, without a ticket yet; `newIntents` has the colors of those
│       ├── tabs.yaml.bad          # an unreadable `tabs.yaml`, set aside for the person to look at
│       └── {code}/{ticket}/       # one workspace tab; the folder never moves, because BB environments and sessions refer to it
│           ├── tab.yaml           # `sectionId` (the BB section), `color`, `paused`
│           └── {agent}/           # the folder an agent's threads of this workspace tab start in (deployed with `# Workspace` section, inherited project skills and `.duet/modules.json`)
├── intents/
│   └── {program}/                 # one folder per editor program: vscode, vscodium, cursor… (`vscode.env.uriScheme`)
│       ├── windows/
│       │   └── {key}-{pid}.json       # window marker: a window Duet opened — key is a ticket number or @{project} (Extension writes)
│       └── active.json            # order of active windows, set by dragging (Extension writes)
├── views/
│   └── work/                      # «Рабочая папка» view (Extension writes)
│       ├── tickets/{owner folder}/{number}.json      # what is expanded in a ticket, per machine
│       └── windows/{program}/{window key}.json       # settings of the view that belong to one window
├── backend/
│   ├── VERSION                    # installed backend version (written by `duet backend deploy`)
│   ├── server.py                  # backend code (deployed by Host)
│   ├── claude_wrapper.py          # logic of the Claude wrapper (deployed by Host); Host copies it into a release in bin/
│   └── requirements.txt
├── bin/                           # the machine's Claude wrapper, installed by Host after every backend deploy it starts (see Agent Chat Launch)
│   ├── claude-wrapper             # the launcher the editors' `claudeCode.claudeProcessWrapper` names: a shell script on macOS and Linux, `claude-wrapper.exe` compiled with the system `csc.exe` on Windows; runs the backend's interpreter `DuetData/.venv/bin/python3` (Windows: `DuetData\.venv\Scripts\python.exe`) with `-I -S` on the release script, or `claude` unchanged when either is missing (on Windows also when the interpreter cannot be started)
│   ├── claude-wrapper.json        # {"protocol": 1, "hostVersion", "release"}: the set the launcher runs
│   └── claude-wrapper-releases/
│       └── {release id}/          # immutable; the id is the first 16 hex chars of the SHA-256 of the script, so a deploy adds a release only when no complete release of that script exists; after a successful install Host removes every release but the current and one previous
│           ├── claude_wrapper.py
│           └── release.json       # {"protocol": 1, "hostVersion"}
├── .venv/                         # Python virtual environment
└── backend.log                    # backend log (RotatingFileHandler)
```

### DuetConfig

Cloud-synced (e.g. Google Drive). Shared across machines via `settings.json`; machine-local values live in `{machine}.json`.

```
DuetConfig/
├── settings.json                  # shared across machines (v3)
└── {machine}.json                 # per-machine config (v2)
```

**`settings.json`** (shared):

```json
{
  "version": 3,
  "user_name": "Human",
  "root_workspace_folders": ["@БАЗА", "@МетаЛаб"]
}
```

| Field | Who reads | Purpose |
|-------|-----------|---------|
| `root_workspace_folders` | Backend | Ordered list of root project folders (`@aliases`; config key retained as v3 `root_workspace_folders`). Order is load-bearing — see Invariants. Named `business_folders` in v1 and `root_context_folders` in v2; Host owns the startup migration, and Backend reads only the v3 name |
| `user_name` | Host, Backend | The person's name, shared across machines; optional in existing settings, defaults to `Human`. Edited in Host's “Duet: пути” after “Машина”; returned by every `orientation` call. Validation: [Orientation → User-name rule](#orientation) |
| `version` | Host | Schema version for Host's startup migration |

**`{machine}.json`** (per-machine, NOT cloud-synced):

```json
{
  "version": 2,
  "port": 19680,
  "@БАЗА": "/Users/.../!БАЗА",
  "@МетаЛаб": "/Users/.../!МетаЛаб"
}
```

| Field | Who reads | Purpose |
|-------|-----------|---------|
| `port` | Extension, Backend | HTTP port for backend |
| `deployChannel`, `devBackendPath` | Host | Host-specific machine settings: which backend Host deploys |
| `@alias` keys | Backend | Machine-specific path resolution (see @Alias Resolution) |

### @Alias Resolution

`root_workspace_folders` entries use `@aliases` resolved via `{machine}.json`:

```
"@БАЗА/subfolder" → split → alias "@БАЗА" + rest "subfolder"
  → lookup in {machine}.json → "/Users/.../!БАЗА"
  → join → "/Users/.../!БАЗА/subfolder"
```

| Input | Output |
|-------|--------|
| `@БАЗА` | `/abs/path/to/БАЗА` |
| `@БАЗА/sub` | `/abs/path/to/БАЗА/sub` |
| `/absolute/path` | `/absolute/path` (unchanged) |

**Contract:** unresolved alias → error (fail fast, not silent fallback). All path comparisons normalize through NFC (macOS NFD vs NTFS NFC).

**Deploy-time `@`-paths share one grammar with the agents' alpha paths, but not the `@DuetData`, `@UserData` and ticket heads.** The `skills`, `modules`, `requires`, and Mustache partial declarations use `@<head>/<rest>` resolved by `src/duet/core/services/at_paths.py`, the same code the `resolve_paths` tool stands on — `<head>` is a **repo dir** under `DuetData/repos` (e.g. `@anthropic-skills.git`) or a **project name** (e.g. `@DuetLab` → that project's Drive folder), drawn from the Backend's internal hierarchy, not from `{machine}.json`. A `.` or `..` segment anywhere in the address is rejected, as is a target that leaves the matched root (a symlink out of it); `@DuetData`, `@UserData` and ticket numbers are not accepted here.

**Agent alpha paths are resolved by the MCP tool `resolve_paths`.** It takes the `@<head>/<rest>` addresses agents write in notes, plans and chat. `<head>` is, in this order: `DuetData`, the machine's Duet data folder (`@DuetData/workspaces/bb`, `@DuetData/agents`) — the address orientation and the `# Workspace` section give agents, checked first so no project can take the name over; `UserData`, the person's home folder (`@UserData/Downloads`), for files that belong to no project, checked next for the same reason; a repo dir under `DuetData/repos` (`@Duet.git`), a project name exactly as registered in the entities DB (`@DuetLab`, `@МетаЛаб` — not the folder name `!МетаЛаб`; no aliases), or a ticket number (`@DUE009`, `@DUEX01`). A ticket resolves through its owner — the one project whose `INDEX.md` frontmatter declares the code as its own `ticket-code` (`inherit` is not a code, so a desk never owns tickets) — to the folder `<number>_*` wherever it lies inside that project's `work/` (active), `backlog/` (waiting) or `archive/` (closed), up to three grouping levels deep (`archive/202609/`, `archive/2026/09/`); so the short form stays valid when the ticket moves. Alpha paths keep their spaces and are always written in backticks. The tool answers in Markdown: the absolute path whenever one can be built (also for a file that does not exist yet, with the nearest existing folder), the ticket's type, number, state and owner project (with the archive month of a closed one), or the reason an address does not resolve and what to do — including the exact `ticket-code: XYZ` line to add to the frontmatter of the right `INDEX.md` when a code is not declared yet. Neither `@DuetData`, `@UserData` nor ticket heads are part of the deploy-time alias space above: `skills` / `modules` declarations do not accept them. Backend detail: [backend COMPONENT.md → Alpha-path resolution](../packages/backend/spec/COMPONENT.md#alpha-path-resolution-resolve_paths). Decisions: DUE009 (`@DUE009/Решения.md`).

### Repository Naming

| Pattern | Meaning |
|---------|---------|
| `{alias}.git` | Main clone of a product (alias from `git_repos` or `reference_repos` name) |
| `{alias}.wt-{ticket number}` | Worktree of a ticket's branch, e.g. `Duet.wt-DUE054`: made by `add_worktree`, removed by `move_ticket` when the ticket is closed or shelved; its alpha path is `@Duet.wt-DUE054`. `@{alias}.git` always means the main clone. Backend detail: [backend COMPONENT.md → Ticket branches](../packages/backend/spec/COMPONENT.md#ticket-branches) |

Aliases from `git_repos` live in a global `{alias}.git` namespace shared with `reference_repos`. Manifest validation rejects within-manifest overlap.

**The identity of a clone on disk is its name.** The name `X` in `git_repos` or `reference_repos` means the folder `DuetData/repos/X.git`, and nothing else identifies it:

- **One name, one address, several manifests** — one shared clone. A project may work on the products of other projects, so several projects declaring the same repo is normal work: the scanner registers the repo once and reports nothing. Addresses are compared ignoring a trailing `/` and `.git`.
- **One name, different addresses** — a real conflict over one clone folder: `repo_collision` scan error.
- **One address under different names** — separate, independent clones. There is no canonical name per address.

**Manifest alias vs. Duet-ontology slug.** The key in `git_repos` (e.g. `"Duet"`) is the **github repo name** — short, user-facing, no `.git`. Everywhere this product surfaces inside Duet — the clone folder (`DuetData/repos/Duet.git/`), `product_repo.name` in DB, the alpha path and the orientation line (`` `@Duet.git` ``) — uses the derived slug `{alias}.git`. The `.git` suffix is added by backend during derivation; it is **not** stored in the manifest.

## Cross-Component Contracts

### Backend Lifecycle & Version

```
duet backend deploy  → copies the backend into DuetData/backend/, sets up DuetData/.venv,
                       writes DuetData/backend/VERSION, starts the server, checks /health
Backend              → reads VERSION once when it starts; /health returns that version and its pid
duet backend status  → installed VERSION vs the running version: running | restart_needed | stopped | not_installed
```

- **The `duet` command** (`src/duet/backend.py`) is the one owner of the backend's lifecycle: `status`, `start`, `stop`, `restart`, `deploy`. People, agents and Host all go through it; Host has no implementation of its own.
- A started backend belongs to no caller: it runs as a process of its own and keeps running when the command or Host exits, until `duet backend stop`. It logs to `DuetData/backend.log`; its own stdout and stderr, which hold what it says before its log is set up, go to `DuetData/backend-console.log`, rewritten at each start.
- Commands that change the backend take turns: each holds `DuetData/.locks/backend.lock` from its first look at the server to the status it reports. A server counts as this installation's only when `/duet-data-path` names this DuetData.
- One server per DuetData: the server holds `DuetData/.locks/server.lock` while it runs, with its pid, port, and `lock_protocol: 1` in the file, so a second one — on another port after the config changed — refuses to start, and the command names where the first one runs instead of starting another.
- `stop` asks with `POST /stop` and succeeds only once the port is closed and the process the server reported has exited. It never ends a process itself; a server that doesn't exit is an error.
- `deploy` prepares the new tree beside the installed one, installs its packages, writes VERSION only then, starts it and checks the status it ends with; any failure in that step sets the new tree aside and puts the previous one back — started again only if it was running — or leaves nothing installed when there was none. A deploy either puts its version into service or leaves things as they were, apart from the shared `.venv`, which is not rolled back.
- `VERSION` is `<duet version>+<commit>[.dirty].<deploy time to the microsecond>` (no commit for a source outside Git), taken under the lock and never equal to the installed one. A running version other than the installed one means a restart is needed.
- Host auto-starts the backend on startup (when ready + deployed) through `duet backend start` and doesn't stop it on quit.
- **Extension** checks `/health` once on activation (no polling). Port read from `DuetConfig/{machine}.json` (default 19680).

### Orientation

The MCP tool `orientation` describes the window a session was opened in and returns English Markdown. It serves sessions whose prompt is shared by windows of any ticket, as in VS Code. An agent started in a BB intent doesn't call it: the deploy has already written the context of the focus ticket into its prompt.

<a id="intent-tab-section"></a>**The Current Workspace section and `duet orient`.** Every deployed agent prompt ends with `# Current Workspace` naming its environment and directing the session to call `duet orient` at session start and after compaction:
- In a BB ticket workspace (`DuetData/workspaces/bb/<code>/<ticket>/<Agent>/`), `# Current Workspace` names `@<ticket>`, directs the agent to run `duet orient '@<ticket>'`, and appends `## Your folder` prohibiting `update_environment_directory`.
- In a base BB agent folder (`DuetData/agents/<Agent>/`), `# Current Workspace` directs the agent to run `duet orient` without asking for a ticket first, and appends `## Your folder`.
- In a project folder (`GeneralPurpose`), `# Duet Intro` (`duet guide intro`) precedes `# Current Workspace`, which directs the agent to run `duet orient` passing all workspace directories of the window in order (plus any ticket number the person named).

`duet orient` computes live orientation on demand — combining the owner's ancestry with `additional-projects`, active project `modules`, product and reference repositories, branches/worktrees, diagnostics, and the ordered `Startup reading` list — so system prompts never bake expiring absolute paths. (The legacy MCP `orientation` tool remains available on `OrientationService.get_orientation` for existing MCP consumers.)

**Window.** `orientation(path, additional_folders, key, interpretation, ticket)`: `path` is the first folder of the window — the session's working directory — and `additional_folders` the window's other folders as the client lists them, in that order; the agent passes them as they are and leaves the analysis to Duet. `key`, `interpretation` and `ticket` are optional (see Calibration and the ticket of the window below). The answer is Markdown in English with absolute paths. It gives only the base — the user’s name, the paths of this machine and the entry points to read; what a project is for is written in those entry points.

Every answer starts with ``**User:** `<name>` `` (for example ``**User:** `Human` ``). The name comes from shared `settings.json.user_name`, read on every call without restarting Backend; an absent field defaults to `Human`. A configured value that violates the user-name rule fails with a configuration error rather than silently replacing the person. This additive optional field does not require a schema-version migration.

**User-name rule** — one rule, applied by Host on save (`core/config.ts`, `normalizeUserName`) and by Backend on read (`config.py`, `normalize_user_name`), in this order: (1) trim only U+0009–U+000D and U+0020 at both ends — not `trim()`/`strip()`, which disagree on U+0085, U+001C and U+FEFF; (2) 1–100 Unicode code points; (3) no code point of general category Cc, Cf, Zl or Zp (control and invisible characters, line and paragraph separators); (4) no backtick and no `<!-- message-roll:` (the roll record marker); (5) not the placeholder `User`. Inner spaces and non-Latin letters are fine (`Андрей Латышев`); U+00A0 is neither trimmed nor forbidden. Both implementations are pinned by the same example table in their tests.

Where the window's first folder lies decides the rest of the answer.

**At a registered project folder.** The first folder must be the project itself. A ticket folder or any other subfolder does not select its enclosing project. An ordinary project:

```
**User:** `Andrei`

**Paths:**
* `@DuetData` (path to DuetData): `/Users/me/DuetData`
* `@МетаЛаб` (root project folder): `/Users/me/Drive/!МетаЛаб`
* `@DuetLab` (active project folder — this session's system prompt and skills are deployed here): `/Users/me/Drive/!МетаЛаб/DuetLab`
* `@Duet.git` (git-repo): `/Users/me/DuetData/repos/Duet.git`
* `@cookbook.git` (reference repo, read-only): `/Users/me/DuetData/repos/cookbook.git`

**Ticket code:** `DUE`

**Next immediate steps:**
* Read root project entry point: `/Users/me/Drive/!МетаЛаб/INDEX.md`
* Read project entry point: `/Users/me/Drive/!МетаЛаб/DuetLab/INDEX.md`
```

A desk (`ticket-code: inherit`) is also told where its tickets live:

```
**User:** `Andrei`

**Paths:**
* `@DuetData` (path to DuetData): `/Users/me/DuetData`
* `@МетаЛаб` (root project folder): `/Users/me/Drive/!МетаЛаб`
* `@DuetLab` (tickets project — the tickets this project works on live here): `/Users/me/Drive/!МетаЛаб/DuetLab`
* `@DuetDev` (active project folder — this session's system prompt and skills are deployed here): `/Users/me/Drive/!МетаЛаб/DuetLab/DuetDev`
* `@Duet.git` (git-repo): `/Users/me/DuetData/repos/Duet.git`

**Ticket code:** `DUE`, inherited from `@DuetLab`: this project works on its tickets

**Next immediate steps:**
* Read root project entry point: `/Users/me/Drive/!МетаЛаб/INDEX.md`
* Read tickets project entry point: `/Users/me/Drive/!МетаЛаб/DuetLab/INDEX.md`
* Read project entry point: `/Users/me/Drive/!МетаЛаб/DuetLab/DuetDev/INDEX.md`
```

- The answer names, and asks to read the entry points of, in this order: the root project (`root project folder`, step `Read root project entry point`); for a desk, its tickets project (`tickets project — the tickets this project works on live here`, step `Read tickets project entry point`); and the active project (`active project folder — this session's system prompt and skills are deployed here`, step `Read project entry point`). The ticket owner is added when it is not already listed, then the ticket's additional projects (step `Read additional project entry point`), whose repos follow the project's own. A root project that is itself active is labelled `active root project folder — this session's system prompt and skills are deployed here`, with the single step `Read root project entry point`. A project that fills two roles is listed once with both labels joined by `; ` — a desk whose tickets project is the root gets `(root project folder; tickets project — …)` and no separate tickets project step.
- Other intermediate ancestors are never named nor read — neither the ones between the root and the project nor a desk or code-less project between a desk and its tickets project: the entry points carry what they say.
- Repos are the active project's `git_repos`, then its `reference_repos`, in manifest order, at the expected clone path whether or not the clone exists yet.
- A project's entry point is `INDEX.md`; README is never a project fallback.
- `Ticket code` is given so the agent can call the ticket tools (`tickets(code="DUE")`): the project's own `ticket-code`; for a desk, the code of its tickets project with the `inherited from` wording above; for `inherit` with no ancestor that has a code of its own, `` **Ticket code:** Error: this project has `ticket-code: inherit`, but no project above it has a ticket code of its own, so it has no tickets. Ask the user to fix the `ticket-code` in its `INDEX.md`. `` A project without `ticket-code` has no such line. The tools themselves are not named here: they come with the MCP connection.
- **The meta root project** (`meta: true`) — the session is opened in its own folder — gets one more section between the code line and the steps, because it manages the other roots. One line per other root project, in `root_workspace_folders` order; the entry point is named by file name only and is not a step. A project under the meta project is not meta and gets no such section.

```
**Other root projects** (this root project is meta: it manages the others):
* `@МетаЛаб`: `/Users/me/Drive/!МетаЛаб` — entry point `INDEX.md`
* `@СЕМЬЯ`: `/Users/me/Drive/!СЕМЬЯ` — no entry point
```

**The ticket of the window.** `additional_folders` are walked in order, and the first ticket folder among them is the window's ticket; folders before it that are no ticket folders (repos, worktrees) are skipped, and none after it is read. A folder names a ticket when its name parses as a ticket number (`DUE063` or `DUE063_*`), it lies on a `work/`, `backlog/` or `archive/` shelf (up to three grouping levels, `archive/202611/…`) of a registered project, and the number's code is that project's own `ticket-code`.

**Any ticket in any project.** In a project window the ticket is the ticket of work whoever owns it: a `DUE` ticket in another project window, or a ticket of another root in the meta project, gets its ticket section and its entry-point step like a ticket of the window's own tickets project. When the owner is not already among the listed folders, it gets a path line `(ticket owner project — the ticket of work lives here)` and a step "Read ticket owner project entry point" before the ticket's, because the owner's entry point holds the rules for its tickets. A first folder that is no project folder — a repo, a ticket's worktree, outside Duet — allows no ticket of work, whichever way the ticket is passed; the answer ends with one line, ``Ticket `@DUE063` is no ticket of work here, because this folder is no project folder: open a project to work on it (its owner project is `@DuetLab`); `tickets(number="DUE063")` gives its card.``

An explicit `ticket` wins over the window's; when both are given and differ, one line before the ticket section says so: ``**Note:** the window's ticket folder is `@DUE062`, but `ticket` names `DUE063`; this answer is about `DUE063`.``

With a ticket, the steps end with `Read ticket entry point`, and a ticket section follows the answer, before calibration. In the window of DuetDev with `DUE063` second, the desk answer above becomes:

```
…
* Read project entry point: `/Users/me/Drive/!МетаЛаб/DuetLab/DuetDev/INDEX.md`
* Read ticket entry point: `/Users/me/Drive/!МетаЛаб/DuetLab/work/DUE063_DeskWorkspace/INDEX.md`

**Ticket:** `@DUE063` DeskWorkspace — task, in work. Owner project: DuetLab.

**Additional projects:** `@DuetDev`.

**Folder:** `/Users/me/Drive/!МетаЛаб/DuetLab/work/DUE063_DeskWorkspace`

**Branch:** `DUE063_DeskWorkspace`
* `Duet`: `@Duet.wt-DUE063` — `/Users/me/DuetData/repos/Duet.wt-DUE063`
```

- The owner DuetLab is already named as the desk's tickets project; in a ticket window of the owner itself it is the active project.
- The state reads `in work`, `in backlog` or `closed (archived)`. The additional projects, their source if inherited, and any diagnostics follow when there are any.
- The section ends with the branch block (backend COMPONENT.md → [Ticket branches](../packages/backend/spec/COMPONENT.md#ticket-branches)) or with ``No branch: work on this ticket goes to `main` in the main clones (`@<repo>.git`).`` A ticket that can't be found gives `**Ticket:** Error: …` in that section; the rest of the answer stays.

**Inside `DuetData/repos`.** The repo and the projects that declare it. A repo never chooses a project, because several may declare it.

```
**User:** `Andrei`

Not a project folder: this path is inside a git-repo.

**Paths:**
* `@DuetData` (path to DuetData): `/Users/me/DuetData`
* `@Duet.git` (git-repo): `/Users/me/DuetData/repos/Duet.git`

**Declared by:**
* `@DuetLab` (project folder): `/Users/me/Drive/!МетаЛаб/DuetLab`
* `@Reader` (project folder, read-only reference): `/Users/me/Drive/!МетаЛаб/Reader`

**Next immediate steps:**
* Read git-repo entry point: `/Users/me/DuetData/repos/Duet.git/README.md`
```

`Declared by` reads `no project declares this repo` when none does; the step is omitted when the repo has no `README.md`.

**Inside the worktree of a ticket** (`DuetData/repos/Duet.wt-DUE054`). The same answer, opened by `Not a project folder: this path is inside the worktree of a ticket.`, with the worktree as its own line, `` `@Duet.wt-DUE054` (worktree of ticket `@DUE054`) ``, the main clone beside it as `` `@Duet.git` (git-repo, the main clone on `main`) ``, and the worktree's `README.md` to read.

**Inside a root project folder that has no registered project** (the root has no valid manifest, or the first scan has not finished). ``Not a project folder: this path is inside a root project folder, but no project is registered for it. Run `scan` and call `orientation` again.``

**Anywhere else.** `Not a project folder: this path is outside Duet.`

**Calibration.** The prompt of a project folder's agent may ask its sessions to send their own reading of it with the `orientation` call, as two optional arguments: `key`, a value the prompt names, and `interpretation`, the session's reading in its own words. The common reading lives beside the agent's source, in `<agent stem>-calibration.md` next to `<Project>/instructions/<bundle>/agents/<Agent>.md`: frontmatter `key`, and the body, the common reading in Markdown. It is read from the source on every call, so editing it needs no deploy. Every project folder runs `GeneralPurpose`, so the calibration file of a project window is the one beside `GeneralPurpose`'s source.

- No `interpretation` and no `key` (or blank ones): the answer is exactly the one above.
- An `interpretation` is echoed at the end of every answer, under `**Your interpretation, as sent:**` as a quote, so the user can read it: tool arguments are not shown in the chat, the result is.
- The common reading follows, under `**The common interpretation:**`, only when the `key` matches the calibration's, compared without regard to case, surrounding spaces or Unicode form, and an `interpretation` was sent. A matching key with no interpretation gets one line asking for it; a key that does not match changes nothing, so it gives no sign that a key exists.
- Duet does not judge the reading: it compares the key and returns the prepared text. A `path` that is not a project folder, a prompt without a calibration file, or a file without a `key` or a body gives no common reading.

[Deploy Instructions](#deploy-instructions) picks the project by the same folder → project rule, applied to the first folder. The exact texts are pinned by `packages/backend/tests/test_orientation.py`; backend internals: [`packages/backend/spec/COMPONENT.md` → Orientation](../packages/backend/spec/COMPONENT.md#orientation).

### Deploy Instructions

Instructions are authored in **instruction bundles** inside project folders (`<Project>/instructions/<bundle>/`) and materialized by Duet into three deployment targets:
1. **Project folder** (`@<Project>` or absolute path): installs `GeneralPurpose` (additive, over the client's own coding instructions, ending with `# Duet Intro` and `# Current Workspace`), withdraws any legacy `<project>/.duet/modules/` copies, and installs the standalone `skills` and `mcp_servers` declared in `<Project>/context.json`. Modules in `GeneralPurpose`'s catalog are resolved in place via `duet module`. Deployed lazily when a project window opens or explicitly via `duet instructions deploy '@<Project>'`.
2. **Base agent folder** (`DuetData/agents/<AgentName>/`): the compiled agent (`<AgentName>.md`) ending with `# Current Workspace` (`base_section`), reading its own modules in place via `duet module`, with no workspace-specific skills (`skills=[]`). Used as the `BB Project` source directory and for Classic BB threads. Triggered via `duet instructions deploy <AgentName>`, which also updates any deployed folder of `<AgentName>` in active BB Workspace Tabs on the bar.
3. **BB Workspace Tab agent folder** (`DuetData/workspaces/bb/<code>/<ticket>/<AgentName>/`): the compiled agent ending with `# Current Workspace` for `<ticket>`; its own skill-modules plus the project `modules` inherited down `ContextTree(<ticket>)` in its catalog; and the standalone `skills` and `mcp_servers` inherited down the same tree. Triggered before spawning a thread (`POST /deploy-instructions` or `duet instructions deploy <AgentName> --ticket <TICKET>`).

**An instruction bundle** (`duet instructions deploy '@<Project>/instructions/<bundle>'`) is not a target of its own: Duet checks the bundle’s modules and builds every affected agent and standalone skill before writing anything, then refreshes the base folders of those agents and their folders in active tabs, the agents in active tabs whose projects give them an affected standalone skill or module, and the already-deployed project folders whose own `skills` use the bundle or whose `GeneralPurpose` depends on the bundle. It never adds `GeneralPurpose` to a folder Duet has not deployed into before.

| Component | Source | Target | Behavior |
|-----------|--------|--------|----------|
| Standalone skills | `context.json` `skills` (list of `@`-paths to skill dirs with `SKILL.md` or bundle `modules/<name>` with `main.md`) | `<target>/.claude/skills/<name>/` + `<target>/.agents/skills/<name>/` | Duet-managed in both targets (with transitive `requires` closure): deploy the declared/inherited set, prune the rest into `.pruned/<name>`. Bundle modules (`main.md`) are rendered into `SKILL.md` (`name`, `description` from `description` or `read_when`, `{{{duet.module_dir}}}` = `.agents/skills/<name>`, `{{{duet.modules_root}}}` = `.agents/skills`), copying `references/`, `scripts/`, `assets/` alongside it while excluding `parts/`, `spec/`, `tests/`, `evals/`, and dev caches. Deployed files are read-only (`0444`, or `0555` when executable) and carry the `AUTO-GENERATED by Duet` banner |
| Agent | `<Project>/instructions/<bundle>/agents/<Name>.md` (referenced by `<Name>`; `GeneralPurpose` in every project folder) | Client prompt artifacts (`.claude/`, `.codex/`, `.agents/`) with `# Current Workspace` (and `# Duet Intro` in project folders); no `.duet/modules/` or `.duet/modules.json` | Compiles the agent's Mustache prompt (`{{{duet.catalog}}}`, `{{> @Project/instructions/bundle/parts/LEVEL-name.md}}`), checks `modules` and their transitive `requires` in place for `duet module load` / `duet module run`, withdraws any legacy `.duet/modules/` or `.duet/modules.json`, and installs client prompt artifacts in either replacement mode (`keep_coding_instructions: false`, default) or additive mode (`keep_coding_instructions: true`). Installing one agent over another withdraws the other's prompt files and restores any pre-Duet user settings recorded in `.duet/prompt-state.json` |
| Project modules | `context.json` `modules` of the projects in `ContextTree(<ticket>)` (full alpha paths of bundle skill-modules) | BB Workspace Tab agent folders only, beside the agent's own modules | Collect every source in the tree, including inherited modules; a different bundle's module never shadows one with the same local name. A repeated source is included once. The agent's own and inherited modules share one catalog. Never installed into a project folder or a base agent folder. |
| MCP servers | `context.json` `mcp_servers` (object) | Claude Code: `<target>/.mcp.json`. Codex: `[mcp_servers.<name>]` in `<target>/.codex/config.toml`. Antigravity: `<target>/.agents/mcp_config.json` | Exactly the declared set in every client; details in [MCP servers](#mcp-servers-mcp_servers) below. Absent key → no-op; present (even `{}`) → manage |

**The deploy never follows a symlink in the target folder.** Nothing is written, replaced, moved, pruned or deleted at a path that is a symlink or passes through one — a skills or modules target, a deployed skill/module or anything inside it, a `.pruned` backup, a prompt file and its `.bak`, `.duet/prompt-state.json`, `.claude/settings.json`, `.codex/config.toml`, `.mcp.json`, `.agents/mcp_config.json`, and the directories on the way to them. A directory that holds a symlink is neither removed nor moved, so a skill holding one is not pruned to `.pruned` and is not replaced by a file of the same name, and every temporary file is created under a fresh name rather than at a fixed path that could already be a link. A symlink there can lead out of the project folder, for example into another project whose generated files carry the same banner, and replacing or deleting the link would destroy something the user made. Each such symlink is left as it is and reported once in the response's `errors`; the rest of the deploy goes on, except that a client's key is not pointed at a prompt file the deploy could not write: the key stays as it was. Only the paths the deploy works on are checked, not the whole folder, and a symlink among the agents in `.claude/agents/`, a folder of the user's, is skipped without a report.

Project rules are read from `INDEX.md` after `orientation`; they are not copied into client instruction files. `@`-paths resolve over repos ∪ project folders — see [@Alias Resolution](#alias-resolution). Implementation: `src/duet/core/services/deploy_instructions.py`, `services/at_paths.py`. The deploy neither writes nor removes user instruction files such as `CLAUDE.md` or `AGENTS.md`.

#### Instruction bundles and agents

Instruction sources live inside any registered project under `<Project>/instructions/<bundle>/`:
- `agents/<AgentName>.md`: one agent per file. Agent names are globally unique across all projects (`duplicate_agent` fails compilation). Where an agent is defined does not decide where UI pickers offer it: the `agents` of the projects in `ContextTree(<ticket>)` do (see the manifest table; `GET /agents?ticket=<TICKET>`). `visible: false` in the agent's file still hides internal/probe agents from UI pickers without blocking explicit CLI/manifest use.
- `modules/<module-name>/`: self-contained skill-module folder with `main.md` (`read_when`, optional `description`, `commands`, `requires`) or raw `SKILL.md`, and optional `references/`, `scripts/`, `assets/`, `spec/`. In a project folder modules install into `<target>/.duet/modules/<module-name>/SKILL.md`; in BB they are [read in place](#shared-skill-modules-in-bb). `{{{duet.catalog}}}` renders the Markdown `## Modules and commands` and `### Commands` tables directly into the system prompt (`!help` and `!памятка` are two names of one built-in command, a short card of what to bring the agent, its commands and where the work stands; an agent or module command that declares either name replaces it under both, and two owners are a duplicate command). In a project folder or standalone skill build, `{{{duet.module_dir}}}` in `main.md` expands to `.duet/modules/<module-name>` or `.agents/skills/<module-name>` respectively, and `{{{duet.modules_root}}}` to the containing directory.
- `parts/<LEVEL>-<name>.md`: reusable Mustache prompt fragments included via `{{> @Project/instructions/bundle/parts/LEVEL-name.md}}`. Every fragment under a `parts/` directory must start with `H2-`, `H3-`, `H4-`, or `TXT-` matching its top-level Markdown heading (or headless prose for `TXT-`).

Provider-specific conditional blocks are rendered per client (`duet.provider.{claude,codex,antigravity}`, also aliased at top-level `provider.{claude,codex,antigravity}`), and Mustache HTML escaping is disabled so Markdown characters (`'`, `"`, `&`, `<`, `>`) pass through untouched.

#### Shared skill-modules (`duet module`)

All agent deployments — project folders, Classic BB base folders, and BB Workspace Tabs — read skill-modules directly from their source folders on the machine running the session via `duet module`. A Workspace Tab adds project `modules` from the ticket's project tree (`duet orient` also reports live `Project modules:` so changes to `additional-projects` are discoverable without redeploying). Standalone client `skills` continue to deploy into `.claude/skills/` and `.agents/skills/`.

- **Identity.** A bundle name is unique across the installation, independently of project and agent names (NFC, case-insensitive). Check all agent definitions and libraries imported by agents or project manifests, including transitive imports, before deployment. A library can also be checked as an explicit deployment target. An unreferenced snapshot without agents is not part of the installation. Local module names may repeat across bundles.
- **Live resolution.** `duet module list`, `duet module load <bundle>:<module>`, and `duet module run <bundle>:<module> <script> -- [args...]` resolve `<bundle>:<module>` directly from installed bundles in the project registry — neither `<project>/.duet/modules/` copies nor `<environment>/.duet/modules.json` index files are written, and any legacy copies are withdrawn on deploy.
- **Reading.** The prompt lists full names and when to read them. `duet module load <bundle>:<module>` returns a file map, not the instructions. Read the entire entry file (`main.md` or `SKILL.md`) in order; use the listed paths, byte sizes and line counts to plan reads. Follow the entry's directions for references and assets. The entry is read as written, not rendered per provider. Changes to content are visible on the next read. Changes to declarations, dependencies, triggers or commands require rebuilding the catalog; a running conversation retains its previous prompt.
- **Scripts.** `duet module run <bundle>:<module> <file.py|file.ts|godot-dir> -- [args...]` runs directly in the caller's shell without RPC size or timeout caps. The map advertises runnable commands (`if __name__ == "__main__":` / `# /// script` for `.py`, `// deno run ...` permissions on line 1 for `.ts`, `project.godot` for Godot folders), not helper libraries. Whole `@address` and `--opt=@address` arguments are resolved before launch (`@@` escapes a literal leading `@`). A failed lookup stops the launch.
- **Errors.** Commands reject short names, paths, and symlinks rather than guessing. If two modules or the agent and a module claim the same chat command or alias in one catalog, the build fails before installation and reports both sources.

#### Agent client installation (`keep_coding_instructions`)

Each agent frontmatter sets `keep_coding_instructions: false` (default, **replacement mode** for full persona agents) or `keep_coding_instructions: true` (**additive mode** for general-purpose overlays such as `GeneralPurpose`):

- **Replacement mode (`keep_coding_instructions: false`)**:
  - **Claude Code**: `.claude/agents/<Name>.md` (`0444`) + `"agent": "<Name>"` in `.claude/settings.json`, with `mcp__bb-bridge__update_environment_directory` merged into `disallowedTools`.
  - **Codex**: `.codex/duet-instructions.md` (`0444`, frontmatter stripped) + `model_instructions_file = "duet-instructions.md"` in `.codex/config.toml` (plus `project_doc_fallback_filenames = []` when nested inside a git repo whose ancestor project configures additive fallback filenames).
  - **Antigravity**: `.agents/agents/<Name>/agent.md` (`0444`) with `excludeDefaultComponents: true`.
- **Additive mode (`keep_coding_instructions: true`)**:
  - **Claude Code**: `.claude/output-styles/<Name>.md` (`0444`, frontmatter `name`, `description`, `keep-coding-instructions: true`) + `"outputStyle": "<Name>"` and `permissions.deny` containing `"mcp__bb-bridge__update_environment_directory"` in `.claude/settings.json`.
  - **Codex**: `.duet-instructions.md` (`0444`, or `.duet-instructions-<hash8>.md` when the project is nested inside an ancestor `.git` repository so ancestor and child fallback files never load twice) at the target root + `project_doc_fallback_filenames` and `project_doc_max_bytes = 131072` in `.codex/config.toml`. When the target folder also has a user-authored `AGENTS.md`, Duet leaves `AGENTS.md` untouched and writes `AGENTS.override.md` (`0444`, combining Duet's additive instructions with a snapshot of `AGENTS.md`, refreshed on each deploy). A hand-written `AGENTS.override.md` is never overwritten and produces a deploy warning. (Note: if an ancestor directory inside the same `.git` repository has a user `AGENTS.md` and therefore a Duet-generated `AGENTS.override.md`, Codex loads `AGENTS.override.md` along its git-root walk regardless of child fallback settings; Duet emits an explicit deploy warning when a nested project lies under such an ancestor.)
  - **Antigravity**: `.agents/agents/<Name>/agent.md` (`0444`) with `excludeDefaultComponents: false`.

Switching modes, or installing one agent over another (as `GeneralPurpose` replaces an agent a retired `agent` key once installed in a project folder), cleans up Duet's keys and generated files while restoring any displaced pre-Duet user settings (`outputStyle`, `permissions.deny`, `project_doc_fallback_filenames`, `project_doc_max_bytes`) recorded in `.duet/prompt-state.json`, and retires any previous `.claude/agents/<Old>.md` for 30 days so active Claude sessions survive compaction.

**Retired Claude agents.** A chat stays tied to its agent by name. When the file is gone, Claude Code silently falls back to its standard prompt at the chat's next context compaction. So when a renamed or withdrawn prompt leaves an agent behind, its file stays for 30 days. The deploy looks at the file the `agent` key named before the change. If that file is Duet's and has no mark yet, the deploy adds `duet-retired: YYYY-MM-DD` (the local date) to its frontmatter, and after the banner a notice with that date and the date of deletion, which asks the agent to tell the user once and suggest a new chat. A running chat sees the notice only after a compaction, since until then it replays the prompt it has recorded. Every deploy that installs or withdraws a prompt deletes the Duet agents directly in `.claude/agents/` whose date is at least 30 days old; a value that is not a date never expires. No other agent is marked, including a copy of a Duet agent under another name. Deploying a prompt under the old name again writes a fresh file without the mark. Two names that the disk treats as one file (`DuetDev` and `duetdev`) leave nothing to mark: the new agent has already replaced the old one. The Extension does not offer an agent with the field for a new chat, nor any agent file Duet generated: the chat chooser offers only the agents the user wrote.

#### MCP servers (`mcp_servers`)

```json
"mcp_servers": {
  "stardew": { "url": "http://localhost:24842" }
}
```

A server is an HTTP server with one field, `url`. The set follows the rule of `skills`: without the key (or with `null`) the deploy leaves the clients' MCP files alone, even after a deploy that had it; with the key, even `{}`, the project servers of every client are Duet's and are exactly the declared set. To remove them, leave `{}` for one deploy. Duet does not restrict a server's tools.

- **Claude Code** — `.mcp.json`, `{"type": "http", "url": …}` under `mcpServers`. Duet does not approve the servers on the user's behalf: a terminal session in a trusted folder may ask.
- **Antigravity** — `.agents/mcp_config.json`, `{"url": …}` under `mcpServers`. Under an agent with `excludeDefaultComponents: true`, the model is not told the names of the servers; it can call them when its prompt or the user names them.
- **Codex** — one table per server in `.codex/config.toml`, with the banner as a comment after the header. All `mcp_servers` tables are Duet's, so other fields and sub-tables, such as the tool approvals Codex records, are removed; the rest of the file is the user's. Comments after a removed table's last key stay, as they belong to what follows. The edit is accepted only if the file then parses to exactly the expected data. Codex merges project and user servers of one name field by field, so a user-level entry can still change a declared server.

The two JSON files are Duet's whole: they hold only `mcpServers`, are removed when the set is empty, and are not rewritten when their data is already right. JSON has no place for a banner, so Duet can't tell its own file from a hand-written one, and there is no `.bak`.

An entry is skipped with a warning when its name is not `[A-Za-z0-9_-]+`, its value is not an object, it has a field other than `url`, or `url` is not a non-empty string. A skipped server is not part of the set, so its earlier entry is removed. The report lists `mcp_servers_deployed` (declared servers at least one client has after the deploy) and `mcp_servers_pruned` (servers removed from at least one client).

### Agent Chat Launch

An agent tile in the Claude card of the Extension's chat chooser (`duet.chats.open`) opens a new Claude Code chat tab that runs an agent the user wrote in the window's project (`<Project>/.claude/agents/<file>.md`, as `claude --agent <name>`); agent files Duet generated are not offered, since an agent of Duet is chosen in BB. The Claude Code extension for VS Code cannot be given an agent, but it starts every `claude` through the program named in its machine-scoped setting `claudeCode.claudeProcessWrapper`. Duet puts its wrapper there and passes the agent to it in a file. Three components take part (DUE069):

- **Host** installs the wrapper once per machine on every backend deploy, into `DuetData/bin/`: an immutable release of `backend/claude_wrapper.py`, the launcher the setting names, and the description `claude-wrapper.json`. The wrapper is one per machine and shared by every VS Code fork, so no editor's extension installs it. A failed install is logged on the deploy screen and never fails the deploy.
- **Extension** points the setting of its own editor at the launcher when the setting is empty and the installed wrapper speaks its protocol. When the user presses an agent tile, it publishes a launch request into the window project's `chatLaunches/` folder, opens a chat tab, and waits up to 15 s for the wrapper's `result:` line. If no wrapper took the request in that time, it expires the request. If a wrapper took it but has not answered by then, the button waits 2 s more. The plain chat of the card («Обычный чат») is a launch of the same kind, with a request that names no agent: the Claude Code extension starts a tab's `claude` only after its open command has returned, so until the wrapper has answered the plain request, a tile pressed would hand its agent to the plain tab. The card therefore takes one press at a time, a plain one included, until its outcome. When the wrapper is not ready, the plain chat opens the tab without a request and holds the card only until the open command returns, at most 15 s.
- **The wrapper** (`claude_wrapper.py`, run by the launcher with the backend's `DuetData/.venv` interpreter: `bin/python3`, on Windows `Scripts\python.exe`) runs in front of every `claude` launch. For a new chat it claims the oldest valid pending request by rename and answers it with a `result:` line: `agent-added` with `--agent <name>` added, or `no-agent` for the plain chat's request, launching `claude` unchanged. For a resumed chat it adds the agent recorded in the session history (`${CLAUDE_CONFIG_DIR:-~/.claude}/projects/*/<session id>.jsonl`, read only). It logs every launch of a project window to `wrapper.log`, and any failure of its own launches `claude` unchanged.

**Processes.** On macOS and Linux the launcher and the wrapper each replace themselves (`exec`), so `claude` becomes the process the Claude Code extension started. Windows has no such replacement. There the launcher starts the wrapper as its child, inside a job object that ends the whole process tree when the launcher exits. The wrapper then runs `claude` as its own child and exits with `claude`'s exit code. Closing the chat tab therefore ends `claude` on every platform. The launcher starts `claude` itself only when the wrapper cannot run, and never after the wrapper has started.

Both the button and the wrapper find the launch folder from the window's first folder, which is the working folder of `claude`. That folder is a project folder when its `context.json` is a JSON object with a numeric `version`, and the launch folder is named by the `name` in its `INDEX.md`. Both read the name by the Extension's frontmatter rule, and both test suites assert the shared cases in `tests/shared/workspace-name-cases.json`. A name that cannot be one path segment gives no launch folder: the button refuses, and the wrapper launches `claude` unchanged without logging.

**The protocol number** is `1`. It names the request format, its renames and its `result:` lines, and it does not follow the Host version or the release id. The same number is in the Extension (`core/agents/launches.ts:LAUNCH_PROTOCOL`), in the wrapper (`claude_wrapper.py:PROTOCOL`), and in what Host writes (`release.json`, `claude-wrapper.json`). Host takes that number from the released script's own `PROTOCOL = <n>` line, not from its own code, so the description always names the protocol of the script the launcher runs. The number is checked at two points:

- **The Extension** marks the button ready only when the launcher exists, `claude-wrapper.json` names protocol 1, and the global setting is the launcher. Otherwise the button says why. This check only helps the user and protects nothing.
- **The wrapper** checks the `protocol:` line of every request it takes. It answers a request of another protocol with `result: error protocol <n> unsupported, wrapper protocol 1` and launches `claude` unchanged.

Every version keeps the same envelope: the `protocol:` line, the claim by renaming to `_<id>.txt`, and the line `result: error …`. That way a wrapper of any version can refuse a foreign request, and a button of any version can read the reason.

The request id, body, file names, states and the button's outcomes are specified in [extension COMPONENT.md → Agent chats](../packages/extension/spec/COMPONENT.md#agent-chats-due069). The wrapper's parsing rules, algorithm and log are in [backend COMPONENT.md → Claude wrapper](../packages/backend/spec/COMPONENT.md#claude-wrapper-claude_wrapperpy), and the install steps and their outcomes are in [host COMPONENT.md → Deploy Service](../packages/host/spec/COMPONENT.md#deploy-service).

### Spec File Naming

Products and components are described by **single canonical spec files** — no fallback chain.

| Where | Canonical spec file |
|-------|---------------------|
| product (a git repo) | `<repo>/spec/PRODUCT.md` |
| component | `<…>/<comp>/spec/COMPONENT.md` |

### File Ownership

For domain data, the Backend column includes both callers of `duet.core`: the server and the command line. The server alone holds `server.lock`, writes its own logs and watches for changes.

| File | Host | Extension | Backend | AI Agents |
|------|------|-----------|---------|-----------|
| `~/.org.ve68.duet` | **writes** | reads | reads | — |
| `DuetConfig/settings.json` | **writes** | — | reads | — |
| `DuetConfig/{machine}.json` | **writes** | reads (port) | reads (port, @aliases) | — |
| Project `context.json` manifests | **writes** (migrations, self-heal, a new root project) | reads from disk (only that the folder is a project) | reads (strict v4) | — |
| Project `INDEX.md` | **writes** frontmatter only — `folder-type: project` and `name` of a new root project, and `name`, `icon`, `ticket-code` moved out of a manifest upgraded from below v4; only fields that are missing, the body untouched | reads frontmatter from disk (`name`, `icon`, `ticket-code`) | reads frontmatter (scan: `name`, `icon`, `ticket-code`; live: `description`, and `ticket-code` for the ticket tools and `resolve_paths`); **writes** one line, a missing `ticket-code`, when the person assigns a code in the BB navigator | edit (the project's own rules) |
| `DuetData/backend/VERSION` | — (the `duet` command **writes** it) | — | reads | — |
| `DuetData/.locks/` | — (the `duet` command holds `backend.lock`) | — | [operation locks](#command-line); server holds `server.lock` while it runs | — |
| `DuetData/backend.log` | — | — | **writes** | — |
| `DuetData/data/entities.db` | — | — | **writes** | — |
| `DuetData/data/{scan,projects,workspaces}.json` | reads (wizard, file watcher) | — | **writes** | — |
| `~/.posit/assistant/settings.json` | **writes** only the `mcpServers.duet` entry | — | — | reads (Posit Assistant) |
| `DuetData/workspaces/{Project}.code-workspace` | — | **writes** (on open of a project, by the rule of a project workspace window — see [Windows](#windows)). The file also carries a `settings` block with the color of the window | — | — |
| `DuetData/workspaces/{Owner}/{Ticket folder}.code-workspace` | — | **writes** (whole file, by the rule of a ticket workspace window, rebuilt on every open of the ticket workspace by button; never while a window has it open) | — | — |
| `DuetData/intents/{program}/windows/*.json`, `DuetData/intents/{program}/active.json` | — | **writes** (each window its own marker; any window removes dead ones and writes the order) | — | — |
| Ticket folders under `<owner>/work/`, `<owner>/backlog/` and `<owner>/archive/` | — | reads the listings of `work/` and `backlog/`, and `archive/` for ticket and parent lookups; asks the Backend through `POST /tickets/{action}` to create one (the «new ticket» button, passing the window project and name) and to move one between `work/` and `backlog/`; never creates, moves or deletes one itself | **creates** (`new_ticket`: the folder and its `INDEX.md`) and **moves** between shelves (`move_ticket`), for agents over MCP and for the Extension over REST; never deletes one | through the ticket tools only, never by hand |
| Ticket `INDEX.md` | — | reads frontmatter (`parent`, `ticket-type`, `routine-type`, `icon`, `git-branch-name`, `additional-projects`) | **writes** the frontmatter (line by line) and the title heading — the ticket tools | **write** everything below the frontmatter; the frontmatter only through the ticket tools |
| `DuetData/repos/{alias}.wt-{ticket}` (a ticket's worktrees) and the ticket branches in the main clones | — | reads (folders of the ticket window) | **creates** with `add_worktree`, **removes** when the ticket is closed or shelved (after checking the branch is ready) | work in them, by the rules of working in ticket branches |
| VS Code ExtensionContext.globalStorageUri/chat-preparations/*.json | — | **writes** local chat preparation IDs/phases and cross-window count reservations; no transcripts or client configuration | — | — |
| Ticket `Notepad.md` | — | **creates**; keeps its first-line heading (through the editor's document); the rest is the user's | **creates** a missing one (`prepare_ticket`); never changes one that is there | — |
| `<Project>/.vscode/duet-intents.json` | — | **writes** (order of the bin, on drag only) | — | — |
| The program's `out/vs/code/electron-{browser,sandbox}/workbench/workbench.html` and `product.json` (inside the installed VS Code, VSCodium, Cursor, Positron, Antigravity IDE) | — | **writes** only on the «вкладки в заголовке» button: one `<script>` line marked `<!-- duet-titlebar -->` before `</html>`, and the checksum of `workbench.html` replaced in the text of `product.json`; taking the patch off gives both files back byte for byte. See [Extension → Title Bar tabs](../packages/extension/spec/COMPONENT.md#title-bar-tabs-due070) | — | — |
| VS Code ExtensionContext.globalStorageUri/titlebar/ (`loader.js`, `current.json`, `page-<hash>.js`), storageUri/titlebar.json and `DuetData/titlebar.lock` | — | **writes** (the page of the title bar and the handshake of the channel, only while the patch stands or on the button) | — | — |
| `<owner>/.vscode/duet-work-order/{number}.json` | — | **writes** (pinned rows of a ticket in «Рабочая папка»: on pin and unpin, on a drag among pinned rows, on a rename of a pinned row, on reset) | — | — |
| `DuetData/views/work/**` | — | **writes** (what is expanded per ticket; the view settings of a window) | — | — |
| Files and folders inside a ticket folder | — | on the user's act in «Рабочая папка» only: **creates**, **renames**, **moves** within the ticket, **copies**, **moves to the system trash**; never deletes for good, never reads content | — | create and edit (work rules, not the platform) |
| `DuetData/backend/claude_wrapper.py`, `DuetData/bin/claude-wrapper[.exe]`, `DuetData/bin/claude-wrapper.json`, `DuetData/bin/claude-wrapper-releases/<id>/` | **writes**: deploys `backend/claude_wrapper.py` with the backend; then on every deploy a release folder by rename when no complete release of the script's hash exists (a complete one is never rewritten), then the launcher, rebuilt every time, by rename, then the description; after all three succeeded, removes every release but the current and one previous (the one the description named before, else the newest other) and its own leftover temp files, renaming a release aside before deleting it and leaving a removal that fails for the next deploy | reads whether the launcher exists and the `protocol` of `claude-wrapper.json` | — | run the launcher (the Claude Code extension for VS Code, for every `claude` it starts) |
| `DuetData/workspaces/{Project}/chatLaunches/` | — | **writes** requests: creates the folder, writes `.<id>.tmp`, hard-links it to `<id>.txt` (never overwriting) and removes the temporary name, renames `<id>.txt` to `_expired_<id>.txt`, on every press removes the request files of every form (`.<id>.tmp`, `<id>.txt`, `_<id>.txt`, `_expired_<id>.txt`) whose deadline is more than 30 days old, never `wrapper.log*`; reads the `result:` lines of `_<id>.txt`; opens `wrapper.log` for the user | the Claude wrapper (`claude_wrapper.py`, a separate process, not the server) **writes** on a new chat: renames `<id>.txt` to `_<id>.txt` and appends its `--- taken` and `result:` lines, and only to a request it took; writes `wrapper.log` (creating the folder when missing) and rotates it to `wrapper.log.1` once it is past 512 KB, deleting the previous `.1` | — |
| `claudeCode.claudeProcessWrapper` in the user settings of each editor (VS Code, Cursor, VSCodium, …) | — | **writes** the path of `DuetData/bin/claude-wrapper[.exe]`, to the Global target only and only when the value is empty and the launcher is installed with the Extension's protocol; never changes another value | — | reads (the Claude Code extension for VS Code, which starts `claude` through it) |
| `<Project>/.claude/agents/**/*.md` | — | reads frontmatter (`name`, `description`, `icon`, `initialPrompt`, `duet-retired`) and Duet's banner: the agent tiles of the chat chooser, for the agents the user wrote | **writes** a replacing agent's prompt into BB environments; in a project folder marks the agent an earlier deploy selected when `GeneralPurpose` replaces it, and deletes it 30 days later; never touches another agent | read (Claude Code, the `agent` key or `--agent <name>`); the user and agents write their own |
| `<target>/.duet/modules.json` in BB environments | — | — | **writes** the environment’s module bindings, never the source text | Duet Shell reads through `bb duet load-module` and `bb duet run` using `bundle:module` |
| Deployed target `<target>/.duet/modules/` (project folders), `<target>/.claude/skills/`, `<target>/.agents/skills/`, `.claude/output-styles/<name>.md`, `.codex/duet-instructions.md` (or `.duet-instructions*.md` + optional `AGENTS.override.md`), `.agents/agents/<name>/agent.md`, `.duet/prompt-state.json`; with `mcp_servers` declared, `.mcp.json` and `.agents/mcp_config.json`; the `agent` / `outputStyle` keys of `.claude/settings.json`, and `model_instructions_file` / `project_doc_fallback_filenames` / `project_doc_max_bytes` and `mcp_servers` tables of `.codex/config.toml` (key-wise — the rest of both files is the user's) | — | triggers `/deploy-instructions` | **writes** (deploy) | reads |

**Single-writer invariant** for `settings.json` and `{machine}.json` (see Invariants): Host is the only writer. Extension does not have its own write path to them; before any root project folder edit it must direct the user to Host.

**What the Extension writes.** Everything it writes belongs to opening workspace windows: the `.code-workspace` window files of projects and of tickets, the window markers and the order of active workspace windows in `DuetData/`, and — in the project folder on Drive — the notepad of a ticket, the order file of the bin and the order file of a ticket's rows. It never writes a manifest, the `INDEX.md` of a project, or the frontmatter of a ticket: a new ticket and the move of a ticket folder between `backlog/` and `work/` are made by the Backend's ticket tools at its request. Apart from opening windows it writes for two views. «Рабочая папка» keeps what is expanded in `DuetData/views/work/` and, on the user's own act, creates, renames, moves, copies and trashes files inside a ticket. The Claude card of the chat chooser — its agent tiles and its plain chat — writes launch requests into `DuetData/workspaces/{Project}/chatLaunches/` and one user setting of the editor, `claudeCode.claudeProcessWrapper`, only when it is empty ([Agent Chat Launch](#agent-chat-launch)); that is a setting of the editor, not configuration of an AI client, so the rule that Host writes AI client files does not cover it. Files in DuetData are written through a temporary file and a rename, except a launch request: it is published by a hard link from its temporary file, which never overwrites, and each later change of its state is a rename. Files on Drive are written in place by a single write, because a sync client may turn a rename into a conflict copy. Contracts: [extension COMPONENT.md → Intents](../packages/extension/spec/COMPONENT.md#intents), [→ Agent chats](../packages/extension/spec/COMPONENT.md#agent-chats-due069).

The local chat chooser also writes preparation and number-reservation metadata under VS Code ExtensionContext.globalStorageUri. These machine-local files contain no transcripts or client configuration. Codex owns transcript persistence and reversible archival through its app-server protocol; Extension never edits those files directly. See [Extension → Local chat chooser](../packages/extension/spec/COMPONENT.md#local-chat-chooser-due051).

### Schema Migration Policy

Host owns auto-upgrade of all on-disk Duet schemas (settings.json, `{machine}.json`, project manifests). Backend never mutates config files or manifests and never migrates. **Strictness asymmetry:** Backend is a strict v4 reader for `context.json` — it validates `version: 4` explicitly and emits `unrecognized_manifest_version` for anything else. For `settings.json` and `{machine}.json` Backend does not validate the `version` field; it reads required fields by name (`root_workspace_folders`, `port`, etc.) and fails fast if their shape is wrong. Schema-version enforcement for these two files is Host's responsibility (migration sweep + critical gate). Implementation lives in Host: [`packages/host/spec/COMPONENT.md` → Schema Migrations](../packages/host/spec/COMPONENT.md).

**Migration chain summary:**

| Schema | File(s) | Target | Chain |
|--------|---------|--------|-------|
| settings | `settings.json` | v3 | v1 → v2 (rename `business_folders → root_context_folders`, add `version`); v2 → v3 (rename `root_context_folders → root_workspace_folders`) is done once by the DUE063 data migration `migrate.py`, not by Host — Host has no v2 → v3 step, so a v2 file is a critical error |
| machine | `{machine}.json` | v2 | v1 → v2 (add `version`) |
| manifest | `business.json`/`stream.json`/`product.json` → `context.json` | v4 | v1 → v2 (rename file, `root → meta`); v2 → v3 (`git_url` → `git_repos: {<name>: <url>}`); v3 → v4 (drop `workspace_config`). After the chain, for a file that started below v4: `name`, `icon`, `ticket_code` move into the `INDEX.md` frontmatter as `name`, `icon`, `ticket-code` with `folder-type: project` (only fields `INDEX.md` lacks; if it cannot be updated, the manifest is left untouched — `migration_failed`). A v4 file is never rewritten, even one still carrying `name`: moving those fields out of existing v4 manifests was the one-off DUE063 data migration, not Host's |

**Forward-incompatibility.** A future Duet version that bumps schemas beyond what this Host build supports (e.g. manifest v5) leaves the older Host with `version > MAX_SUPPORTED`:
- Settings/machine → critical → backend blocked → user must update Duet.
- Project manifest → per-project error → backend skips that project only.

**Multi-machine sync caveat.** Drive sync between an upgraded and not-yet-upgraded machine briefly produces files at higher version on the older machine. The handling above keeps both machines safe (no corruption, no infinite loops); the older machine shows error UI until updated.

**No rollback.** First Host startup on an upgraded machine rewrites every legacy manifest in place. Pre-upgrade backup is recommended for users with significant data; Host does not back up automatically.

### Pre-commit Verification

Run before every commit:

```bash
npm run verify          # all packages
npm run verify:host     # typecheck + lint + vitest
npm run verify:extension # check-types + lint + vitest
npm run verify:backend  # pytest
```

| Package | Type Check | Lint | Tests |
|---------|-----------|------|-------|
| **Host** | `npm run typecheck` (tsc node + web) | `npm run lint` (eslint) | `npm run test:run` (vitest) |
| **Extension** | `npm run check-types` (tsc) | `npm run lint` (eslint) | `npm run test` (vitest) |
| **Backend** | — | — | `pytest` |
| **CLI** | — | — | `uv run --locked pytest` |

**Important:** `electron-vite build` uses esbuild which skips TypeScript checks (`noUnusedLocals` etc.). Always run `npm run typecheck` separately.

**Release-before-commit rule.** Build scripts modify the working tree (`package.json` version bump, the same version in the root `package-lock.json`). The release commands MUST run before staging the commit so those edits are part of the same commit as the code changes. Sequence:

1. Make code changes; ensure `npm run verify` passes.
2. `cd packages/host && npm run release` (or `cd packages/extension && npm run vsix` for Extension).
3. Copy the artifacts into `DuetData/`: `packages/host/dist/Duet-{version}.dmg` and `packages/extension/dist/duet-{version}.vsix`. Always, on every release: the user installs Host and the Extension from there.
4. Commit: code + bumped `version` together — the package's `package.json` and the root `package-lock.json`, which the release script updates through `scripts/sync-lockfile-version.cjs`.
5. Push — only when the user has said so in so many words.

Per-package build & release pipelines: each component's `Engineering` chapter. CI workflows: `.github/workflows/build-host.yml` (build artifacts for macOS/Windows/Linux on push to main if `packages/host/` changed), `.github/workflows/host-test.yml` (typecheck, lint and vitest on the same trigger), `.github/workflows/backend-test.yml` (the backend's pytest suite on macOS/Windows/Linux, on a push to any branch that changes `packages/backend/`, `src/duet/`, `pyproject.toml`, or `tests/shared/`) and `.github/workflows/cli-test.yml` (the `duet` command's tests and its `uv tool install` on macOS/Windows/Linux). The packaged app is launched by the macOS release build (`packages/host/e2e/packaged-preload.cjs`). No auto-publish — artifacts are downloaded manually from Actions → GitHub Release.
