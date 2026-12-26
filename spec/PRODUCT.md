# Duet Product Spec

Система управления знаниями и делами, построенная на дуэте Человека и ИИ.

> Read this FIRST when entering the monorepo. Component specs reference this file and never duplicate the domain.

Duet is an organizational technology for indie creators: in the age of AI their creative abilities need an organization of work to match. What sets it apart is that it keeps the user's workspaces in a **tree with several roots**, not in a flat list of projects. The usual AI environments — Claude and ChatGPT projects, Cursor, Codex, Antigravity — keep a flat list, which works while a person has up to five projects. With fifty workspaces, each holding its own tickets, a flat list no longer fits in anyone's head, and a tree holds a life far better. A session still reads only the entry files that `orientation` names — its root workspace, a desk's tickets workspace, its own workspace — not every ancestor in between (see [Orientation](#orientation)).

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
│ Backend (Python)    │ ◀── spawns ──────│ Host (Electron tray)    │
│ HTTP API + MCP      │     + deploys    │ Wizard + deployer       │
│ Owns entities.db    │                  │ Single writer of every  │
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
| **Host** | `packages/host` | TypeScript/Electron | Tray app. Writes pointer file. Deploys backend and the machine's Claude wrapper. Configures AI clients | [`spec/COMPONENT.md`](../packages/host/spec/COMPONENT.md) |
| **Extension** | `packages/extension` | TypeScript/VS Code | UI (tree views, commands). Thin client over Backend HTTP API; opens windows of workspaces and of intents (tickets) | [`spec/COMPONENT.md`](../packages/extension/spec/COMPONENT.md) |
| **Backend** | `packages/backend` | Python | HTTP API + MCP. Owns DB. Strict reader of config and manifests | [`spec/COMPONENT.md`](../packages/backend/spec/COMPONENT.md) |

**Platform instructions.** Duet ships no prompt and installs none for the whole machine: Host connects AI clients to the Duet MCP server only. A workspace chooses its own prompt and skills in its manifest; see [Deploy Instructions](#deploy-instructions). The `duet-core` prompt, which teaches a session to work with Duet, lives in the separate `duet-work` repository (`instructions/duet-core/`), together with the skills. A workspace that wants it names it in `system_prompt` or includes it in its agent template; the product does not depend on that repository.

## Domain

### Glossary

| Term | Definition |
|------|------------|
| **Entity** | Node in `entities.db`: `workspace`, `product_repo`, or `reference_repo` |
| **Workspace** | Folder on Drive carrying `context.json` v4 and an `INDEX.md` whose frontmatter gives its `name`. It is the first folder of its window and the working directory of the AI client; its manifest declares the environment Duet builds for the session. Roles are inferred from declarations, not from a separate enum |
| **Root workspace** | Workspace without a parent, listed in `root_workspace_folders` |
| **Meta workspace** | The root workspace with `meta: true`, first in `root_workspace_folders`. Its window also shows the other roots |
| **Manifest** | `context.json` v4 inside a workspace folder; the workspace's `name`, `icon` and `ticket-code` live in the frontmatter of its `INDEX.md` |
| **Chain** | Path from a root workspace down to the current workspace |
| **Ticket** | Folder `<number>_<Name>` on a shelf (`work/`, `backlog/`, `archive/`) of the workspace that owns it; `ticket-type` `project`, `program` or `routine`. See [Tickets](#tickets) |
| **Owner** | The workspace on whose shelf a ticket's folder lies |
| **Tickets workspace** | The workspace whose tickets a workspace works on: itself when its `ticket-code` is a code of its own, the nearest ancestor with a code of its own when it is `inherit` (desks and workspaces without a code in between are skipped) |
| **Desk** | A workspace with `ticket-code: inherit`: an environment of its own that works on the tickets of its tickets workspace (DuetDev on the tickets of DuetLab) |
| **`additional-workspaces`** | Optional ordered array of workspaces the work on a ticket involves besides its owner. The owner is always part of the context and is never listed. |
| **Alias** | Key in a workspace's `git_repos` map — the github repo name (e.g. `Duet`), no `.git` suffix |
| **Product** | A git repo a workspace declares in `git_repos`, addressed as `@<alias>.git`. Described by `spec/PRODUCT.md` in the repo (see [Spec File Naming](#spec-file-naming)) |
| **Component** | A package inside a product, described by its `spec/COMPONENT.md` |

### Workspaces and Hierarchy

```
root workspaces, in root_workspace_folders order
├── meta workspace (position 0, meta: true, e.g. БАЗА)
│   └── ...
├── root workspace (parent_id IS NULL, e.g. МетаЛаб)
│   ├── workspace (can nest)
│   │   ├── workspace with git_repos (products live in repos; Drive children may still nest)
│   │   └── desk (ticket-code: inherit — works on the tickets of its tickets workspace, the nearest coded ancestor)
│   └── workspace with git_repos
└── ...
```

The user organizes their life in words of their own — business, venture, business area, business desk — and the Ontology section of the `duet-core` prompt maps those words onto the platform terms used here. The platform itself speaks only of workspaces and tickets. A folder inside a workspace that has an `INDEX.md` but no `context.json` is not a workspace and has no entity in the registry: it uses the environment of the workspace that contains it. Products and ticket folders are not workspaces either.

The MCP tool `workspace_tree` exposes registered workspaces and their repository declarations as a flat list linked by `id` and `parent_id` — the same `WorkspaceEntity` records as `GET /workspaces` and the `DuetData/data/workspaces.json` cache, with `ticket_code` among their fields. It replaces the former MCP tools `business_tree` and `contexts`; `GET /workspaces` and `workspaces.json` replace `GET /contexts` and `contexts.json`. None of the old names is served.

A workspace is a folder on Drive carrying `context.json` v4 and an `INDEX.md` that names it. Roles are inferred from its declarations:

| Role | How it's identified |
|------|---------------------|
| meta workspace | `meta: true` in `context.json`. Exactly one per database whenever `root_workspace_folders` is non-empty |
| root workspace | `parent_id IS NULL`, listed in `root_workspace_folders` |
| workspace with git products | `git_repos` present; scanner registers one `product_repo` per alias and still recurses through the workspace's Drive folder |
| desk | `ticket-code: inherit` in its `INDEX.md` |
| intermediate | none of the above |

The meta workspace is the operating layer over the other root workspaces — a container for the user's top-level data that spans every other root: the personal task DB, the ontology, the AI instructions repo. Other root workspaces hold domain data; the meta workspace holds the operating layer over them, and its window shows them all.

Three entity types live in `entities.db`:

| Type | Declaration | Tree? | Notes |
|------|-------------|-------|-------|
| `workspace` | `context.json` v4 + `INDEX.md` frontmatter | yes | Workspace folder on Drive. Carries `ticket_code` (`ticket-code` as written: a code, `inherit`, or null) |
| `product_repo` | — | no | Auto-registered for each alias in a workspace's `git_repos`. Entity name = `{alias}.git`. Path-resolution helper |
| `reference_repo` | — | no | Read-only clone declared via `reference_repos` |

### Manifests

`context.json` v4 carries the on-disk declaration of a workspace's environment. Backend is a strict reader — Host owns every migration (v1 → v2 → v3 → v4). `name`, `icon` and `ticket_code` are no longer manifest fields: they live in the workspace's `INDEX.md` frontmatter as `name`, `icon` and `ticket-code` (see [Workspace entry point and description](#workspace-entry-point-and-description)) and are never read from `context.json`. Examples:

```json
{ "version": 4, "git_repos": {"Duet": "git@github.com:owner/duet.git"} }
{ "version": 4,
  "git_repos": {"Duet": "git@github.com:owner/duet.git"},
  "skills": ["@anthropic-skills.git/skills/pdf"] }
{ "version": 4, "meta": true }
{ "version": 4, "reference_repos": {"cookbook": "https://..."} }
```

| Field | Type | Required? | Meaning |
|-------|------|-----------|---------|
| `version` | int | required | Schema version. `4` for current backend; `version != 4` ignored with `unrecognized_manifest_version` warning |
| `meta` | bool | optional | `true` marks the meta workspace (see Invariants). Host migrates v1's `root` field |
| `git_repos` | map | optional | `{alias: url}` declaring product clones. When present, scanner registers N `product_repo` children while continuing to recurse through the Drive folder for nested workspaces. Insertion order preserved. Several workspaces may declare the same alias with the same URL — one shared clone (see [Repository Naming](#repository-naming)) |
| `reference_repos` | map | optional | `{name: url}` for read-only clones |
| `description` | string | legacy | Accepted by the v4 reader for compatibility, but ignored by workspace listings. Author descriptions in `INDEX.md` frontmatter |
| `skills` | list | optional | `@`-paths to skill dirs deployed into `<workspace>/.claude/skills/` and `<workspace>/.agents/skills/` (see [Deploy Instructions](#deploy-instructions)) |
| `workspace_type` | string | optional | `ordinary` (default) or `agent`. Only an agent workspace may declare an agent. |
| `agent` | object | agent workspaces only | Required in an agent workspace. Build a prompt and a boot skill from templates. See [Workspace agent](#workspace-agent). |
| `system_prompt` | string | optional | A single `@`-path to a Markdown prompt (optional frontmatter + body) that becomes the workspace's **system prompt**: the agent of the main session in Claude Code, the instructions file in Codex, and a custom agent in Antigravity (see [Deploy Instructions](#deploy-instructions)). It replaces the client's default prompt |
| `mcp_servers` | object | optional | The workspace's MCP servers, `{"<name>": {"url": "<address>"}}`, for Claude Code, Codex and Antigravity (see [MCP servers](#mcp-servers-mcp_servers)). Absent or `null` → Duet does not manage the clients' project servers; `{}` → no servers. The reader checks only that the value is an object; the deploy checks the entries |

**Validation rules** (strict reader; implementation `packages/backend/services/manifest.py:read_manifest`):
- Keys are `snake_case`. A broken or wrongly shaped `context.json` is `invalid_manifest`, another `version` is `unrecognized_manifest_version`; the workspace is not registered.
- `git_repos` must be a non-empty object when present; alias and URL must be non-empty strings.
- `reference_repos` shares the alias namespace with `git_repos` — within-manifest overlap is rejected as `invalid_manifest`.
- `skills` must be a list of non-empty strings when present (shape only; `@`-path resolution happens at deploy time).
- `system_prompt` must be a non-empty string when present.
- `INDEX.md` must give the workspace a `name`: a missing file, no frontmatter or no `name` is `missing_workspace_name` (path: the `INDEX.md`); frontmatter that cannot be read, or a `name` that is not a non-empty string, is `invalid_workspace_index`. Either way the folder is not registered — there is no fallback to the folder name — but its subfolders are still scanned. An `icon` that is not a string is also `invalid_workspace_index`, but only the field is dropped.
- `ticket-code` is **field-level**: a value that is neither three uppercase Latin letters nor `inherit` is reported as `invalid_ticket_code` and dropped, the rest of the workspace stays valid (a typo must not unregister the workspace). A code declared as its own by two or more workspaces is reported as `ticket_code_collision` (`inherit` is not a code and never collides); all stay registered, and ticket paths with that code do not resolve until one workspace keeps it.
- `folder-type: workspace` is not checked by the scanner.
- No regex / Windows-reserved-name / URL-leading-`-` guards: manifests are user-written, this is intentional.

The scanner reads both files; its watcher rescans when a `context.json` changes or when the frontmatter of a workspace's `INDEX.md` changes, not when only its body does.

**`reference_repos`** declares read-only clones. Key = clone name, value = git URL. Cloned to `DuetData/repos/{name}.git`. Entity name includes `.git` suffix (enters global uniqueness space, shared with `git_repos` aliases).

### Workspace entry point and description

Every folder's entry point is its `INDEX.md`, and a workspace's is no exception. The file holds the purpose, navigation, local rules, and memory of the workspace. Its YAML frontmatter carries the workspace's `name`, `icon` and `ticket-code`, and a short, explicit `description` that adds meaning beyond the name; the description is not a status or a plan. New manifests do not declare `description`, `memory`, or `instructions`; keep local rules in INDEX or link to their sources from it. The reader no longer models or consumes `instructions` or `memory`; like other unknown keys, they are ignored. Legacy `description` parsing remains, but workspace descriptions come from INDEX. Duet does not generate workspace-level client instruction files. `orientation` directs agents to INDEX, and the system prompt provides the memory policy.

```yaml
---
folder-type: workspace
name: DuetDev
icon: 🪑
ticket-code: inherit
description: Software engineering desk for Duet
---
```

| Field | Meaning |
|-------|---------|
| `folder-type` | `workspace`. Written by Host and the migration; not checked by the scanner |
| `name` | Required. The workspace's globally unique name, the head of its alpha path (`@DuetDev`). Not the folder name: the folder `!МетаЛаб` is the workspace `МетаЛаб` |
| `icon` | Optional emoji. The registry defaults to `📁`, or `📦` when the manifest declares `git_repos`; the Extension's intent rows show none when the field is absent |
| `ticket-code` | Whose tickets the workspace keeps: its own code — three uppercase Latin letters (`DUE`); `inherit` — the tickets of its nearest ancestor with a code of its own (a desk); or absent — no tickets. Codes are added when first needed, not assigned in advance. See [Tickets](#tickets) |
| `description` | Short navigation text, read live |

`workspace_tree` and `GET /workspaces` read `description` live from this frontmatter. A missing, blank, non-string, malformed, or unreadable value produces `null`, not a fallback to the manifest, a Markdown heading, body prose, or README. YAML strings are normalized to one line. Clients may show the workspace name when the description is absent. No rescan is needed to read an edited description on the next request. `name`, `icon` and `ticket-code` reach the registry through the scan, which the watcher triggers on a frontmatter change; the ticket tools and `resolve_paths` read `ticket-code` live.

Workspace folders have no README entry or redirect. Product repositories keep README.md and their existing repository-entry behavior. A folder with an `INDEX.md` but no `context.json` does not become a registry entity, whatever its frontmatter says.

### Tickets

A ticket is a folder `<number>_<Name>` (or just `<number>`) on a shelf of the workspace that owns it: `work/` (in progress), `backlog/` (waiting) or `archive/` (closed, up to three grouping levels: `archive/202611/`). The number is the owner's own `ticket-code` and three characters, where a leading letter types the ticket: `DUE063` a project, `DUEX01` a program, `DUEA01` a routine. Ticket folders are not workspaces: the scanner does not search `work/`, `backlog/` and `archive/` of any workspace, with a `ticket-code` or without, so a `context.json` inside a ticket — a review's snapshot of a manifest, say — registers nothing and is not reported. Folders of those names inside a plain folder, one that is no workspace, are searched as any other. The ticket's metadata is the frontmatter of its `INDEX.md`:

```yaml
---
folder-type: ticket
ticket-type: routine               # project | program | routine
routine-type: workspace-curation   # routines only: the class of the routine
additional-workspaces:            # optional; [] opts out of inheritance
  - "@DuetDev"
---
```

`additional-workspaces` can name any registered ordinary workspace except the owner, even one without a ticket code. Each adds its entry point and repositories to the ticket's context; none narrows it. Addresses are unique and quoted. A ticket with no `additional-workspaces` key inherits the nearest ancestor's list, including one in the archive. Its own array replaces the entire list, even when empty. A missing or ambiguous parent, a cycle or an unreadable field leaves the list unknown, not empty. The other fields — `icon`, `description`, `opened`, `closed`, `reopened`, `parent` and the branch fields `git-branch-name`, `git-branch-repos`, `git-parked-branches` — and the rules for numbers and names are the Backend's ticket tools': [backend COMPONENT.md → Ticket tools](../packages/backend/spec/COMPONENT.md#ticket-tools). There is no `business-area`. `routine-type: workspace-curation` marks a Curator. One without `additional-workspaces` is the workspace's own, and the workspace's open button opens its window instead of the workspace window; one that lists a desk is that desk's. Of several, the first by number in `work/` counts, else the first in `backlog/` ([extension COMPONENT.md → `duet.openFolder`](../packages/extension/spec/COMPONENT.md#duetopenfolder--open-a-workspace)).

Two rules connect tickets and workspaces. Backend (`services/tickets/model.py`) and Extension (`core/workspaces.ts`) apply the same ones; the Extension computes them from the registry and from paths, without asking the Backend, because a window labels itself before Backend answers.

| Rule | What it says |
|------|--------------|
| **Tickets workspace** of a workspace W | W when its `ticket-code` is a code of its own; for `inherit` (W is a desk), the nearest ancestor by `parent_id` with a code of its own — a desk or a workspace without a code in between is skipped and is never a tickets workspace; no such ancestor is a configuration error that names W; no `ticket-code` — W has no tickets |
| **Owner** of a ticket | The workspace on whose shelf the ticket folder lies: the folder above the nearest `work/`, `backlog/` or `archive/` up its path. Backend finds it by the code of the number |

So a desk lists, creates and works on the tickets of its tickets workspace: `tickets(workspace="DuetDev")` lists DuetLab's tickets, and `new_ticket(workspace="DuetDev")` creates a `DUE` ticket in DuetLab with `additional-workspaces: ["@DuetDev"]`. With a parent, the ticket inherits instead unless given an explicit list.

**Context and ownership.** Any workspace can participate in a ticket. That does not move the ticket, grant permission to create branches, or change which tickets appear in the window. `add_worktree` accepts only repositories declared by the owner or a desk inheriting its tickets. An agent installation is not a context workspace.

### Windows

Duet builds every window it opens by one of two rules, and the **first folder is always the workspace** whose system prompt, skills and working directory a session gets. Wherever Duet needs "the workspace of the window" — deploying instructions, the highlight in «Все воркспейсы», the ВОРКСПЕЙС panel, the chat's working directory, `orientation` — it takes the first folder; there is no "meta wins" rule. A folder already in the list is never repeated.

- **The window of a workspace W** — `DuetData/workspaces/{W}.code-workspace`: W; then its tickets workspace when that is not W (W is a desk); then the repos of W in `git_repos` order; then, when W is the meta workspace, the folders of the other root workspaces in tree order and `DuetData`. The window of DuetDev is «DuetDev, DuetLab, the repos of DuetDev». A workspace without repos gets a file too — the file is where the color of its window lives.
- **The window of a ticket T** — `DuetData/workspaces/{Owner}/{Ticket folder}.code-workspace`: the owner first, the ticket folder second, then the ticket's additional workspaces in order, the repos with each worktree of T's branch right after its main clone (the worktree of a repo none of them declares after the last repo), and the additional folders of a meta owner. The repos follow the rule of `orientation`: each additional workspace brings the nearest non-empty `git_repos` up its tree, and a ticket without any takes those of the owner. A ticket of DuetLab without additional workspaces — «DuetLab, T, repos of DuetLab»; with `"@DuetDev"` — «DuetLab, T, DuetDev, repos of DuetDev». An address that leads nowhere is left out with a warning. A change of `additional-workspaces` keeps the file's path, color and tabs.

For the Extension (window identity, Корзина, «Рабочая папка», the chat chooser), a window's identity comes from the workspace file it was opened by, not from its folders: a window opened by a ticket's file under `DuetData/workspaces/{Owner}/` is that ticket's window, and a window opened by `{W}.code-workspace` is the workspace window of W whatever folders the user adds to it. `orientation` does not see the file: it takes an explicit `ticket`, or the first ticket folder anywhere in `additional_folders`, whoever owns it, as the ticket of work ([Orientation](#orientation)). So an agent may work on a ticket in a window the Extension treats as a workspace window. Missing clones are fetched before a window opens. The first folder is the default cwd for terminals and the anchor for file pickers, so the workspace's Drive folder (and its `INDEX.md`) anchors the session. The former `workspace_config.primary_folder` knob was removed in v4 (its migration drops the field). Builders and window behavior: [extension COMPONENT.md → Workspace Files](../packages/extension/spec/COMPONENT.md#workspace-files).

### Invariants

These rules must hold across the system. Violating any of them means the data is corrupted.

**`root_workspace_folders` is an ordered list — order is load-bearing in two ways.**

1. **Position 0 = meta workspace (structural invariant).** Exactly one workspace in `entities.db` has `meta=1`, and it is the first element of `root_workspace_folders`. The state «list non-empty, no meta» is impossible — neither through Host UI (drag-to-position-0 is the only re-meta mechanism, the crown icon on `DuetPathsPage` is a read-only indicator) nor through direct edits to `settings.json` or `context.json` (Host's startup migration restores the invariant on the next sweep via atomic two-phase commit, see [`host/spec/COMPONENT.md` § Root Workspaces](../packages/host/spec/COMPONENT.md#root-workspaces)).
2. **List order = display order across all UI.** Backend's `/workspaces` response delivers root workspaces in this order; Extension's «Все воркспейсы» view preserves it without re-sorting. Non-root siblings are sorted alphabetically by `name`. The user controls display order via drag-to-position in Host's wizard, which writes back to `settings.json` and atomically rewrites both the order and the `meta` flags. Direct edits to `settings.json` are normalized on next Host start.

**Single-writer for config files.** Host is the only writer of `settings.json` and `{machine}.json`. Backend and Extension only read. Adding/removing/reordering root workspace folders, creating `@alias` mappings — all flows go through Host UI. Extension has no write path to these files; before any root workspace edit it directs the user to Host.

**Name uniqueness.** Entity names are globally unique. Conflict resolution by priority (lower number = higher priority):

| Type | Priority | Behavior on collision |
|------|----------|----------------------|
| workspace | 2 | Claims name; existing `reference_repo` gets suffixed |
| product_repo | 3 | Suffixed if collides with a `workspace` |
| reference_repo | 5 | Suffixed (`Name (1)`) — lowest priority |

When two workspaces collide on name (rare), the second-comer gets the `(N)` suffix.

**Manifest ownership.** Backend never writes manifests or a workspace's `INDEX.md`. Host owns all manifest upgrades (v1 → v2 → v3 → v4) and the self-heal of empty root workspace folders; wherever it creates a manifest for a root it first writes the `INDEX.md` frontmatter that names the workspace (`folder-type: workspace`, `name`), so a manifest never exists without a name. Backend folders with `version != 4` are silently skipped with an `unrecognized_manifest_version` warning. See [Schema Migration Policy](#schema-migration-policy).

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
├── workspaces/
│   ├── {Workspace}.code-workspace # window of a workspace: the workspace, its tickets workspace (for a desk), its repos; the meta workspace adds the other roots and DuetData
│   └── {Workspace}/               # one folder per workspace name
│       ├── {Ticket folder}.code-workspace   # window of a ticket the workspace owns, whether it opens there or in a desk (Extension writes, rebuilt on every open by button)
│       └── chatLaunches/          # agent chat launches of the windows on this workspace (folder 700, files 600; see Agent Chat Launch)
│           ├── .{id}.tmp          # a request being written (Extension)
│           ├── {id}.txt           # a pending request (Extension publishes it)
│           ├── _{id}.txt          # a request taken by the wrapper, with its `--- taken` and `result:` lines
│           ├── _expired_{id}.txt  # a request the button expired
│           ├── wrapper.log        # the wrapper's log: one block per launch, with all arguments and the whole environment
│           └── wrapper.log.1      # the previous log, once the log passed 512 KB (at most two files)
├── intents/
│   └── {program}/                 # one folder per program: vscode, vscodium, cursor… (`vscode.env.uriScheme`)
│       ├── windows/
│       │   └── {key}-{pid}.json       # window marker: a window Duet opened — key is a ticket number or @{workspace} (Extension writes)
│       └── active.json            # order of active intents, set by dragging (Extension writes)
│   └── bb/                        # focus tabs of the BB shell (Backend writes)
│       ├── tabs.yaml              # `pinned` and `active`: the tabs on the bar, in order; every other tab is in the Basket. `new-1` in `active` is a New intent tab, without a ticket yet; `newIntents` has the colors of those
│       ├── tabs.yaml.bad          # an unreadable `tabs.yaml`, set aside for the person to look at
│       └── {code}/{ticket}/       # one tab; the folder never moves, because BB environments and sessions refer to it
│           ├── tab.yaml           # `sectionId` (the BB section), `color`, `paused`
│           └── {agent}/           # the folder an agent's threads of this tab start in (deployed)
├── views/
│   └── work/                      # «Рабочая папка» view (Extension writes)
│       ├── tickets/{owner folder}/{number}.json      # what is expanded in a ticket, per machine
│       └── windows/{program}/{window key}.json       # settings of the view that belong to one window
├── backend/
│   ├── VERSION                    # installed backend version (written by Host)
│   ├── server.py                  # backend code (deployed by Host)
│   ├── claude_wrapper.py          # logic of the Claude wrapper (deployed by Host); Host copies it into a release in bin/
│   └── requirements.txt
├── bin/                           # the machine's Claude wrapper, installed by Host on every backend deploy (see Agent Chat Launch)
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
| `root_workspace_folders` | Backend | Ordered list of root workspace folders (`@aliases`). Order is load-bearing — see Invariants. Named `business_folders` in v1 and `root_context_folders` in v2; Host owns the startup migration, and Backend reads only the v3 name |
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
| `pythonPath`, `deployChannel`, `devBackendPath` | Host | Host-specific machine settings |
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

**Deploy-time `@`-paths share one grammar with the agents' alpha paths, but not the `@DuetData` and ticket heads.** The `skills` / `system_prompt` declarations use `@<head>/<rest>` resolved by `packages/backend/services/at_paths.py`, the same code the `resolve_paths` tool stands on — `<head>` is a **repo dir** under `DuetData/repos` (e.g. `@anthropic-skills.git`) or a **workspace name** (e.g. `@DuetLab` → that workspace's Drive folder), drawn from the Backend's internal hierarchy, not from `{machine}.json`. A `.` or `..` segment anywhere in the address is rejected, as is a target that leaves the matched root (a symlink out of it); `@DuetData` and ticket numbers are not accepted here; in legacy mode an unresolvable `@`-path is skipped with a warning (not fatal — deploy is best-effort per declaration).

**Agent alpha paths are resolved by the MCP tool `resolve_paths`.** It takes the `@<head>/<rest>` addresses agents write in notes, plans and chat. `<head>` is, in this order: `DuetData`, the machine's Duet data folder (`@DuetData/intents`) — the address orientation and the Intent Tab section give agents, checked first so no workspace can take the name over; a repo dir under `DuetData/repos` (`@Duet.git`), a workspace name exactly as registered in the entities DB (`@DuetLab`, `@МетаЛаб` — not the folder name `!МетаЛаб`; no aliases), or a ticket number (`@DUE009`, `@DUEX01`). A ticket resolves through its owner — the one workspace whose `INDEX.md` frontmatter declares the code as its own `ticket-code` (`inherit` is not a code, so a desk never owns tickets) — to the folder `<number>_*` wherever it lies inside that workspace's `work/` (active), `backlog/` (waiting) or `archive/` (closed), up to three grouping levels deep (`archive/202609/`, `archive/2026/09/`); so the short form stays valid when the ticket moves. Alpha paths keep their spaces and are always written in backticks. The tool answers in Markdown: the absolute path whenever one can be built (also for a file that does not exist yet, with the nearest existing folder), the ticket's type, number, state and owner workspace (with the archive month of a closed one), or the reason an address does not resolve and what to do — including the exact `ticket-code: XYZ` line to add to the frontmatter of the right `INDEX.md` when a code is not declared yet. Neither `@DuetData` nor ticket heads are part of the deploy-time alias space above: `skills` / `system_prompt` declarations do not accept them. Backend detail: [backend COMPONENT.md → Alpha-path resolution](../packages/backend/spec/COMPONENT.md#alpha-path-resolution-resolve_paths). Decisions: DUE009 (`@DUE009/Решения.md`).

### Repository Naming

| Pattern | Meaning |
|---------|---------|
| `{alias}.git` | Main clone of a product (alias from `git_repos` or `reference_repos` name) |
| `{alias}.wt-{ticket number}` | Worktree of a ticket's branch, e.g. `Duet.wt-DUE054`: made by `add_worktree`, removed by `move_ticket` when the ticket is closed or shelved; its alpha path is `@Duet.wt-DUE054`. `@{alias}.git` always means the main clone. Backend detail: [backend COMPONENT.md → Ticket branches](../packages/backend/spec/COMPONENT.md#ticket-branches) |

Aliases from `git_repos` live in a global `{alias}.git` namespace shared with `reference_repos`. Manifest validation rejects within-manifest overlap.

**The identity of a clone on disk is its name.** The name `X` in `git_repos` or `reference_repos` means the folder `DuetData/repos/X.git`, and nothing else identifies it:

- **One name, one address, several manifests** — one shared clone. A workspace may work on the products of other workspaces, so several workspaces declaring the same repo is normal work: the scanner registers the repo once and reports nothing. Addresses are compared ignoring a trailing `/` and `.git`.
- **One name, different addresses** — a real conflict over one clone folder: `repo_collision` scan error.
- **One address under different names** — separate, independent clones. There is no canonical name per address.

**Manifest alias vs. Duet-ontology slug.** The key in `git_repos` (e.g. `"Duet"`) is the **github repo name** — short, user-facing, no `.git`. Everywhere this product surfaces inside Duet — the clone folder (`DuetData/repos/Duet.git/`), `product_repo.name` in DB, the alpha path and the orientation line (`` `@Duet.git` ``) — uses the derived slug `{alias}.git`. The `.git` suffix is added by backend during derivation; it is **not** stored in the manifest.

## Cross-Component Contracts

### Backend Spawn & Version Flow

```
Host (app.getVersion())
    │ deploy.ts → writes DuetData/backend/VERSION
    ▼
Backend (reads VERSION → returns via /health)
    │
    ▼
Host (isDeployNeeded: app version > deployed → redeploy)
Extension (checks /health → detects when backend is up)
```

- **Host** is the single owner of backend process lifecycle (start, stop, health).
- `spawn(venvPython, [server.py], { stdio: ['ignore', 'ignore', 'pipe'] })` — attached child (no `detached`, no `unref`), dies with Host. stderr piped during startup for diagnostics; closed once `/health` confirms ready.
- Auto-start on Host startup (when ready + deployed). Auto-start after deploy. Stop on Host quit.
- **Extension** checks `/health` once on activation (no polling). Port read from `DuetConfig/{machine}.json` (default 19680).
- Host writes its version to `DuetData/backend/VERSION` after successful deploy; Backend returns it via `/health`; Host checks for mismatch and redeploys on upgrade.

### Orientation

The MCP tool `orientation` describes the window a session was opened in and returns English Markdown. It serves sessions whose prompt is shared by windows of any ticket, as in VS Code. An agent started in a BB intent doesn't call it: the deploy has already written the context of the focus ticket into its prompt.

<a id="intent-tab-section"></a>**The Intent Tab section.** When an agent is deployed into a BB intent ([Deploy Instructions](#deploy-instructions)), its prompt ends with a section on the focus ticket. The ticket number alone decides what it says; the window, the agent and the working ticket don't. It combines the owner's ancestry with the ancestry of each additional workspace in order. It skips agent installations, merges shared ancestors, and places the ticket last under the owner. The user sees a context tree, absolute paths, products and references, the ticket and any errors, then the workspace entry points in tree order and the ticket entry point last. The section ends with the rule that a thread never leaves its agent's folder. The ticket that supplied an inherited list is not itself a reading assignment.

Products come from the nearest nonempty declaration on each selected path. References come only from the selected workspace. Only a known empty list selects the owner as a source. Bad links leave the usable context intact. An unknown ticket is reported in the section; inability to read the registry or enumerate the shelves fails the deploy into that folder. The section is as fresh as the last deploy into the folder: a change of the ticket's workspaces reaches new sessions with the agent's next launch in that intent or its next full deploy.

**Window.** `orientation(path, additional_folders, key, interpretation, ticket)`: `path` is the first folder of the window — the session's working directory — and `additional_folders` the window's other folders as the client lists them, in that order; the agent passes them as they are and leaves the analysis to Duet. `key`, `interpretation` and `ticket` are optional (see Calibration and the ticket of the window below). The answer is Markdown in English with absolute paths. It gives only the base — the user’s name, the paths of this machine and the entry points to read; what a workspace is for is written in those entry points.

Every answer starts with ``**User:** `<name>` `` (for example ``**User:** `Human` ``). The name comes from shared `settings.json.user_name`, read on every call without restarting Backend; an absent field defaults to `Human`. A configured value that violates the user-name rule fails with a configuration error rather than silently replacing the person. This additive optional field does not require a schema-version migration.

**User-name rule** — one rule, applied by Host on save (`core/config.ts`, `normalizeUserName`) and by Backend on read (`config.py`, `normalize_user_name`), in this order: (1) trim only U+0009–U+000D and U+0020 at both ends — not `trim()`/`strip()`, which disagree on U+0085, U+001C and U+FEFF; (2) 1–100 Unicode code points; (3) no code point of general category Cc, Cf, Zl or Zp (control and invisible characters, line and paragraph separators); (4) no backtick and no `<!-- message-roll:` (the roll record marker); (5) not the placeholder `User`. Inner spaces and non-Latin letters are fine (`Андрей Латышев`); U+00A0 is neither trimmed nor forbidden. Both implementations are pinned by the same example table in their tests.

Where the window's first folder lies decides the rest of the answer.

**At a registered workspace folder.** The first folder must be the workspace itself. A ticket folder or any other subfolder does not select its enclosing workspace. An ordinary workspace:

```
**User:** `Andrei`

**Paths:**
* `@DuetData` (path to DuetData): `/Users/me/DuetData`
* `@МетаЛаб` (root workspace folder): `/Users/me/Drive/!МетаЛаб`
* `@DuetLab` (active workspace folder — this session's system prompt and skills are deployed here): `/Users/me/Drive/!МетаЛаб/DuetLab`
* `@Duet.git` (git-repo): `/Users/me/DuetData/repos/Duet.git`
* `@cookbook.git` (reference repo, read-only): `/Users/me/DuetData/repos/cookbook.git`

**Ticket code:** `DUE`

**Next immediate steps:**
* Read root workspace entry point: `/Users/me/Drive/!МетаЛаб/INDEX.md`
* Read workspace entry point: `/Users/me/Drive/!МетаЛаб/DuetLab/INDEX.md`
```

A desk (`ticket-code: inherit`) is also told where its tickets live:

```
**User:** `Andrei`

**Paths:**
* `@DuetData` (path to DuetData): `/Users/me/DuetData`
* `@МетаЛаб` (root workspace folder): `/Users/me/Drive/!МетаЛаб`
* `@DuetLab` (tickets workspace — the tickets this workspace works on live here): `/Users/me/Drive/!МетаЛаб/DuetLab`
* `@DuetDev` (active workspace folder — this session's system prompt and skills are deployed here): `/Users/me/Drive/!МетаЛаб/DuetLab/DuetDev`
* `@Duet.git` (git-repo): `/Users/me/DuetData/repos/Duet.git`

**Ticket code:** `DUE`, inherited from `@DuetLab`: this workspace works on its tickets

**Next immediate steps:**
* Read root workspace entry point: `/Users/me/Drive/!МетаЛаб/INDEX.md`
* Read tickets workspace entry point: `/Users/me/Drive/!МетаЛаб/DuetLab/INDEX.md`
* Read workspace entry point: `/Users/me/Drive/!МетаЛаб/DuetLab/DuetDev/INDEX.md`
```

- The answer names, and asks to read the entry points of, in this order: the root workspace (`root workspace folder`, step `Read root workspace entry point`); for a desk, its tickets workspace (`tickets workspace — the tickets this workspace works on live here`, step `Read tickets workspace entry point`); and the active workspace (`active workspace folder — this session's system prompt and skills are deployed here`, step `Read workspace entry point`). The ticket owner is added when it is not already listed, then the ticket's additional workspaces (step `Read additional workspace entry point`), whose repos follow the workspace's own. A root workspace that is itself active is labelled `active root workspace folder — this session's system prompt and skills are deployed here`, with the single step `Read root workspace entry point`. A workspace that fills two roles is listed once with both labels joined by `; ` — a desk whose tickets workspace is the root gets `(root workspace folder; tickets workspace — …)` and no separate tickets workspace step.
- Other intermediate ancestors are never named nor read — neither the ones between the root and the workspace nor a desk or code-less workspace between a desk and its tickets workspace: the entry points carry what they say.
- Repos are the active workspace's `git_repos`, then its `reference_repos`, in manifest order, at the expected clone path whether or not the clone exists yet.
- A workspace's entry point is `INDEX.md`; README is never a workspace fallback.
- `Ticket code` is given so the agent can call the ticket tools (`tickets(code="DUE")`): the workspace's own `ticket-code`; for a desk, the code of its tickets workspace with the `inherited from` wording above; for `inherit` with no ancestor that has a code of its own, `` **Ticket code:** Error: this workspace has `ticket-code: inherit`, but no workspace above it has a ticket code of its own, so it has no tickets. Ask the user to fix the `ticket-code` in its `INDEX.md`. `` A workspace without `ticket-code` has no such line. The tools themselves are not named here: they come with the MCP connection.
- **The meta root workspace** (`meta: true`) — the session is opened in its own folder — gets one more section between the code line and the steps, because it manages the other roots. One line per other root workspace, in `root_workspace_folders` order; the entry point is named by file name only and is not a step. A workspace under the meta workspace is not meta and gets no such section.

```
**Other root workspaces** (this root workspace is meta: it manages the others):
* `@МетаЛаб`: `/Users/me/Drive/!МетаЛаб` — entry point `INDEX.md`
* `@СЕМЬЯ`: `/Users/me/Drive/!СЕМЬЯ` — no entry point
```

**The ticket of the window.** `additional_folders` are walked in order, and the first ticket folder among them is the window's ticket; folders before it that are no ticket folders (repos, worktrees) are skipped, and none after it is read. A folder names a ticket when its name parses as a ticket number (`DUE063` or `DUE063_*`), it lies on a `work/`, `backlog/` or `archive/` shelf (up to three grouping levels, `archive/202611/…`) of a registered workspace, and the number's code is that workspace's own `ticket-code`.

**Any ticket in any workspace.** In a workspace window the ticket is the ticket of work whoever owns it: a `DUE` ticket in a `@Genesis` window, or a ticket of another root in the meta workspace, gets its ticket section and its entry-point step like a ticket of the window's own tickets workspace. When the owner is not already among the listed folders, it gets a path line `(ticket owner workspace — the ticket of work lives here)` and a step "Read ticket owner workspace entry point" before the ticket's, because the owner's entry point holds the rules for its tickets. A first folder that is no workspace folder — a repo, a ticket's worktree, outside Duet — allows no ticket of work, whichever way the ticket is passed; the answer ends with one line, ``Ticket `@DUE063` is no ticket of work here, because this folder is no workspace folder: open a workspace to work on it (its owner workspace is `@DuetLab`); `tickets(number="DUE063")` gives its card.``

An explicit `ticket` wins over the window's; when both are given and differ, one line before the ticket section says so: ``**Note:** the window's ticket folder is `@DUE062`, but `ticket` names `DUE063`; this answer is about `DUE063`.``

With a ticket, the steps end with `Read ticket entry point`, and a ticket section follows the answer, before calibration. In the window of DuetDev with `DUE063` second, the desk answer above becomes:

```
…
* Read workspace entry point: `/Users/me/Drive/!МетаЛаб/DuetLab/DuetDev/INDEX.md`
* Read ticket entry point: `/Users/me/Drive/!МетаЛаб/DuetLab/work/DUE063_DeskWorkspace/INDEX.md`

**Ticket:** `@DUE063` DeskWorkspace — project, in work. Owner workspace: DuetLab.

**Additional workspaces:** `@DuetDev`.

**Folder:** `/Users/me/Drive/!МетаЛаб/DuetLab/work/DUE063_DeskWorkspace`

**Branch:** `DUE063_DeskWorkspace`
* `Duet`: `@Duet.wt-DUE063` — `/Users/me/DuetData/repos/Duet.wt-DUE063`
```

- The owner DuetLab is already named as the desk's tickets workspace; in a ticket window of the owner itself it is the active workspace.
- The state reads `in work`, `in backlog` or `closed (archived)`. The additional workspaces, their source if inherited, and any diagnostics follow when there are any.
- The section ends with the branch block (backend COMPONENT.md → [Ticket branches](../packages/backend/spec/COMPONENT.md#ticket-branches)) or with ``No branch: work on this ticket goes to `main` in the main clones (`@<repo>.git`).`` A ticket that can't be found gives `**Ticket:** Error: …` in that section; the rest of the answer stays.

**Inside `DuetData/repos`.** The repo and the workspaces that declare it. A repo never chooses a workspace, because several may declare it.

```
**User:** `Andrei`

Not a workspace folder: this path is inside a git-repo.

**Paths:**
* `@DuetData` (path to DuetData): `/Users/me/DuetData`
* `@Duet.git` (git-repo): `/Users/me/DuetData/repos/Duet.git`

**Declared by:**
* `@DuetLab` (workspace folder): `/Users/me/Drive/!МетаЛаб/DuetLab`
* `@Reader` (workspace folder, read-only reference): `/Users/me/Drive/!МетаЛаб/Reader`

**Next immediate steps:**
* Read git-repo entry point: `/Users/me/DuetData/repos/Duet.git/README.md`
```

`Declared by` reads `no workspace declares this repo` when none does; the step is omitted when the repo has no `README.md`.

**Inside the worktree of a ticket** (`DuetData/repos/Duet.wt-DUE054`). The same answer, opened by `Not a workspace folder: this path is inside the worktree of a ticket.`, with the worktree as its own line, `` `@Duet.wt-DUE054` (worktree of ticket `@DUE054`) ``, the main clone beside it as `` `@Duet.git` (git-repo, the main clone on `main`) ``, and the worktree's `README.md` to read.

**Inside a root workspace folder that has no registered workspace** (the root has no valid manifest, or the first scan has not finished). ``Not a workspace folder: this path is inside a root workspace folder, but no workspace is registered for it. Run `scan` and call `orientation` again.``

**Anywhere else.** `Not a workspace folder: this path is outside Duet.`

**Calibration.** A workspace's system prompt may ask its sessions to send their own reading of it with the `orientation` call, as two optional arguments: `key`, a value the prompt names, and `interpretation`, the session's reading in its own words. The common reading lives beside the prompt's source, in `<prompt stem>-calibration.md` next to the selected source (`system_prompt` or `agent.sysprompt`): frontmatter `key`, and the body, the common reading in Markdown. It is read from the source on every call, so editing it needs no deploy. The calibration file is found from the workspace of `path`.

- No `interpretation` and no `key` (or blank ones): the answer is exactly the one above.
- An `interpretation` is echoed at the end of every answer, under `**Your interpretation, as sent:**` as a quote, so the user can read it: tool arguments are not shown in the chat, the result is.
- The common reading follows, under `**The common interpretation:**`, only when the `key` matches the calibration's, compared without regard to case, surrounding spaces or Unicode form, and an `interpretation` was sent. A matching key with no interpretation gets one line asking for it; a key that does not match changes nothing, so it gives no sign that a key exists.
- Duet does not judge the reading: it compares the key and returns the prepared text. A workspace without a selected prompt, a prompt without a calibration file, or a file without a `key` or a body gives no common reading.

[Deploy Instructions](#deploy-instructions) picks the workspace by the same folder → workspace rule, applied to the first folder. The exact texts are pinned by `packages/backend/tests/test_orientation.py`; backend internals: [`packages/backend/spec/COMPONENT.md` → Orientation](../packages/backend/spec/COMPONENT.md#orientation).

### Deploy Instructions

A workspace can declare per-workspace AI artifacts that Duet materializes into its Drive folder. The Extension calls `POST /deploy-instructions` with the window's first folder (on activation, on workspace-folder change, and on `duet.refresh`); the Backend deploys for the workspace that the path leads to, by the [Orientation](#orientation) rule — the window's first folder is the session's working directory, from which the session reads its prompt and skills. Idempotent (atomic writes + prune), so safe to call on every trigger; Host is not involved. An agent is installed into its own folder and into its folders in the BB tabs on the bar of this machine, `DuetData/intents/bb/<code>/<ticket>/<agent>`. A tab in the Basket is updated when it comes back. In a tab's folder the prompt ends with the [Intent Tab section](#intent-tab-section) of that ticket; in the agent's own folder it has none. Duet Shell asks for a deploy into the tab before every launch and starts the thread in the folder it returns; an agent that does not build does not start. Agents deploy through the MCP tool `deploy_instructions` with the same `workspace_path` and the same report. The path is absolute or an alpha path (`@DuetDev`, `@DUE062/design.md`), resolved as `resolve_paths` resolves them. When it does not resolve, or leads to a repo folder or outside every root workspace, the answer is `{ status: "unknown", reason: "not_a_workspace_folder" }`.

| Component | `context.json` field | Target | Behavior |
|-----------|---------------------|--------|----------|
| Skills | `skills` (list of `@`-paths) | `<workspace>/.claude/skills/<name>/` + `<workspace>/.agents/skills/<name>/` | Duet-managed in both targets: deploy the declared set, prune the rest. A pruned dir is **backed up** into `<target>/.pruned/<name>` first. Deployed files are read-only (`0444`, or `0555` when the source file is executable) — the tree is Duet's, so the source is the thing to edit; directories stay writable. The root `SKILL.md` is the one file that is not a byte copy: the Duet banner (`AUTO-GENERATED by Duet from <@-path>`) is inserted right after its frontmatter, so an agent that opens the deployed file knows which source to edit. It also carries the skill's [changeset version](#changeset-version). The skill's test suite, eval set and dev caches (directories `tests`, `evals`, `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, at any depth) are not deployed. `.claude/skills/` is read by Claude Code, `.agents/skills/` — by the clients that follow the cross-client convention. Absent key → no-op; present (even `[]`) → manage |
| System prompt | `system_prompt` (one `@`-path) | Claude Code: `<workspace>/.claude/agents/<name>.md` + `agent` in `<workspace>/.claude/settings.json`. Codex: `<workspace>/.codex/duet-instructions.md` + `model_instructions_file` in `<workspace>/.codex/config.toml`. Antigravity: `<workspace>/.agents/agents/<name>/agent.md` | One Markdown prompt is the single source for three clients; details in [System prompt](#system-prompt-system_prompt) below. Absent key → withdraw what Duet deployed earlier |
| MCP servers | `mcp_servers` (object) | Claude Code: `<workspace>/.mcp.json`. Codex: `[mcp_servers.<name>]` in `<workspace>/.codex/config.toml`. Antigravity: `<workspace>/.agents/mcp_config.json` | Exactly the declared set in every client; details in [MCP servers](#mcp-servers-mcp_servers) below. Absent key → no-op; present (even `{}`) → manage |

**The deploy never follows a symlink in the workspace folder.** Nothing is written, replaced, moved, pruned or deleted at a path that is a symlink or passes through one — a skills target, a deployed skill or anything inside it, a `.pruned` backup, a prompt file and its `.bak`, `.claude/settings.json`, `.codex/config.toml`, `.mcp.json`, `.agents/mcp_config.json`, and the directories on the way to them. A directory that holds a symlink is neither removed nor moved, so a skill holding one is not pruned to `.pruned` and is not replaced by a file of the same name, and every temporary file is created under a fresh name rather than at a fixed path that could already be a link. A symlink there can lead out of the workspace, for example into another workspace whose generated files carry the same banner, and replacing or deleting the link would destroy something the user made. Each such symlink is left as it is and reported once in the response's `errors`; the rest of the deploy goes on, except that a client's key is not pointed at a prompt file the deploy could not write: the key stays as it was. Only the paths the deploy works on are checked, not the whole folder, and a symlink among the agents in `.claude/agents/`, a folder of the user's, is skipped without a report.

Workspace rules are read from `INDEX.md` after `orientation`; they are not copied into client instruction files. `@`-paths resolve over repos ∪ workspace folders — see [@Alias Resolution](#alias-resolution). Implementation: `packages/backend/services/deploy_instructions.py`, `services/at_paths.py`. The deploy neither writes nor removes workspace instruction files such as `CLAUDE.md` or `AGENTS.md`.

#### Changeset version

A workspace can keep change files, which record what changed in its agent and why. The deploy names the last one in the banner of each system prompt and skill it affects. After a deploy, an agent compares that version with the one in its conversation to find the change files that are new to it.

```
<!-- AUTO-GENERATED by Duet from @Example/skills/boot — edit the source, not this file; changeset: 2026/11/30/1738_RebootCommand -->
```

A change file is `<workspace>/instructions/changeset/YYYY/MM/DD/HHMM_Name.md`, where `<workspace>` is the one being deployed and `Name` is in CamelCase, in Latin letters and digits. The date and time are when the file was created. Its frontmatter has two required fields:

```yaml
timezone: America/Vancouver   # full name of the time zone of the time in the path
affects:                      # entities that changed, by their deployed names
  - agents/Example            # the system prompt
  - skills/boot               # SKILL.md
  - skills/boot/reboot        # a module of the skill
```

- **Each entity has its own version.** The version is the path of the last change file that affects the entity, relative to `changeset/` and without `.md`. A change to a module counts as a change to its skill. A change file that doesn't affect the system prompt leaves its deployed text as it is, so the prompt cache stays valid. All three clients get the same version. Only system prompts and `SKILL.md` carry one; module files don't.
- **No version, plain banner.** The banner has no `; changeset: …` when no change file affects the entity.
- **Order.** The last change file is the one created latest, with time zones taken into account. Files created at the same time are ordered by path.
- **The version depends only on the change files that exist.** The deploy doesn't look at earlier copies. Deleting a change file that is the current version moves the version back to the previous file, or removes it.
- **Errors.** Every change file is checked before anything is written, in both modes. Any error fails the whole deploy of the workspace with the file and the reason: a path of another form, an impossible date or time, an unreadable file, invalid frontmatter, a missing or unknown `timezone` or one that is an abbreviation, an `affects` that is empty or has an invalid entry, or a symlink. The MCP tool returns an error, and HTTP returns 422 / `AGENT_BUILD_ERROR`. An entry that matches nothing deployed is valid, because after a rename `affects` lists the old name too. Names that start with a dot, `Icon\r`, `desktop.ini` and `Thumbs.db` are skipped.

#### Workspace agent

Ordinary workspaces use `system_prompt` and `skills`. They cannot declare `agent`, even as null. Without a prompt declaration Duet withdraws its previous prompt; an absent `skills` leaves installed skills alone. An empty list manages an empty set. `mcp_servers` is independent of workspace type.

An agent workspace declares `workspace_type: "agent"` and exactly one `agent`. Its name must match the registered workspace name from INDEX.md, and its `workspace` must point to that workspace. Top-level `skills` and `system_prompt` are forbidden, even as empty or null values. A conflicting manifest is rejected rather than silently selecting a different deployment. Here is an example for a workspace named Editor:

```json
{
  "version": 4,
  "workspace_type": "agent",
  "agent": {
    "name": "Editor",
    "workspace": "@Editor",
    "sysprompt": "@Editor/instructions/editor.md",
    "boot-skill": {
      "path": "@Editor/instructions/onboarding.md",
      "modules": ["@Editor/instructions/helpers"]
    },
    "skills": []
  }
}
```

The name, workspace, prompt template and boot template are required. Both lists default to empty. The rendered prompt name must also match the workspace name. Templates and modules may still reference shared sources in other workspaces. The boot template filename, minus `.md`, names the skill folder: `onboarding.md` installs as `onboarding/SKILL.md`. The rendered skill needs the matching lowercase skill name, a description and a nonempty body. The rendered prompt follows the same rules as a `system_prompt` source. Ordinary skills are copied, not rendered.

Templates see the complete JSON object as `agent` (including custom fields) and the ordered `boot_modules` list. Each row contains the module directory's `name`, the installed entry's relative `path` and the author's `read_when`. A module can live anywhere addressed by a deployment alpha path. Its required `main.md` has a YAML header with a nonblank string `read_when`; its rendered body is installed as `references/<name>.md`. Files under `references/` and `scripts/` are copied with their relative paths under the corresponding `<name>/` subdirectory; empty asset directories and development cache directories are not installed. Other entries, including `parts/`, `tests/` and `spec/`, are not copied.

Mustache partials use explicit filenames, either alpha paths or names relative to the including file, never the server's working directory. Duet reads the whole static include graph, rejects cycles, strips a partial's leading YAML header and renders its body in the caller's context. The two root templates retain their rendered headers. Use double braces for HTML-escaped text and triple braces for literal Markdown. Unknown evaluated names fail; a present false, null or empty collection is not a missing name.

Build errors leave every client file unchanged. Install errors, including an unusable target or client config, can leave a partial update. Both are MCP errors, not successful reports with warnings. The HTTP endpoint returns `{error, code}`: 422 / `AGENT_BUILD_ERROR` or 500 / `AGENT_INSTALL_ERROR`. Successful reports add `mode` (legacy or agent) and `notes` to `deployed`, `warnings` and `errors`. In agent mode `warnings` holds only the skipped entries of `mcp_servers`, which never stop the deploy. Open the Duet Backend output channel for automatic deploy diagnostics.

#### System prompt (`system_prompt`)

The source is one Markdown prompt with optional frontmatter and stays the only thing to edit; every deployed file carries the `AUTO-GENERATED by Duet` banner with the prompt's [changeset version](#changeset-version). `<name>` is the source's frontmatter `name`, else its file stem (`\w[\w.-]*`).

- **Claude Code** — the agent `.claude/agents/<name>.md`, read-only (`0444`), selected by `agent` in `.claude/settings.json`. The agent is the system prompt of the main session; its body takes the place of Claude Code's standard prompt. Claude Code silently runs its standard prompt when the agent's file has no `name` or `description`, so Duet always writes both, as quoted text (a missing description is the name). Duet also ensures `mcp__bb-bridge__update_environment_directory` is present in `disallowedTools` (merging with a comma-separated string or string list when the source already declares `disallowedTools`, and rejecting other shapes), so BB's environment-moving tool is hidden from the session without dropping the author's restrictions; outside BB the entry is ignored. The author's other fields follow exactly as they are written in the source. Claude Code applies some of them to the main session, such as `model` and `tools`. `keep-coding-instructions`, which agents don't use, and Duet's own `duet-retired` are left out. The source's frontmatter is a plain block of fields; one that can't be carried over this way, such as a single `{…}` or a value that refers to a replaced field, makes the source invalid. The banner comes right after the closing `---`, then the source body as it is. Claude Code ends the frontmatter at the first `---`, even inside a value, so a source whose frontmatter would hold one is invalid. Unlike the workspace's agent, the user's own `outputStyle` is not replaced: Claude Code adds it to the agent.
- **Codex** — `.codex/duet-instructions.md`, read-only (`0444`): the banner and the source body without the frontmatter, since Codex sends the whole file to the model. `model_instructions_file = "duet-instructions.md"` selects it, relative to `.codex/`. Codex loads a project `.codex/config.toml` only for a project it trusts, and finds it only from the project root — a directory with `.git`, else the launch directory itself (`.codex/` is not a root marker). Workspace folders on Drive have no `.git`, so this applies only when Codex is launched from the workspace folder; from a subfolder the deployed file is invisible.
- **Antigravity** — a project custom agent at `.agents/agents/<name>/agent.md`, read-only (`0444`). Antigravity has no project-level replacement of its default agent's prompt, so the custom agent is how a prompt reaches it. The frontmatter is Duet's: `name` and `description` from the source; `mainAgent: true` and `subagent: false`, because the prompt is written for a whole session, not for another agent's subagent; `inheritMcp: true`, so the Duet MCP server stays available; `excludeDefaultComponents: true`, so the agent's body is the whole prompt; and a fixed `tools` list, because the default prompt sections and built-in tools are left out with the rest. The body is the source body after the banner. Unlike in the other two clients, the agent is **not** the default of a session in the folder: a session runs it when started with `agy --agent <name>` or switched to it with `/agents`. Antigravity offers no setting that makes a custom agent the default.
- **What a prompt must carry.** The deployed prompt is all Duet gives a session besides its skills and MCP servers. A prompt for a workspace carries the orientation and memory rules it needs, for example by including `duet-core`; there is no separate generated workspace-instruction channel. In a BB intent Duet adds the [Intent Tab section](#intent-tab-section) to the end of the same prompt, in all three client files.
- **Whose file.** A prompt file is Duet's when the banner opens its body: the first line after the frontmatter, or of the file when there is none. The phrase elsewhere in a file proves nothing, since a prompt may quote it. Hand-written files are never removed; one at a generated path is backed up to `<name>.bak` once before the first overwrite.
- **Shared config files.** `.claude/settings.json` and `.codex/config.toml` are also edited by the user, so Duet edits only its own keys (`agent`; `model_instructions_file`, and the `mcp_servers` tables when the manifest declares `mcp_servers`) and keeps everything else. A file that does not parse, or a TOML layout a line edit cannot handle, is left untouched with a warning.
- **Order.** A client's prompt file is written first and its key second, so a key never names a file that is not there. The deploy sets the key over any earlier value.
- **Withdrawal.** When the key is absent, Duet drops `agent` if it names a Duet agent, and retires that agent; drops `model_instructions_file` if its value is exactly `duet-instructions.md`, and then removes the file unless the config still leads to it or can't be read; and removes its Antigravity agents, with their directory when nothing else is left in it. Ownership of the Codex key is its value, not its comment, because Codex's import of Claude settings drops the comments. A config file or folder left empty is removed. A declared but unresolvable or invalid source warns and leaves the current deployment as it is. A rename removes the previous Antigravity agent at once.

**Retired Claude agents.** A chat stays tied to its agent by name. When the file is gone, Claude Code silently falls back to its standard prompt at the chat's next context compaction. So when a renamed or withdrawn prompt leaves an agent behind, its file stays for 30 days. The deploy looks at the file the `agent` key named before the change. If that file is Duet's and has no mark yet, the deploy adds `duet-retired: YYYY-MM-DD` (the local date) to its frontmatter, and after the banner a notice with that date and the date of deletion, which asks the agent to tell the user once and suggest a new chat. A running chat sees the notice only after a compaction, since until then it replays the prompt it has recorded. Every deploy that installs or withdraws a prompt deletes the Duet agents directly in `.claude/agents/` whose date is at least 30 days old; a value that is not a date never expires. No other agent is marked, including a copy of a Duet agent under another name. Deploying a prompt under the old name again writes a fresh file without the mark. Two names that the disk treats as one file (`DuetDev` and `duetdev`) leave nothing to mark: the new agent has already replaced the old one. The Extension does not offer an agent with the field for a new chat.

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

An agent tile in the Claude card of the Extension's chat chooser (`duet.chats.open`) opens a new Claude Code chat tab that runs an agent of the window's workspace (`<workspace>/.claude/agents/<file>.md`, as `claude --agent <name>`). The Claude Code extension for VS Code cannot be given an agent, but it starts every `claude` through the program named in its machine-scoped setting `claudeCode.claudeProcessWrapper`. Duet puts its wrapper there and passes the agent to it in a file. Three components take part (DUE069):

- **Host** installs the wrapper once per machine on every backend deploy, into `DuetData/bin/`: an immutable release of `backend/claude_wrapper.py`, the launcher the setting names, and the description `claude-wrapper.json`. The wrapper is one per machine and shared by every VS Code fork, so no editor's extension installs it. A failed install is logged on the deploy screen and never fails the deploy.
- **Extension** points the setting of its own editor at the launcher when the setting is empty and the installed wrapper speaks its protocol. When the user presses an agent tile, it publishes a launch request into the window workspace's `chatLaunches/` folder, opens a chat tab, and waits up to 15 s for the wrapper's `result:` line. If no wrapper took the request in that time, it expires the request. If a wrapper took it but has not answered by then, the button waits 2 s more. The plain chat of the card («Обычный чат») is a launch of the same kind, with a request that names no agent: the Claude Code extension starts a tab's `claude` only after its open command has returned, so until the wrapper has answered the plain request, a tile pressed would hand its agent to the plain tab. The card therefore takes one press at a time, a plain one included, until its outcome. When the wrapper is not ready, the plain chat opens the tab without a request and holds the card only until the open command returns, at most 15 s.
- **The wrapper** (`claude_wrapper.py`, run by the launcher with the backend's `DuetData/.venv` interpreter: `bin/python3`, on Windows `Scripts\python.exe`) runs in front of every `claude` launch. For a new chat it claims the oldest valid pending request by rename and answers it with a `result:` line: `agent-added` with `--agent <name>` added, or `no-agent` for the plain chat's request, launching `claude` unchanged. For a resumed chat it adds the agent recorded in the session history (`${CLAUDE_CONFIG_DIR:-~/.claude}/projects/*/<session id>.jsonl`, read only). It logs every launch of a workspace window to `wrapper.log`, and any failure of its own launches `claude` unchanged.

**Processes.** On macOS and Linux the launcher and the wrapper each replace themselves (`exec`), so `claude` becomes the process the Claude Code extension started. Windows has no such replacement. There the launcher starts the wrapper as its child, inside a job object that ends the whole process tree when the launcher exits. The wrapper then runs `claude` as its own child and exits with `claude`'s exit code. Closing the chat tab therefore ends `claude` on every platform. The launcher starts `claude` itself only when the wrapper cannot run, and never after the wrapper has started.

Both the button and the wrapper find the launch folder from the window's first folder, which is the working folder of `claude`. That folder is a workspace when its `context.json` is a JSON object with a numeric `version`, and the launch folder is named by the `name` in its `INDEX.md`. Both read the name by the Extension's frontmatter rule, and both test suites assert the shared cases in `tests/shared/workspace-name-cases.json`. A name that cannot be one path segment gives no launch folder: the button refuses, and the wrapper launches `claude` unchanged without logging.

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

| File | Host | Extension | Backend | AI Agents |
|------|------|-----------|---------|-----------|
| `~/.org.ve68.duet` | **writes** | reads | reads | — |
| `DuetConfig/settings.json` | **writes** | — | reads | — |
| `DuetConfig/{machine}.json` | **writes** | reads (port) | reads (port, @aliases) | — |
| Workspace `context.json` manifests | **writes** (migrations, self-heal, a new root workspace) | reads from disk (only that the folder is a workspace) | reads (strict v4) | — |
| Workspace `INDEX.md` | **writes** frontmatter only — `folder-type: workspace` and `name` of a new root workspace, and `name`, `icon`, `ticket-code` moved out of a manifest upgraded from below v4; only fields that are missing, the body untouched | reads frontmatter from disk (`name`, `icon`, `ticket-code`) | reads frontmatter (scan: `name`, `icon`, `ticket-code`; live: `description`, and `ticket-code` for the ticket tools and `resolve_paths`); **writes** one line, a missing `ticket-code`, when the person assigns a code in the BB navigator | edit (the workspace's own rules) |
| `DuetData/backend/VERSION` | **writes** | — | reads | — |
| `DuetData/backend.log` | — | — | **writes** | — |
| `DuetData/data/entities.db` | — | — | **writes** | — |
| `DuetData/data/{scan,workspaces}.json` | reads (wizard, file watcher) | — | **writes** | — |
| `~/.posit/assistant/settings.json` | **writes** only the `mcpServers.duet` entry | — | — | reads (Posit Assistant) |
| `DuetData/workspaces/{Workspace}.code-workspace` | — | **writes** (on open of a workspace, by the rule of a workspace window — see [Windows](#windows)). The file also carries a `settings` block with the color of the window | — | — |
| `DuetData/workspaces/{Owner}/{Ticket folder}.code-workspace` | — | **writes** (whole file, by the rule of a ticket window, rebuilt on every open of the intent by button; never while a window has it open) | — | — |
| `DuetData/intents/{program}/windows/*.json`, `DuetData/intents/{program}/active.json` | — | **writes** (each window its own marker; any window removes dead ones and writes the order) | — | — |
| Ticket folders under `<owner>/work/`, `<owner>/backlog/` and `<owner>/archive/` | — | reads the listings of `work/` and `backlog/`, and `archive/` for ticket and parent lookups; asks the Backend through `POST /tickets/{action}` to create one (the «new ticket» button, passing the window workspace and name) and to move one between `work/` and `backlog/`; never creates, moves or deletes one itself | **creates** (`new_ticket`: the folder and its `INDEX.md`) and **moves** between shelves (`move_ticket`), for agents over MCP and for the Extension over REST; never deletes one | through the ticket tools only, never by hand |
| Ticket `INDEX.md` | — | reads frontmatter (`parent`, `ticket-type`, `routine-type`, `icon`, `git-branch-name`, `additional-workspaces`) | **writes** the frontmatter (line by line) and the title heading — the ticket tools | **write** everything below the frontmatter; the frontmatter only through the ticket tools |
| `DuetData/repos/{alias}.wt-{ticket}` (a ticket's worktrees) and the ticket branches in the main clones | — | reads (folders of the ticket window) | **creates** with `add_worktree`, **removes** when the ticket is closed or shelved (after checking the branch is ready) | work in them, by the rules of working in ticket branches |
| VS Code ExtensionContext.globalStorageUri/chat-preparations/*.json | — | **writes** local chat preparation IDs/phases and cross-window count reservations; no transcripts or client configuration | — | — |
| Ticket `Notepad.md` | — | **creates**; keeps its first-line heading (through the editor's document); the rest is the user's | **creates** a missing one (`prepare_ticket`); never changes one that is there | — |
| `<workspace>/.vscode/duet-intents.json` | — | **writes** (order of the bin, on drag only) | — | — |
| The program's `out/vs/code/electron-{browser,sandbox}/workbench/workbench.html` and `product.json` (inside the installed VS Code, VSCodium, Cursor, Positron, Antigravity IDE) | — | **writes** only on the «вкладки в заголовке» button: one `<script>` line marked `<!-- duet-titlebar -->` before `</html>`, and the checksum of `workbench.html` replaced in the text of `product.json`; taking the patch off gives both files back byte for byte. See [Extension → Title Bar tabs](../packages/extension/spec/COMPONENT.md#title-bar-tabs-due070) | — | — |
| VS Code ExtensionContext.globalStorageUri/titlebar/ (`loader.js`, `current.json`, `page-<hash>.js`), storageUri/titlebar.json and `DuetData/titlebar.lock` | — | **writes** (the page of the title bar and the handshake of the channel, only while the patch stands or on the button) | — | — |
| `<owner>/.vscode/duet-work-order/{number}.json` | — | **writes** (pinned rows of a ticket in «Рабочая папка»: on pin and unpin, on a drag among pinned rows, on a rename of a pinned row, on reset) | — | — |
| `DuetData/views/work/**` | — | **writes** (what is expanded per ticket; the view settings of a window) | — | — |
| Files and folders inside a ticket folder | — | on the user's act in «Рабочая папка» only: **creates**, **renames**, **moves** within the ticket, **copies**, **moves to the system trash**; never deletes for good, never reads content | — | create and edit (work rules, not the platform) |
| `DuetData/backend/claude_wrapper.py`, `DuetData/bin/claude-wrapper[.exe]`, `DuetData/bin/claude-wrapper.json`, `DuetData/bin/claude-wrapper-releases/<id>/` | **writes**: deploys `backend/claude_wrapper.py` with the backend; then on every deploy a release folder by rename when no complete release of the script's hash exists (a complete one is never rewritten), then the launcher, rebuilt every time, by rename, then the description; after all three succeeded, removes every release but the current and one previous (the one the description named before, else the newest other) and its own leftover temp files, renaming a release aside before deleting it and leaving a removal that fails for the next deploy | reads whether the launcher exists and the `protocol` of `claude-wrapper.json` | — | run the launcher (the Claude Code extension for VS Code, for every `claude` it starts) |
| `DuetData/workspaces/{Workspace}/chatLaunches/` | — | **writes** requests: creates the folder, writes `.<id>.tmp`, hard-links it to `<id>.txt` (never overwriting) and removes the temporary name, renames `<id>.txt` to `_expired_<id>.txt`, on every press removes the request files of every form (`.<id>.tmp`, `<id>.txt`, `_<id>.txt`, `_expired_<id>.txt`) whose deadline is more than 30 days old, never `wrapper.log*`; reads the `result:` lines of `_<id>.txt`; opens `wrapper.log` for the user | the Claude wrapper (`claude_wrapper.py`, a separate process, not the server) **writes** on a new chat: renames `<id>.txt` to `_<id>.txt` and appends its `--- taken` and `result:` lines, and only to a request it took; writes `wrapper.log` (creating the folder when missing) and rotates it to `wrapper.log.1` once it is past 512 KB, deleting the previous `.1` | — |
| `claudeCode.claudeProcessWrapper` in the user settings of each editor (VS Code, Cursor, VSCodium, …) | — | **writes** the path of `DuetData/bin/claude-wrapper[.exe]`, to the Global target only and only when the value is empty and the launcher is installed with the Extension's protocol; never changes another value | — | reads (the Claude Code extension for VS Code, which starts `claude` through it) |
| `<workspace>/.claude/agents/**/*.md` | — | reads frontmatter (`name`, `description`, `icon`, `initialPrompt`, `duet-retired`): the agent tiles of the chat chooser | **writes** the workspace prompt's agent, marks it when it retires, deletes it 30 days later; never touches another agent | read (Claude Code, the `agent` key or `--agent <name>`); the user and agents write their own |
| Workspace `<workspace>/.claude/skills/`, `<workspace>/.agents/skills/`, `.codex/duet-instructions.md`, `.agents/agents/<name>/agent.md`; with `mcp_servers` declared, `.mcp.json` and `.agents/mcp_config.json`; the `agent` key of `.claude/settings.json`, and the `model_instructions_file` key and, with `mcp_servers` declared, the `mcp_servers` tables of `.codex/config.toml` (key-wise — the rest of both files is the user's) | — | triggers `/deploy-instructions` | **writes** (deploy) | reads |

**Single-writer invariant** for `settings.json` and `{machine}.json` (see Invariants): Host is the only writer. Extension does not have its own write path to them; before any root workspace folder edit it must direct the user to Host.

**What the Extension writes.** Everything it writes belongs to opening windows: the window files of workspaces and of intents (tickets), the window markers and the order of active intents in `DuetData/`, and — in the workspace folder on Drive — the notepad of a ticket, the order file of the bin and the order file of a ticket's rows. It never writes a manifest, the `INDEX.md` of a workspace, or the frontmatter of a ticket: a new ticket and the move of a ticket folder between `backlog/` and `work/` are made by the Backend's ticket tools at its request. Apart from opening windows it writes for two views. «Рабочая папка» keeps what is expanded in `DuetData/views/work/` and, on the user's own act, creates, renames, moves, copies and trashes files inside a ticket. The Claude card of the chat chooser — its agent tiles and its plain chat — writes launch requests into `DuetData/workspaces/{Workspace}/chatLaunches/` and one user setting of the editor, `claudeCode.claudeProcessWrapper`, only when it is empty ([Agent Chat Launch](#agent-chat-launch)); that is a setting of the editor, not configuration of an AI client, so the rule that Host writes AI client files does not cover it. Files in DuetData are written through a temporary file and a rename, except a launch request: it is published by a hard link from its temporary file, which never overwrites, and each later change of its state is a rename. Files on Drive are written in place by a single write, because a sync client may turn a rename into a conflict copy. Contracts: [extension COMPONENT.md → Intents](../packages/extension/spec/COMPONENT.md#intents), [→ Agent chats](../packages/extension/spec/COMPONENT.md#agent-chats-due069).

The local chat chooser also writes preparation and number-reservation metadata under VS Code ExtensionContext.globalStorageUri. These machine-local files contain no transcripts or client configuration. Codex owns transcript persistence and reversible archival through its app-server protocol; Extension never edits those files directly. See [Extension → Local chat chooser](../packages/extension/spec/COMPONENT.md#local-chat-chooser-due051).

### Schema Migration Policy

Host owns auto-upgrade of all on-disk Duet schemas (settings.json, `{machine}.json`, workspace manifests). Backend never mutates config files or manifests and never migrates. **Strictness asymmetry:** Backend is a strict v4 reader for `context.json` — it validates `version: 4` explicitly and emits `unrecognized_manifest_version` for anything else. For `settings.json` and `{machine}.json` Backend does not validate the `version` field; it reads required fields by name (`root_workspace_folders`, `port`, etc.) and fails fast if their shape is wrong. Schema-version enforcement for these two files is Host's responsibility (migration sweep + critical gate). Implementation lives in Host: [`packages/host/spec/COMPONENT.md` → Schema Migrations](../packages/host/spec/COMPONENT.md).

**Migration chain summary:**

| Schema | File(s) | Target | Chain |
|--------|---------|--------|-------|
| settings | `settings.json` | v3 | v1 → v2 (rename `business_folders → root_context_folders`, add `version`); v2 → v3 (rename `root_context_folders → root_workspace_folders`) is done once by the DUE063 data migration `migrate.py`, not by Host — Host has no v2 → v3 step, so a v2 file is a critical error |
| machine | `{machine}.json` | v2 | v1 → v2 (add `version`) |
| manifest | `business.json`/`stream.json`/`product.json` → `context.json` | v4 | v1 → v2 (rename file, `root → meta`); v2 → v3 (`git_url` → `git_repos: {<name>: <url>}`); v3 → v4 (drop `workspace_config`). After the chain, for a file that started below v4: `name`, `icon`, `ticket_code` move into the `INDEX.md` frontmatter as `name`, `icon`, `ticket-code` with `folder-type: workspace` (only fields `INDEX.md` lacks; if it cannot be updated, the manifest is left untouched — `migration_failed`). A v4 file is never rewritten, even one still carrying `name`: moving those fields out of existing v4 manifests was the one-off DUE063 data migration, not Host's |

**Forward-incompatibility.** A future Duet version that bumps schemas beyond what this Host build supports (e.g. manifest v5) leaves the older Host with `version > MAX_SUPPORTED`:
- Settings/machine → critical → backend blocked → user must update Duet.
- Workspace manifest → per-workspace error → backend skips that workspace only.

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

**Important:** `electron-vite build` uses esbuild which skips TypeScript checks (`noUnusedLocals` etc.). Always run `npm run typecheck` separately.

**Release-before-commit rule.** Build scripts modify the working tree (`package.json` version bump, the same version in the root `package-lock.json`, `resources/BUILD_SHA`). The release commands MUST run before staging the commit so those edits are part of the same commit as the code changes. Sequence:

1. Make code changes; ensure `npm run verify` passes.
2. `cd packages/host && npm run release` (or `cd packages/extension && npm run vsix` for Extension).
3. Copy the artifacts into `DuetData/`: `packages/host/dist/Duet-{version}.dmg` and `packages/extension/dist/duet-{version}.vsix`. Always, on every release: the user installs Host and the Extension from there.
4. Commit: code + bumped `version` together — the package's `package.json` and the root `package-lock.json`, which the release script updates through `scripts/sync-lockfile-version.cjs` (`resources/BUILD_SHA` is gitignored — it ships inside the build, not in the commit).
5. Push — only when the user has said so in so many words.

Per-package build & release pipelines: each component's `Engineering` chapter. CI workflows: `.github/workflows/build-host.yml` (build artifacts for macOS/Windows/Linux on push to main if `packages/host/` changed), `.github/workflows/host-test.yml` (vitest on the same trigger; E2E disabled — monorepo symlink issues) and `.github/workflows/backend-test.yml` (the backend's pytest suite on macOS/Windows/Linux, on a push to any branch that changes `packages/backend/` or `tests/shared/`). No auto-publish — artifacts are downloaded manually from Actions → GitHub Release.
