# Host

Electron tray app that writes the pointer file, deploys backend to DuetData, and configures AI clients.

> Domain model (workspaces, manifests, invariants), pointer file, file ownership, cross-component contracts (backend spawn, schema migration policy): see [/spec/PRODUCT.md](/spec/PRODUCT.md). UI navigation and per-page contracts: see [UI.md](UI.md). This file documents what Host itself owns.

## Purpose

Host is the **single writer** of system configuration and the **owner of backend lifecycle**. Three responsibilities:

1. **Pointer + config.** Writes `~/.org.ve68.duet`. Writes and migrates `DuetConfig/settings.json` and `{machine}.json`. Writes and migrates workspace manifests (`context.json`) on disk and creates the `INDEX.md` frontmatter of a new workspace. Enforces structural invariants (meta workspace at position 0).
2. **Deployment.** Deploys backend Python code from bundled `extraResources` to `DuetData/backend/`, manages venv + dependencies, installs the machine's Claude wrapper in `DuetData/bin/`, writes `VERSION`, owns process spawn / stop / health monitoring.
3. **AI client integration.** Registers the Duet MCP server in Claude Code, Codex, Antigravity, Kimi Code, Posit Assistant and Claude Desktop. With the "Do Not Deploy Global Prompts" option off, also reads the platform session prompt (`DuetData/duet.md`) and writes it into the prompt-capable clients' config locations; with it on (the default), removes the prompts it deployed there.

Everything in this file describes how Host fulfils these three roles. UI surfaces (tray, wizard, pages) — see [UI.md](UI.md).

## Architecture

### Layers

| Layer | Responsibility | Files |
|-------|----------------|-------|
| `shared/` | Types crossing process boundary (IPC) + pure mappers | `types.ts` (single source of truth), `mappers.ts` |
| `core/` | Config, app state, deploy, Claude wrapper install, backend, AI clients, instructions, root workspaces, workspace files (manifest + `INDEX.md`), schema migrations, atomic JSON IO, wizard status, app registry | `config.ts`, `app-state.ts`, `deploy.ts`, `claudeWrapper.ts`, `backend.ts`, `ai-clients.ts`, `instructions.ts`, `root-workspaces.ts`, `workspace-index.ts`, `schema-migrations.ts`, `json-io.ts`, `wizard-status.ts`, `apps.ts` |
| `platform/` | Tray, autolaunch | `tray.ts`, `autolaunch.ts` |
| `main/` | Window, IPC handlers, lifecycle | `index.ts`, `window.ts`, `ipc-handlers.ts` |
| `preload/` | Bridge main ↔ renderer | `index.ts`, `index.d.ts` |
| `renderer/` | React UI | `App.tsx`, `pages/wizard/*.tsx`, `pages/apps/BackendAppPage.tsx`, `components/` |

### Engineering Principles

| Principle | Rule |
|-----------|------|
| **Thin shell** | `main/`, `platform/`, `preload/` — only wiring. All non-trivial logic in `core/`. If logic in shell grows beyond a one-liner → extract to `core/` |
| **No framework imports in core/** | `core/` has zero Electron imports. Testable with plain Node.js |
| **Shared types** | `shared/types.ts` is the single source of truth for all types crossing process boundary (IPC). Core modules re-export from shared. No type duplication |
| **Unit tests target core/** | Test pure `core/` functions directly. Shell code is tested only where it carries a contract — IPC handlers, preload channel mapping, tray update decisions, renderer effects (Behaviors → Idle) — with a minimal mocked `electron` module or jsdom; Electron's own behavior is never tested. The rest of the shell is validated by TypeScript + E2E |
| **Pure functions over state** | Prefer pure functions with explicit args over closures capturing module state |
| **Spec-driven** | Code + spec changes in same commit. Read `spec/` before changes, update after |

### AppState

Single source of truth for application status. Derived by `checkAppState()` reading pointer → checking fields → checking `existsSync()`.

| Status | Condition |
|--------|-----------|
| `no_config` | Pointer missing, or any of 3 required fields empty |
| `path_lost` | All fields present, but `duetDataPath` or `duetConfigPath` doesn't exist on disk |
| `ready` | All fields present AND both directories exist |

```
+----------------+
|   no_config    | ← pointer missing OR fields incomplete
+-------+--------+
        | user fills all 3 fields
        v
+----------------+
|     ready      | ← both paths exist on disk
+-------+--------+
        | folder deleted/moved
        v
+----------------+
|   path_lost    | ← fields set but paths don't exist
+----------------+
```

**Config interface:**

```typescript
interface Config {
  machine?: string
  duetDataPath?: string
  duetConfigPath?: string
}
```

Operations: `readConfig()` (returns `{}` if missing/broken), `writeConfig(config)` (JSON, 2-space indent), `getConfigFile()` (returns pointer path; `DUET_CONFIG_FILE` env overrides for tests).

**AppState extended fields** — beyond core status/path fields, exposes machine-config values needed by wizard pages:

| Field | Source | Purpose |
|-------|--------|---------|
| `pythonPath` | `{machine}.json` | Python interpreter path (wizard step 2) |
| `hasDevBackendPath` | `{machine}.json` | Controls DEV/PROD toggle visibility (wizard step 3) |
| `deployChannel` | `{machine}.json` | `'dev' \| 'prod'` (default `'prod'`) — controls whether deploy uses bundled resources or dev override paths |

Implementation: `core/app-state.ts:checkAppState()`.

### Single Instance

Host uses Electron `requestSingleInstanceLock()`. Second instance shows window of the first and exits.

## Surface

### IPC Channels

| Channel | Direction | Purpose |
|---------|-----------|---------|
| `app:get-state` | renderer → main | Get current AppState |
| `app-state-changed` | main → renderer | Push AppState when it changed (Idle contract); `showWindow()` also sends it on show |
| `dialog:select-folder` | renderer → main | Open system folder picker |
| `dialog:select-file` | renderer → main | Open system file picker |
| `config:save-pointer` | renderer → main | Save pointer file (partial updates supported — missing fields preserved). Creates default DuetConfig files when both `duetConfigPath` and `machine` are present. Calls `updateAppState()`, returns new AppState |
| `shell:open-path` | renderer → main | Open path in Finder/Explorer |
| `config:set-user-name` | renderer → main | Validate and save shared `user_name`; reject a critical migration state; update AppState and return it |
| `config:set-do-not-deploy-global-prompts` | renderer → main | Save the boolean `do_not_deploy_global_prompts` in `settings.json`; reject a non-boolean and a critical migration state; update AppState and return it. Configures no client |
| `config:set-deploy-channel` | renderer → main | Set deploy channel (dev/prod) in machine config; calls `updateAppState()`, returns new AppState |
| `config:get-backend-sources` | renderer → main | DEV backend sources: `{ current, sources }` — the main clone `devBackendPath` belongs to (`main`) and the worktrees of ticket branches beside it (`<alias>.wt-<ticket>`, labelled by branch), each by its `packages/backend` (`core/backend-sources.ts`) |
| `config:set-dev-backend-path` | renderer → main | Set `devBackendPath` in machine config to one of the listed sources (anything else is refused); calls `updateAppState()`, returns new AppState |
| `deploy:get-status` | renderer → main | Get deploy status |
| `deploy:start` | renderer → main | Start deploy (async). Broadcasts status + log events |
| `deploy:status-changed` | main → renderer | Push deploy status updates |
| `deploy:log` | main → renderer | Push deploy log messages |
| `python:detect` | renderer → main | Auto-detect Python 3.10+ (checks saved path first) |
| `python:validate` | renderer → main | Validate a specific Python path |
| `python:save` | renderer → main | Save `pythonPath` to `{machine}.json` |
| `backend:get-status` | renderer → main | Get backend status (stopped/starting/running/error) |
| `backend:start` | renderer → main | Start backend |
| `backend:stop` | renderer → main | Stop backend |
| `backend:status-changed` | main → renderer | Push backend status updates |
| `agents:get` | renderer → main | Return the stored agent status (`AgentInfo[] \| null`) — no detection, no side effects |
| `agents:refresh` | renderer → main | The "Check" button: detect again, store, refresh state; returns the stored status |
| `agents:status-changed` | main → renderer | Push the stored agent status when it changed |
| `agents:configure` | renderer → main | Configure all AI clients |
| `agents:fix-issue` | renderer → main | Fix specific agent issue (by `agentId` + `reasonCode`) |
| `root-workspaces:get` | renderer → main | Get resolved root workspaces (raw alias + absolute path + isMeta) |
| `root-workspaces:save` | renderer → main | Overwrite `root_workspace_folders` array in `settings.json` (used by remove/reorder); after save, enforces meta-required invariant |
| `root-workspaces:add` | renderer → main | Alias-aware add: in a folder without a manifest creates the new workspace's `INDEX.md` + `context.json` first (failure → error, root not added), creates `@<basename>` in `{machine}.json`, appends to `root_workspace_folders`, enforces meta-required invariant, runs the schema-migration sweep |
| `root-workspaces:scan` | renderer → main | Trigger `POST /scan`; for a `skipped` answer, return the last completed scan from `scan.json` when there is one |
| `root-workspaces:get-cached-scan` | renderer → main | Read cached `scan.json` from `DuetData/data/` |
| `root-workspaces:scan-changed` | main → renderer | Push the cached scan of the current DuetData (`null` when none) when it changed |
| `root-workspaces:get-cached-workspaces` | renderer → main | Read cached `workspaces.json` (workspace registry) from `DuetData/data/` |
| `migrations:get-status` | renderer → main | Get cached `MigrationResult` from last sweep |
| `migrations:status-changed` | main → renderer | Push `MigrationResult` after a sweep when it changed |

**Mutation contract:** `agents:configure`, `agents:fix-issue`, `agents:refresh` and config writers call `updateAppState()` after mutations to refresh the tray and publish changed state. Reads (`*:get*`, `agents:get`) never call `updateAppState()` and never publish (see Behaviors → Idle). `deploy:start` runs async deploy, broadcasts status + log events.

**Config defaults** (`ensureConfigDefaults(duetConfigPath, machine)`): creates `settings.json` (`{ version: 3, user_name: "Human", root_workspace_folders: [], timestampTZ: { id: "Z", value: "UTC" } }`) and `{machine}.json` (`{ version: 2, port: 19680 }`) only if files don't exist. Never overwrites. Implementation: `core/config.ts`.

**User name:** `readUserNameState()` exposes `settings.json.user_name` as `AppState.userName` plus `AppState.userNameError`: an absent field is the normal default (`Human`, no error), while a present value that breaks the rule is shown as `Human` with the violation in `userNameError`, because Backend refuses such a value and only Host can repair it. A `settings.json` whose root is not an object (a JSON primitive or an array) reads as absent settings (`readSettingsConfig()` returns `null`), so state reading never throws. Its repair is not this reader's job: the critical-migration banner reports it (a primitive or unparsable root as invalid JSON; an array root is read as a v1 file, which the schema migration cannot bring to v3). `saveUserName(unknown)` applies the shared user-name rule (`normalizeUserName`; the rule itself is in [/spec/PRODUCT.md → Orientation](/spec/PRODUCT.md#orientation)) and uses `setSettingsConfigKey` to preserve other settings. The IPC handler refuses to write while schema migration is in a critical state, like backend spawn. The renderer uses typed `setUserName` IPC and shows save errors; the existing settings watcher refreshes AppState after external edits. This is a shared personal preference, not a machine identifier or a new required setup step.

**Do Not Deploy Global Prompts:** `readDoNotDeployGlobalPrompts()` reads `settings.json.do_not_deploy_global_prompts` as `AppState.doNotDeployGlobalPrompts`. The option is on unless the stored value is exactly `false`, so a missing key, a missing file and a non-boolean all read as on, and `ensureConfigDefaults` does not write the key. `saveDoNotDeployGlobalPrompts(boolean)` writes it through `setSettingsConfigKey`. It is shared across machines like `user_name`. What it changes is in Behaviors → AI Clients.

**Machine config write** (`setMachineConfigKey(key, value)`): read-modify-write single field in `{machine}.json`. Throws if pointer incomplete, machine name invalid, or file missing/invalid JSON. `setSettingsConfigKey(key, value)` mirrors this for `settings.json`. Silent-recreate-from-`{}` paths are gone — they used to lose sibling fields (`timestampTZ`, `port`). Failures now surface to the UI so the user can re-run wizard step 1 (`ensureConfigDefaults`) to recover.

### Pages

Full per-page UX, sidebar status icons, wizard step list: see [UI.md](UI.md). High-level mapping:

| Tab | Pages |
|-----|-------|
| Settings (⚙) | 5-step wizard: Duet: пути → Python → Backend → Воркспейсы → AI Агенты |
| Apps (▶) | `app:duet-backend` — process card for Duet Backend |

### Tray

Full icon table and behavior: see [UI.md](UI.md). Severity-driven: tray icon reflects `maxSeverity(deploySeverity, settingsSeverity)` when `AppStatus === 'ready'`; otherwise forced to warning. Apps-tab severity appears next to the tab button in the sidebar but is **not** aggregated into the tray icon — the tray reflects setup + deploy state only. Severity model: see Behaviors → Severity Framework.

### Window Behavioral Contracts

| Behavior | Contract |
|----------|----------|
| Window close | Hides window, does NOT quit app |
| First run (no pointer file) | Shows window for onboarding |
| Status `path_lost` | Shows window (needs attention) |
| Status `ready` | Silent in tray, no window |
| macOS Dock | Hidden by default, visible when window shown |
| Second instance | Shows window of first instance, second exits |
| Production | Cmd/Ctrl+R reload disabled |
| External links | Opened in system browser (not in-app) |

## Behaviors

### Idle

**Norm.** Host does no self-sustaining work without an external event — no timers, no IPC, no file reads, no tray redraws — whether the window is visible, hidden or closed. Events are user actions, file-system watcher events, backend process events and Host's own operations (startup, deploy, configure). Host lives in the tray for days; any self-sustaining cycle drains the battery for as long as it runs. A past violation kept the main process at 100% CPU from the first time the window was opened until Host quit.

**How it is kept.**

- State channels (`app-state-changed`, `agents:status-changed`, `root-workspaces:scan-changed`, `migrations:status-changed`) are published only when the payload differs from the last one published (`createChangeGate` in `core/host-sync.ts`). `showWindow()` sends the full AppState on show, because a new window has no state.
- `updateTrayIcon()` skips an update whose icon and tooltip are what the tray already shows.
- Read handlers never call `updateAppState()` and never publish. Otherwise a renderer that re-reads on a push and a handler that pushes on a read form a loop.
- The renderer does not re-request data on every AppState update: an effect keyed on the whole `appState` object re-runs on each push. Each value is read once on mount and then followed through its own push channel. A targeted reaction to a specific input that changed (for example `BackendPage` re-reading the deploy status when `appState.deployChannel` changes) is fine: it ends after one read.
- Page status callbacks are stable and an unchanged report is ignored (Severity Framework), so the window settles after it loads.
- Background work started for an operation stops when the operation ends: `startBackend` aborts its `/health` polling once the backend is healthy or has exited.

Recompute and publishing live in `core/host-sync.ts` (no Electron imports, unit-tested); `main/index.ts:updateAppState()` reads AppState, manages watchers and calls `hostSync.recompute()`.

### Agent Status

Host owns the AI-client status (`AgentInfo[]`, `core/agent-status.ts`); the tray severity and the "AI Агенты" page both use the stored value, and the page never detects on its own. Detection is a check of Host's own setup, not monitoring. The status changes only:

1. when Host-owned inputs change — DuetData path, backend port, deployed backend `VERSION`, the "Do Not Deploy Global Prompts" option — including the first recompute after Host starts (one detection per launch). Toggling the option therefore re-detects at once, but only detects: client files change on the next configure;
2. when Host configures clients itself (startup auto-configure, post-deploy configure, "Настроить все"): the result is stored with the inputs captured before the operation; if they changed meanwhile, the snapshot is marked stale and the next recompute detects once for the current inputs;
3. after a successful `agents:fix-issue`;
4. on the "Check" button (`agents:refresh`).

The inputs are a refresh-policy key, not a full fingerprint: detection also reads `duet.md`, client config files and the bridge/venv. Host does not watch client files, so an edit made outside Host (by the user or a client update) shows only after "Check". This is deliberate: watching would trade a rare manual check for permanent background work.

### Deploy Service

Deploys backend from bundled resources to DuetData.

| Component | Source (extraResources) | Target | Method |
|-----------|------------------------|--------|--------|
| Backend | `backend/` | `DuetData/backend/` | Atomic swap (filtered): `.new` → rename → `.old` → delete |
| Claude wrapper | `DuetData/backend/claude_wrapper.py` (deployed above), `resources/claude-wrapper/launcher.cs` | `DuetData/bin/` | Immutable release folder + launcher published by rename + description (see *Claude wrapper* below) |

Platform instructions (`duet-core.md`) are product-bundled — they live inside the product at `packages/instructions/` (no external repo). In DEV mode `deployBackend()` copies `packages/instructions/*.md` (minus `README.md`) next to the deployed backend via the `copyPlatformInstructions()` helper; in PROD they ship via electron-builder.

**Deploy filter:** copy operations exclude dev artifact directories (`.venv`, `__pycache__`, `.pytest_cache`, `node_modules`, `.git`). Prevents copying dev environment when deploying from source (`devBackendPath`).

**Deploy channel:** when `deployChannel === 'dev'` in `{machine}.json`, deploy uses `devBackendPath` from machine config instead of bundled resources. Toggle via IPC `config:set-deploy-channel`. When the main clone has worktrees of ticket branches, the Backend page shows a «Ветка» dropdown under the DEV banner: `main` and the branches; choosing one sets `devBackendPath` to its `packages/backend`, and the next deploy takes the backend from there. If the chosen worktree has since been removed, the dropdown stays, shows «выбранная ветка удалена» and lets you pick an existing source (`shared/backend-source-choice.ts:showSourceChoice`).

**Version comparison:** uses `compareSemver(appVersion, deployed)` — strips build metadata per semver spec before comparing. Deploy only when app version is newer (not on downgrade or same version).

**PROD deploy guard:** when `deployChannel === 'prod'` and Electron is not packaged (`!app.isPackaged`), deploy checks if bundled backend exists. If not → throws human-readable error: "PROD-деплой недоступен в dev-режиме. Соберите приложение или переключитесь на DEV." Prevents cryptic "Backend source not found" errors in development.

**Flow:** PROD guard → VERSION check (semver) → skip if not newer → **stop backend** (POST `/stop` + grace sleep — no SIGTERM/SIGKILL because deploy has no process reference, see *Backend stop before deploy* below) → deploy backend (atomic swap; in DEV also copy platform instructions via `copyPlatformInstructions()`) → Python check → venv + pip → **Claude wrapper** (outcome logged, never fails the deploy) → write VERSION (only on full success).

**Claude wrapper (DUE069).** The Claude Code extension for VS Code starts every `claude` process through the program in its machine-scoped setting `claudeCode.claudeProcessWrapper`; Duet's wrapper adds `--agent <name>` to agent chats (the logic is `backend/claude_wrapper.py`, see the Backend spec; the launch protocol and the setting are the Extension's, see the Extension spec, *Agent chats*). The wrapper is one per machine, shared by every VS Code fork, so Host installs it on every deploy, into `DuetData/bin/`:

| Path | What |
|------|------|
| `claude-wrapper-releases/<release id>/` | `claude_wrapper.py` + `release.json` `{"protocol": <n>, "hostVersion": "<Host version>"}`, where `<n>` is the script's own `PROTOCOL = <n>` line, not a Host constant: a DEV source or a branch switch can bring a script of another protocol at the same Host version. The id is the first 16 lowercase hex chars of the SHA-256 of the script bytes, not the Host version, for the same reason. Immutable once published |
| `claude-wrapper` (macOS, Linux) | POSIX shell launcher: if `DuetData/.venv/bin/python3` (the backend's interpreter, `core/backend.ts:venvPythonPath`, the one source of the venv path) is executable and the release script exists, it records its own `LC_CTYPE` in `DUET_WRAPPER_LC_CTYPE` (`set:<value>`, or empty when unset; the wrapper restores it after Python's C locale coercion, backend spec, *Claude wrapper*) and runs `exec <python> -I -S <release script> "$@"`; otherwise `exec "$@"`, which is `claude` unchanged and without the marker. The check precedes `exec`, since a shell does not continue after a failed `exec`. Paths are single-quoted (`'` → `'\''`), so spaces, Cyrillic and quotes are safe |
| `claude-wrapper.exe` (Windows) | `resources/claude-wrapper/launcher.cs` compiled on the machine with the .NET Framework compiler that ships with Windows (`%WINDIR%\Microsoft.NET\Framework64\v4.*\csc.exe`, the highest `v4.*` with a `csc.exe`; arguments `/nologo /target:exe /optimize+ /codepage:65001 /out:<temp exe> <source>`). It must be an `.exe`: the extension starts the setting without a shell, and `.cmd` / `.ps1` fail there with `spawn EINVAL`. The two paths are embedded as C# literals with every non-ASCII char escaped as `\uXXXX`. The launcher takes `GetCommandLineW`, drops its own name and passes the rest on unchanged; if `DuetData\.venv\Scripts\python.exe` (from `venvPythonPath` too) and the release script exist it starts `<python> -I -S <release script> <rest>`, else (or if that process cannot be created) `<rest>` itself, which is `claude`. The child is created suspended and with `CREATE_NO_WINDOW` (the Claude extension starts the launcher hidden, so a console child must not get a window of its own), put into a job object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` and then resumed; the job handle is not inherited and stays open until the launcher exits, so closing the chat ends the whole tree. Standard handles are inherited (`STARTF_USESTDHANDLES`), the working folder and environment are unchanged, the exit code is the child's. A job that cannot be created or assigned gives a warning on stderr and the launch goes on. `claude` is never started a second time after Python started |
| `claude-wrapper.json` | `{"protocol": <n>, "hostVersion": "<Host version>", "release": "<release id>"}` — the set the launcher runs; `<n>` is the released script's protocol, as in its `release.json`. The Extension reads it for button readiness |

Steps (`core/claudeWrapper.ts:installClaudeWrapper`, called by `runDeploy` after venv + pip):

1. **Release.** Read `DuetData/backend/claude_wrapper.py` once; its id and its protocol (`core/claudeWrapper.ts:wrapperProtocolOf`, the line `^PROTOCOL = (\d+)$`, CRLF allowed) come from those bytes. A script without that line is not released: the step fails. A complete `claude-wrapper-releases/<id>/` (its `release.json` exists and its `claude_wrapper.py` hashes to the id) is reused and never rewritten. Otherwise an incomplete folder under the id (a removal that stopped partway) is first renamed aside to `.tmp-<id>-<random>`, and the same bytes and `release.json` are written into a temp folder `.tmp-<id>-<random>` next to it and renamed into place.
2. **Launcher**, built on every deploy (it has its own source, and a launcher fix must reach the install even when the Python code did not change): into a temp file in `bin/` (`.claude-wrapper-<random>.tmp`, or `.tmp.exe` from `csc.exe`), `chmod 755` on POSIX, then one rename onto the permanent name. On Windows a rename failing with `EPERM`/`EBUSY`/`EACCES` is tried 5 times, 200 ms apart, since an antivirus scan of the new `.exe` holds it briefly. The published path always holds a finished executable that points at a finished release. Removing the temp files after the rename never fails the step (a leftover waits for cleanup), so once the launcher is replaced the description follows.
3. **Description**, written (atomic JSON write) only after the launcher rename succeeded. Between the two the description is still the old one; that is not protected, because the protocol number inside each launch request protects the launch.
4. **Cleanup** (after a successful step only): remove releases other than the one the description now names and one previous — the one the description named before this deploy, or, if that is the same release, no longer exists or there was none, the newest other by its `release.json` mtime (a running launch or a busy launcher may still use it) — plus leftover `.tmp-*` release folders and `.claude-wrapper-*` temp files in `bin/`. A release is renamed to `.tmp-<id>-<random>` before it is deleted, so a deletion that stops partway never leaves an incomplete folder under a release id. A removal that fails is left for the next deploy.

Outcomes, logged as one deploy log line on the Backend page; none of them fails the deploy or the backend start:

| Outcome | When | Log line |
|---------|------|----------|
| `updated` | Release, launcher and description describe the new set | «Обёртка Duet обновлена (выпуск <id>)» |
| `kept` | The step failed before replacing an installed launcher: the launcher is busy (on Windows a running `.exe` cannot be replaced while a chat is open: `EPERM`/`EBUSY`/`EACCES` on every rename attempt while a launcher is installed gives «запускатель занят (открыт чат Claude)»; on POSIX the rename error itself is the reason), `csc.exe` failed, or the backend has no `claude_wrapper.py` or no `PROTOCOL` line in it. The previous launcher, its release and description stay untouched and consistent | «Обёртка Duet: сохранена прежняя рабочая версия — <reason>. Закройте чаты Claude и повторите деплой» (the deploy button works at the same Host version too) |
| `not_installed` | No working set: the first install failed (no `csc.exe`, no `launcher.cs`, no `claude_wrapper.py` or no `PROTOCOL` line in it, a rename error — with no launcher installed the OS error is the reason), or the description could not be written after the launcher was published | «Обёртка Duet не установлена: <reason>» |

`launcher.cs` ships as a file: `electron-builder.yml` copies `resources/` to `<resourcesPath>/resources/` (extraResources), so packaged `runDeploy` reads `<resourcesPath>/resources/claude-wrapper/launcher.cs`; in dev `main/ipc-handlers.ts` passes `packages/host/resources/claude-wrapper/launcher.cs` (relative to `out/main/`, as `platform/tray.ts` resolves tray icons) in `DeployPaths.claudeWrapperLauncherSource`. Only Windows reads it.

**Post-deploy configure:** after `runDeploy()` completes, the deploy IPC handler calls `configureAllAgents(...)` so `duet.md` is rebuilt and redeployed — `duet.md` never goes stale after a backend upgrade.

**VERSION file:** `DuetData/backend/VERSION` contains version with build metadata:

| Channel | Format | Example |
|---------|--------|---------|
| PROD | `{semver}+prod_{sha}` | `0.1.8+prod_abc1234` |
| DEV | `{semver}+dev_{timestamp}` | `0.1.8+dev_2604041330` |
| Fallback | `{semver}` | `0.1.8` (no BUILD_SHA, dev electron) |

SHA (PROD): `git rev-parse --short HEAD` at build time → `resources/BUILD_SHA` → baked into bundle. Timestamp (DEV): `YYMMDDHHMM` at deploy time.

VERSION is NOT written if any step fails (Python not found, pip failed, etc.). The Claude wrapper step is the exception: its outcome is only logged, and VERSION is written after it whatever it is.

**Deploy warning** (`isDeployWarning`): channel-aware staleness check for tray icon.
- PROD: warns on dev version deployed, SHA mismatch, or semver upgrade needed.
- DEV: warns on prod version deployed, semver change, or source `.py` files newer than deploy timestamp.
- Backward compatible: plain semver (no metadata) falls back to semver-only check.

**Backend stop before deploy:** `stopBackend(port, null, opts)` — deploy passes `null` for `proc` (the process reference doesn't survive across the IPC boundary), so the deploy stop path is POST `/stop` (2s timeout) + blind `sleep(STOP_GRACE_PERIOD_MS)`, no SIGTERM/SIGKILL. The grace sleep is enough for backend's own `SHUTDOWN_TIMEOUT_S` plus a 1s margin; if backend was already dead, the fetch fails silently and we proceed to file operations. Errors don't abort deploy.

**Pure functions** (extracted from Electron shell):
- `resolveDeployStatus(appState, appVersion, activeStatus)` → `DeployStatus` — used by IPC handler `deploy:get-status`
- `isDeployWarning(appState, appVersion, buildSha?, devBackendPath?)` → boolean — used by `main/index.ts` for tray icon
- `parseVersionMeta(version)` → `VersionMeta` — parse `semver+channel_identifier`
- `readBuildSha(resourcesPath)` → `string | null` — read bundled BUILD_SHA
- `formatDeployTimestamp(date?)` / `parseDeployTimestamp(ts)` — YYMMDDHHMM format
- `isSourceNewer(dirPath, since)` → boolean — check if `.py` files changed after deploy (DEV mode)
- Claude wrapper plan (`core/claudeWrapper.ts`): `claudeWrapperLayout(duetDataPath, platform)` (interpreter from `core/backend.ts:venvPythonPath`), `releaseIdOf(bytes)`, `wrapperProtocolOf(text)`, `shellQuote` / `posixLauncherText(python, script)`, `csharpStringLiteral` / `launcherCSharpSource(template, python, script)`, `findCsc(windir, listDir, exists)` / `cscArgs(source, out)`, `releasesToRemove(entries, current, previouslyDescribed)`, `claudeWrapperLogLine(result)`; `installClaudeWrapper(install, deps)` runs the step with injectable platform, rename, retry pause and compiler. `CLAUDE_WRAPPER_PROTOCOL` is the protocol of the wrapper this Host version ships; the install never writes it, and a unit test checks it equals the Extension's `LAUNCH_PROTOCOL` and the script's `PROTOCOL`

Implementation: `core/deploy.ts`, `core/claudeWrapper.ts`.

### Backend Lifecycle

Host is the single owner of backend process lifecycle (start, stop, health monitoring).

**Start:** `startBackend(duetDataPath, port)` — spawn venv Python with `server.py`, attached child (no `detached`, no `unref`) so the backend dies with Host. `stdio: ['ignore', 'ignore', 'pipe']` — stderr is piped for diagnostics during startup so a crash surfaces in `BackendStatus.error`; the pipe is closed after `/health` confirms the backend is up (backend logs to file from there). Poll `/health` until ready. Kill process if health check fails after all retries.

**Stop:** `stopBackend(port, proc?, opts?)` — POST `/stop` (2s timeout) → wait grace period (`waitForExit` when `proc` provided, blind `sleep` when it isn't). If `proc` is null (e.g. deploy path, where the process reference is not available across IPC boundary) the function returns here — no SIGTERM/SIGKILL fallback. When `proc` is provided (normal shutdown, `before-quit`) it continues: SIGTERM → grace → SIGKILL. No PID file. Never throws (backend may not be running).

**Health:** `checkHealth(port)` — GET `/health` with 2s timeout. Returns `{version, uptime}` or null.

**Status:** `getBackendStatus(duetDataPath, port)` → `BackendStatus` (stopped | starting | running | stopping | error).

**File watcher:** `main/index.ts` watches `DuetData/data/` via `fs.watch` (debounce 500ms). Detects external changes (Backend scan/merge) and triggers `updateAppState()`, which refreshes the tray and publishes the cached scan when it changed (`root-workspaces:scan-changed`). Lifecycle managed by `updateAppState()`: starts when `duetDataPath` appears, restarts on path change, retries when `data/` directory appears after deploy. Stopped on quit. Non-critical: silently handles missing directory or watch errors.

**Auto-start on startup:** when `status === 'ready'` and VERSION file exists (`readDeployedVersion() !== null`) → `ensureBackendRunning()`. Deploy warnings (channel mismatch, stale version) do NOT block auto-start — backend is functional with warnings.

**Auto-scan on startup:** after backend auto-start succeeds, if `root_workspace_folders` is non-empty and `readCachedScan()` returns `null` (scan never ran) → `triggerScan(port)`. Populates sidebar status for wizard step 4 without manual visit.

**Auto-configure agents on startup:** after backend auto-start and auto-scan, if `readCachedErrors()` returns `null` (merge never ran) → `await configureAllAgents()`. The merge runs inside `configureAllAgents()` (it calls `triggerMerge()` first, then deploys). Its result becomes the stored agent status (see Agent Status). Both auto-scan and auto-configure finish with a single `updateAppState()` call.

**Auto-start after deploy:** `runDeploy()` calls `startBackend()` after writing VERSION.

**Stop on quit:** `before-quit` handler calls `ensureBackendStopped()` with re-entrance guard.

**Concurrent start guard:** in-memory `isStarting` flag in `ipc-handlers.ts` prevents race between auto-start and user click (single-instance lock guarantees one Host process).

**IPC push:** `backend:status-changed` broadcasts `BackendStatus` during start/stop operations.

Implementation: `core/backend.ts`.

### AI Clients

Host configures AI clients through direct file writes. Backend builds one platform session prompt, `DuetData/duet.md`, and Host reads it through `readSessionPrompt()`. No client receives built-in Executor or Vizir subagents; role-specific behavior is supplied by explicitly invoked skills.

`configureAllAgents()` first calls `triggerMerge(port)`, then reads and deploys the rebuilt prompt. A failed build leaves client files unchanged and reports `needs_setup` for installed clients. Manual configure, startup, and post-deploy configure share this path.

| Client | Config files | What |
|--------|-------------|------|
| Claude Code | `~/.claude/output-styles/duet-core.md` | Thin session prompt (`duet.md` / `sessionPrompt`) as output style. Frontmatter `name: duet-core`, `keep-coding-instructions: true` |
| Claude Code | `~/.claude/settings.json` | `outputStyle: "duet-core"` |
| Claude Code | `~/.claude.json` | MCP server (`mcpServers.duet`, HTTP) |
| Codex | `~/.codex/duet_instructions.md` | Host-managed instructions file (thin session prompt) |
| Codex | `~/.codex/config.toml` | `model_instructions_file` + `[mcp_servers.duet]` |
| Antigravity | `~/.gemini/GEMINI.md` | Host-managed instructions file (thin session prompt) |
| Antigravity | `~/.gemini/antigravity/mcp_config.json` | MCP server (`mcpServers.duet`, HTTP) |
| Kimi Code | `~/.kimi-code/SYSTEM.md` | Host-managed system prompt — full replacement of the main agent's system prompt (Claude output-style equivalent): thin session prompt + `${base_prompt}`, which re-embeds Kimi's built-in default prompt (`keep-coding-instructions: true` counterpart) |
| Kimi Code | `~/.kimi-code/mcp.json` | MCP server (`mcpServers.duet`, HTTP; `url` without `type` — a `url` entry implies HTTP transport) |
| Claude Desktop | `claude_desktop_config.json` in Desktop's config dir | MCP server only (`mcpServers.duet`, stdio): `command` = `DuetData/.venv` Python, `args` = [`DuetData/backend/mcp_stdio_bridge.py`, `http://127.0.0.1:<port>/mcp/`] |
| Posit Assistant (Positron) | `~/.posit/assistant/AGENTS.md` | Complete platform session prompt; setup replaces this file, not just a section |
| Posit Assistant (Positron) | `~/.posit/assistant/settings.json` | Only `mcpServers.duet`: remote HTTP server at `http://127.0.0.1:<port>/mcp` |

**Do Not Deploy Global Prompts** (`settings.json.do_not_deploy_global_prompts`, on by default; see Surface → Config). `configureAllAgents()`, `detectAgents()` and every per-client function take it as `doNotDeployGlobalPrompts`; Agent Status passes the value read when the operation starts. While it is on:

- **MCP only.** Every client gets its Duet MCP entry exactly as above; no prompt file is written and `~/.claude/output-styles/` is not created. `duet.md` is still rebuilt, and Backend refreshes the build-error cache on every build it handles, but a failed build no longer blocks the setup, because no client receives the prompt: its errors go to the Host log (`console.warn`) instead.
- **Withdrawal.** Configure removes each prompt file in the table above that carries the platform banner (`AUTO-GENERATED by Duet from @Duet.git/packages/instructions/`) anywhere in it: `duet-core.md`, `duet_instructions.md`, `GEMINI.md`, Kimi's `SYSTEM.md`, Posit's `AGENTS.md`, the whole file, including anything the user or the assistant added to it. Before removing a file, it drops the key that selects it. `outputStyle` is dropped from `~/.claude/settings.json` when it names a style Host deployed — `duet-core` or the retired `duet` / `duet-executor`, which `cleanupLegacyClaudeFiles()` removes — and that style's file carries the banner or is gone. `model_instructions_file` is dropped from `~/.codex/config.toml` when it names `duet_instructions.md`. The rest of both files stays, and `~/.claude/settings.json` is written in place, so a symlinked settings file stays a symlink. A file without the banner is the user's: it stays, and so does the key that selects it. A file Host cannot read is neither judged nor removed: an unreadable or non-object `~/.claude/settings.json`, or an unreadable prompt file, leaves the client `needs_setup` with the path and the reason. Retired role files are cleaned up as in deploy mode.
- **Detection.** A client is `configured` when its MCP entry is in place and no prompt Host deployed is left, including a selection of a Duet style or a `model_instructions_file` whose file is gone; otherwise it is `needs_setup`, and the details name the leftover prompt or the file Host could not read. The card's checked files are the MCP files, and a prompt path only while it still needs something, unticked: a ticked prompt path would read as a deployed prompt. `duet.md` is not read.

A workspace whose manifest has no `system_prompt` then runs with the client's default prompt, without Duet Core; that is the intended result of the option. Workspace-level deployment (Backend, `POST /deploy-instructions`) does not depend on it.

**Provenance banner:** every body Host deploys opens with Backend's line `<!-- AUTO-GENERATED by Duet from @Duet.git/packages/instructions/… — edit the source, not this file -->` (see Backend spec, `/merge-duet-instructions`). Host adds frontmatter around it and never strips it, so an agent that opens `~/.claude/output-styles/duet-core.md` or a Codex / Antigravity / Kimi prompt file is told where the source lives.

**Platform coverage:** with Do Not Deploy Global Prompts off, Claude Code, Codex, Antigravity, Kimi Code, and Posit Assistant receive the platform session prompt. Claude Desktop receives only MCP configuration because its chats have no system-prompt file.

**Claude Desktop.** Its config file launches only stdio servers (`type: "http"` is not read), so Desktop reaches the backend's HTTP MCP through the backend's stdio bridge (Backend spec, *MCP stdio bridge*). Python and the bridge are put in place by the backend deploy (`DuetData/.venv`, `DuetData/backend/`), so the entry is the same on macOS and Windows and needs no Node/npx. The bridge keeps its original `/mcp/` URL; the backend also accepts `/mcp` without a redirect. Config dir (`claudeDesktopConfigDir()`, as documented on modelcontextprotocol.io, *Connect to local MCP servers*): macOS `~/Library/Application Support/Claude`, Windows `%APPDATA%\Claude`, Linux `$XDG_CONFIG_HOME/Claude` (no official Linux build). The Microsoft Store (MSIX) install reads a different path and is not supported. The file is Desktop's own (it keeps its preferences there), so configure touches only `mcpServers.duet`, writes atomically and only when the entry differs, and leaves an unreadable file untouched (`needs_setup`). Detect checks three things — the entry, the venv Python, the bridge script — and stays `needs_setup` until a backend deploy has put the last two in place. Desktop reads the file at launch, so a fresh entry takes effect only after a full Desktop restart, which the configure result asks for; a running Desktop may also rewrite the file from memory, and detect then shows `needs_setup` until the next configure.

**Posit Assistant (experimental).** Host detects the assistant's configuration directory, not the Positron executable. It never creates an absent directory. Setup owns all of user-level `AGENTS.md`; it overwrites personal notes there, including those saved by the assistant. The JSON file is shared: Host preserves unrelated settings and servers, skips a matching entry, and leaves unreadable or unsupported input (including comments, trailing commas, or a non-object server map) alone. Check compares both files and does not write. A configured card indicates matching files, not a live connection. The built-in agent receives the platform prompt; Host does not install a workspace prompt into project memory. Existing deployed project skills and the Claude engine's workspace output style are unchanged.

**Pattern:** read `DuetData/duet.md` → detect installed clients → configure → show results. Card order: Claude Code, Codex, Antigravity, Kimi Code, Claude Desktop, Posit Assistant. Missing clients are informational, not errors. A direct per-client configure call without a prompt may configure MCP but skips the prompt (`needs_setup`).

**Content freshness:** Claude Code detection checks the shared output style (frontmatter plus body), the `outputStyle` setting, and MCP configuration. Custom agent files are neither required nor checked. Other prompt-capable clients compare their own wrapper and body against the same platform source.

**Issues:** `AgentIssue[]` — actionable problems beyond basic config (e.g. `additionalDirectories` in Claude Code `settings.json`). Each issue has `reason_code`, `description`, `fixable`. Fix via `fixAgentIssue(agentId, reasonCode)`.

**`additionalDirectories` check:** Claude Code `settings.json` may contain `additionalDirectories`, which adds extra folders to the VS Code multi-root workspace. Detect reports issue with `reason_code: "additional_directories"`, fixable by removing the key.

**Retired role files:** after writing `~/.claude/output-styles/duet-core.md` and selecting `outputStyle: "duet-core"`, `cleanupLegacyClaudeFiles()` removes the old `duet` and `duet-executor` output styles, the `duet-executor` / `duet-vizir` custom agents, their DuetData prompt files, and older `agents/duet.md` / `duet-instructions.md` artifacts. Only files bearing the platform provenance banner are removed. Unmarked files and a user's personal `agents/vizir.md` are preserved. Cleanup is idempotent and runs only after a replacement style is ready; failures are returned to the caller.

Implementation: `core/ai-clients.ts`.

### Instructions

The `duet-core.md` platform prompt ships in `packages/instructions/`. Backend builds the session prompt through `POST /merge-duet-instructions`; Host does not read an agent registry or role-specific prompt files.

**Operations:**
- `triggerMerge(port)` calls the build endpoint and returns `{ status, output_style, errors }`.
- `readSessionPrompt(duetDataPath)` reads `duet.md`, returning `null` if unavailable.
- `readCachedErrors(duetDataPath)` reads `data/duet-instructions-errors.json`.

Implementation: `core/instructions.ts`.

### Root Workspaces

Manages root workspace folder configuration in `DuetConfig/settings.json` under `root_workspace_folders`. Domain semantics (order is load-bearing, position 0 = meta workspace) — see /spec/PRODUCT.md → Invariants. This section documents Host's implementation.

**Operations:**
- `getRootWorkspaceFolders()` — read raw `root_workspace_folders` (list of `@aliases`) from `settings.json`.
- `getResolvedRootWorkspaceFolders()` — same, but each entry is `{raw, resolved, isMeta}` (resolves `@alias` via `{machine}.json` and reads `context.json/meta` flag for each folder).
- `addRootWorkspaceFolder(absolutePath)` — alias-aware add. Validates pointer (`duetConfigPath`, valid `machine`) and throws if missing. If the folder has no manifest (neither `context.json` nor a legacy `business.json/stream.json/product.json`), first creates the new workspace's files (see **New workspace files** below); a failed write throws before anything else is written, so the root is not added and the wizard shows the error. Then creates `@<basename>` alias in `{machine}.json` (suffix `_2`, `_3` on collision; reuses if path already aliased) and appends it to `root_workspace_folders` in `settings.json`. Calls `enforceMetaInvariant` after the append — when the list was empty, the new folder becomes meta automatically; otherwise the existing first stays meta. The IPC handler then runs the schema-migration sweep, which upgrades a legacy manifest in the new folder.
- `resolveAliasPath(raw, machineConfig)` — resolves a `root_workspace_folders` entry: passes absolute paths through; looks up bare `@alias`; for `@alias/sub/path` splits, resolves alias, joins the rest via `path.join`. Returns `null` when alias is missing.
- `saveRootWorkspaceFolders(folders)` — overwrite full `root_workspace_folders` array (used by reorder/remove). Throws if `settings.json` missing or invalid (no silent recreate that would lose `timestampTZ`). Calls `enforceMetaInvariant` afterwards so drag-to-position-0 and removing the current meta both atomically swap the meta flag on disk.
- `enforceMetaInvariant(folders)` — restores the invariant «position 0 = meta workspace». Idempotent on already-correct state. Tolerant: folders whose `context.json` is unparseable are skipped (migration sweep surfaces them as per-workspace errors), and so are folders holding only a legacy manifest (the sweep upgrades them). A folder with no manifest at all is self-healed as a new workspace: `INDEX.md` first (throws on failure, before any manifest is touched), then `context.json` `{version: 4}`. For atomicity when two manifests need to flip simultaneously, stages both `.tmp` files first and then renames in sequence; on a rename failure, earlier renames are rolled back from a backup of previous content, so the disk never settles with «two metas» or «no metas».
- `normalizePath(p)` — NFC + strip trailing separators. Cross-platform: NFC fixes macOS NFD from native dialogs, on Windows is a no-op. All path comparisons (alias reuse, dedup) and stored paths in `{machine}.json` go through this helper.
- `triggerScan(port)` — calls Backend `POST /scan`, returns `ScanResult` with errors.
- `readCachedScan(duetDataPath)` — reads cached `DuetData/data/scan.json`. Used by main process for wizard status without IPC.
- `readCachedWorkspaces(duetDataPath)` — reads the workspace registry from `DuetData/data/workspaces.json` (written by every Backend scan; same payload as `GET /workspaces`). Returns `WorkspacesCache` (`{ workspaces: WorkspaceEntity[] }`, flat list — build the tree via `parent_id`), or `null` when the file is missing, unparseable or has no `workspaces` list. `WorkspaceEntity`: `id`, `type: "workspace"`, `name`, `icon`, `path`, `absolute_path`, `parent_id`, `meta`, `description`, `git_repos`, `reference_repos`, `ticket_code` (`ticket-code` as written, e.g. `"DUE"` / `"inherit"`, or `null`).

**Three mechanisms maintain the meta invariant** (see /spec/PRODUCT.md → Invariants):
1. `addRootWorkspaceFolder` — adding the first folder auto-promotes to meta. Adding to a non-empty list keeps the existing first as meta.
2. `saveRootWorkspaceFolders` — after reorder, drag-to-position-0 swaps meta to the new first; after delete of the current meta, the new first inherits meta.
3. Startup migration — `runMigrationsNow` calls `enforceMetaInvariant` after the manifest walk. Skipped when per-workspace errors are present (user fixes those first).

Drag-to-position-0 is the only UX mechanism for switching meta. The crown icon on `DuetPathsPage` is a read-only indicator of position 0 — not toggleable, no click handler, no `root-workspaces:set-meta` IPC. Direct re-meta would create rule-bypass paths that disagreed with the saved order.

**Other invariants on `root_workspace_folders`:**
- Always contains `@aliases` (never absolute paths) — required for cross-machine sync via Drive.
- All path comparisons go through `normalizePath` so NFC/NFD and trailing-separator differences never produce false-distinct paths.

Implementation: `core/root-workspaces.ts`.

### New Workspace Files

A workspace's `name` (and `icon`, `ticket-code`) lives in the frontmatter of its `INDEX.md`, not in `context.json`; the scanner reports a folder whose `INDEX.md` has no `name` as a scan error. So wherever Host creates a manifest for a root — `addRootWorkspaceFolder`, the `enforceMetaInvariant` self-heal and the schema-migration self-heal of an empty root — it writes two files, `INDEX.md` first and `context.json` second (`createWorkspaceFiles`), so a failure never leaves a manifest without a name:

1. `INDEX.md` gets `folder-type: workspace` and `name: <folder name>`:
   - no file → `---` block with both fields, then `# <folder name>`;
   - file with frontmatter → each missing field is added as one line before the closing `---`; a field counts as present when a top-level `key:` line exists, whatever its value (an existing `folder-type: business` or another `name` is left as is);
   - file without frontmatter → the block is prepended; the body stays byte-for-byte;
   - frontmatter opened by `---` but never closed → error, the file is not touched.

   Frontmatter is recognised the way the Backend scanner reads it (optional BOM, `---` on the first line, closed by the next `---` line). The BOM and the file's line endings (LF or CRLF) are kept. A value YAML would misread — `!БАЗА` (a tag), a leading `@`, `: `, `yes`, a number — is written double-quoted. The write is atomic (`.tmp` + rename).
2. `context.json` is `{ "version": 4 }` — no `name`; `meta` is set by `enforceMetaInvariant`.

Implementation: `core/workspace-index.ts` (`createWorkspaceFiles`, `ensureWorkspaceIndex`, pure `mergeWorkspaceFrontmatter`).

### Schema Migrations

Host owns auto-upgrade of all on-disk Duet schemas. Policy and migration chain summary: /spec/PRODUCT.md → Schema Migration Policy. This section documents Host's implementation.

**Module:** `core/schema-migrations.ts`. No Electron imports — testable with plain Node.

**Schema specs (full chains):**

| Schema | File(s) | Target | Migration chain |
|--------|---------|--------|-----------------|
| `settings` | `settings.json` | v3 | v1 → v2: rename key `business_folders → root_context_folders`, add `version: 2`. Other keys preserved. **No v2 → v3 step:** the DUE063 data migration (`migrate.py`, run while Host is stopped) renames `root_context_folders → root_workspace_folders` and sets `version: 3`; Host has no code for it. A v2 file — or a v1 file, which stops at v2 — has no migration path, so it is a critical error (`invalid_json`, «Не удалось мигрировать settings.json с версии 2.»), left untouched, and the backend does not start |
| `machine` | `{machine}.json` | v2 | v1 → v2: add `version: 2`. No field renames |
| `manifest` (`MANIFEST_SCHEMA`) | `business.json` / `stream.json` / `product.json` → `context.json` | v4 | v1 → v2: rename file to `context.json`; rename field `root → meta` (only when `root: true`); add `version: 2`. Legacy file deleted after successful write. Other fields (`name`, `icon`, `git_url`, `reference_repos`, `description`, unknown keys) carried along. v2 → v3: when `git_url` is a non-empty string, set `git_repos: { [alias]: git_url }` where the alias is `name` when it is a non-empty string, else the folder name; always delete `git_url`; bump `version: 3`. v3 → v4: delete `workspace_config` (the `primary_folder` option is removed — workspace assembly is now always workspace-first); bump `version: 4`. The v4 `skills`/`system_prompt` fields are additive (absent is valid, no migration). All other fields preserved. **After the chain** (only for a file that started below v4): `name`, `icon`, `ticket_code` are removed from the manifest and written into `INDEX.md` frontmatter as `name`, `icon`, `ticket-code` together with `folder-type: workspace` — only fields `INDEX.md` lacks, `name` defaulting to the folder name, same line-by-line rules as **New Workspace Files**. If `INDEX.md` cannot be updated, the manifest is left untouched and the folder gets `migration_failed`. A v4 file is never rewritten by Host, even one still carrying `name`: moving those fields out of existing v4 manifests is the one-off DUE063 data migration, not Host's |

**Triggers:**
1. **Host startup** — full sweep before backend spawn. Order: settings → machine → manifests under each root workspace. If settings or machine produces a critical error, the manifest walk is skipped and backend does not spawn.
2. **`config:save-pointer`** with `duetConfigPath` or `machine` change → full sweep (settings/machine of new path may be legacy or future-version).
3. **`root-workspaces:add`** → full sweep (idempotent on already-current settings/machine/manifests; manifest walk picks up legacy/future files inside the new folder). An empty folder already got its workspace files from `addRootWorkspaceFolder`; the sweep's own root self-heal (same `createWorkspaceFiles`) covers a root whose manifest vanished later.
4. **DuetConfig file watcher** — `main/index.ts` watches `duetConfigPath` for changes to `settings.json` and `{machine}.json` (debounce 500ms). On any change, runs the full sweep so a runtime corruption (user edit, Drive sync overwrite) escalates to the same critical-banner mechanism that protects startup.

**Critical gate:** `MigrationResult.critical` is non-null iff the pointer file, `settings.json`, or `{machine}.json` is corrupted (`invalid_json`/`read_failed`) or future-version (`version > MAX_SUPPORTED`). While critical:
- `ensureBackendRunning` refuses to start the backend, broadcasts `BackendStatus { state: 'error', error: <description> }`.
- `backend:start` IPC throws.
- `DuetPathsPage` renders a blocking error banner with the file path. Title and recovery hint branch on `reason_code` and `file`: "Update Duet" for `future_version`; "Restore from backup or delete" for `invalid_json` on pointer; "Repair manually" for `invalid_json` on settings/machine.
- Auto-start on `whenReady` is skipped.

**Per-workspace errors** (`MigrationResult.workspaceErrors`, each `MigrationWorkspaceError { path, root_workspace_path, reason_code, description }`): all rendered red on `DuetPathsPage` under «Ошибки по воркспейсам» — every code marks data corruption (the affected workspace is unreachable until the user repairs it). Backend still spawns; the offending workspace's manifest is silently ignored by Backend (`unrecognized_manifest_version` log entry). All reason codes share severity `error`:

| reason_code | Meaning |
|-------------|---------|
| `future_version` | `context.json` is `version > MAX_SUPPORTED`. Backend will skip this workspace |
| `invalid_json` | `context.json` is broken JSON or has missing/non-int `version`. File untouched |
| `migration_failed` | v1 → v2 → v3 → v4 migration chain could not complete, or the new workspace's `INDEX.md` / `context.json` could not be written (IO error, unterminated frontmatter) |
| `unresolved_alias` | `root_workspace_folders` entry references an `@alias` not registered in this machine's `{machine}.json` |

**Atomic write:** `atomicWriteJson(path, data)` (in `core/json-io.ts`) writes `{path}.tmp` then `rename()`. On POSIX `rename(2)` is atomic on the same filesystem; a crash mid-write leaves either the original file or the new one — never a half-written file. For legacy → `context.json` migration the order is: update `INDEX.md` → write `context.json` → delete legacy. A crash between leaves both files; orphan resolution on the next sweep handles them.

**All Host-owned JSON writes go through `atomicWriteJson`:** pointer file (`writeConfig`), `settings.json` (`setSettingsConfigKey`, `ensureConfigDefaults`), `{machine}.json` (`setMachineConfigKey`, `ensureConfigDefaults`), workspace manifests (migration + self-heal). `INDEX.md` frontmatter writes use the same `.tmp` + rename pattern for text. `enforceMetaInvariant` adds a two-phase commit on top — both manifests staged as `.tmp` first, then renamed in sequence with rollback-on-failure. Same crash-safety contract whether the write originates in startup migration, a wizard click, or the runtime config watcher.

**Pointer integrity:** `readPointerStrict()` distinguishes `missing` (legitimate first-run) from `invalid_json` / `read_failed` (recoverable corruption). Startup migration calls it before `readConfig()`'s graceful `{}` fallback would mask a corrupt pointer as no-config. A corrupt pointer surfaces as a `MigrationCriticalError { file: 'pointer' }` and blocks backend spawn until the user either restores the file or deletes it.

**Orphan resolution (context.json + legacy file coexist):** `context.json` wins, the legacy is removed without comparison. The earlier equivalence-aware variant (rename to `<name>.legacy-conflict.json` + warning) was overengineering for a single-machine install — the multi-machine Drive-sync race it protected against isn't a scenario Duet ships for today. Decision recorded in `stabilize-taxonomy-migration` (rename-taxonomy saga).

**Recursion rules** (mirror backend scanner):
- Skip directories starting with `.` (`.git`, `.venv`, etc.).
- Continue recursion through folders whose post-migration `context.json` has a non-empty `git_repos` map. `git_repos` declares product clones under `DuetData/repos`; it does not make the Drive folder a leaf in the workspace hierarchy.

**Forward-incompatibility** is documented at the policy level in /spec/PRODUCT.md → Schema Migration Policy. No rollback: first Host startup on an upgraded machine rewrites every legacy manifest in place.

**IPC:**

| Channel | Direction | Purpose |
|---------|-----------|---------|
| `migrations:get-status` | renderer → main | Get cached `MigrationResult` from last sweep |
| `migrations:status-changed` | main → renderer | Pushed after each sweep (startup + scoped triggers) |

Implementation: `core/schema-migrations.ts`, wired in `main/index.ts:runMigrationsNow` and `main/ipc-handlers.ts`.

### Severity Framework

Единая модель статусов на все 4 уровня UI: страница → sidebar → таб → tray.

**Severity** — `'error' | 'warning'`, first-class type in `shared/types.ts`:

| Severity | Meaning | Examples |
|----------|---------|----------|
| `error` | Cannot function, needs action | Step not configured, backend crashed, broken manifests |
| `warning` | Works, but not ideal | Deploy channel mismatch, agent not configured, stale version |

**StatusItem** — единица проблемы на странице:

```typescript
interface StatusItem {
  severity: Severity      // error | warning
  message: string         // "Python не найден", "Установлена DEV-версия"
  fixable?: boolean
}
```

Each page produces `StatusItem[]` — single source of truth for all levels above. Rendered via shared `<StatusTable />`.

**PageStatus** — статус страницы:

`PageStatus = 'ok' | 'error' | 'warning' | 'skipped' | null`. General model for any page (wizard, apps, future). Derived from the page's `StatusItem[]`.

| PageStatus | Sidebar icon | Meaning | Severity at aggregation |
|-----------|-------------|---------|------------------------|
| `'ok'` | Green + checkmark | Page completed correctly | none |
| `'error'` | Red + X | Page has errors | **error** |
| `null` | Hollow gray circle | Not yet configured (blocks user) | **error** |
| `'warning'` | Amber + ! | Page has warnings | **warning** |
| `'skipped'` | Gray + arrows | Not relevant | none |

**Key:** `null` and `error` are visually different in sidebar (gray vs red), but both aggregate as severity `error` to tab and tray.

**Per-page StatusItem sources:**

| Page | Situation | Severity | Message |
|------|-----------|----------|---------|
| 1. Duet paths | DuetData / DuetConfig / machine not set | error | "Выберите папку…" / "Укажите имя машины" |
| 1. Duet paths | Schema migration critical | error | `{description}` — backend blocked until resolved |
| 1. Duet paths | Schema migration per-workspace error | error | `{description}` (one per offending workspace) |
| 2. Python | Not found / version < 3.10 | error | "Python 3.10+ не найден" / "Python {version} — нужен 3.10+" |
| 3. Backend | Not deployed | error | "Backend не установлен" |
| 3. Backend | Deploy error | error | `{error message}` |
| 3. Backend | Channel mismatch | warning | "Установлена DEV-версия — переустановите для PROD" |
| 3. Backend | Stale version | warning | "Версия устарела — переустановите" |
| 4. Workspaces | Scan error — `invalid_manifest`, `unrecognized_manifest_version`, `missing_workspace_name`, `invalid_workspace_index`, other unknown codes | error | `{description}` (per scan error): the folder is not registered |
| 4. Workspaces | Scan error — `name_collision`, `repo_collision`, `ticket_code_collision`, `invalid_ticket_code` | warning | `{description}`: the workspace stays registered, one name, repo or ticket code is set aside. Code: `SCAN_WARNING_CODES` in `core/wizard-status.ts`, also used by the Workspaces page |
| 5. AI Agents | needs_setup | warning | "{agent}: не сконфигурирован" |
| 5. AI Agents | Issue | warning | `{description}` (fixable issues) |

**Four-level aggregation:**

```
Level 1: Page
  StatusItem[] → rendered via <StatusTable />
       ↓ maxSeverity(items) → PageStatus

Level 2: Sidebar
  PageStatus → page icon (5 variants)
       ↓ pageStatusToSeverity() — null and error both → 'error'

Level 3: Tab
  maxSeverity(all pages) → dot on tab button
  | Severity | Dot     |
  |----------|---------|
  | error    | Red     |
  | warning  | Amber   |
  | null     | Hidden  |

Level 4: Tray
  AppStatus != ready → warning (forced)
  AppStatus == ready → maxSeverity(settingsSeverity, deploySeverity)
                        (apps-tab severity NOT included here — visible in
                         sidebar tab indicator only)
  | Severity | Icon            |
  |----------|-----------------|
  | error    | Red dot         |
  | warning  | Warning template|
  | null     | Normal          |
```

**`computePageStatuses`** — pure function in `core/wizard-status.ts`. Computes sidebar `PageStatus` from system state. Used by renderer (`App.tsx`) and main process (tray).

| Page | Source | PageStatus |
|------|--------|-----------|
| 1 (Duet paths) | AppState (duetDataPath, duetConfigPath, machine) | `null` (not configured) or `ok` |
| 2 (Python) | AppState (`pythonPath` from machine.json) | `null` or `ok` |
| 3 (Backend) | DeployStatus + `hasDeployWarning` | `null` (not deployed), `warning` (mismatch/stale), or `ok` |
| 4 (Workspaces) | Cached `scan.json` (errors count, severity per code) | `error` (broken manifests) / `warning` (collisions) / `ok` |
| 5 (AI Agents) | Stored agent status (Behaviors → Agent Status): needs_setup vs configured | `warning` (works but not configured) or `ok` |

Pages 1–4 also report status dynamically via `onStatusChange` callbacks, which override computed values. `App` gives each page one stable callback and ignores a report equal to the current one; otherwise a page effect that depends on the callback and reports on every run renders `App` in a loop with no event at all (Behaviors → Idle). Page 5 (AI Agents) reports nothing: its status is computed from the stored agent status only.

**Key functions** (all pure, in `core/wizard-status.ts`):
- `maxSeverity(severities[])` — pick highest (error > warning > null). Single aggregation primitive for all levels.
- `pageStatusToSeverity(status)` — error→error, **null→error**, warning→warning, ok/skipped→null.
- `processStateToSeverity(state)` — error→error, rest→null.
- `getSettingsSeverity(statuses)` — aggregate all wizard pages.

**Tray integration** in `core/host-sync.ts:recompute()`, called by `main/index.ts:updateAppState()`:
- `deploySeverity` — from `isDeployWarning()` (VERSION mismatch → warning).
- `settingsSeverity` — from `getSettingsSeverity(computePageStatuses(...))`.
- `overallSeverity = maxSeverity([deploySeverity, settingsSeverity])`.
- `updateTrayIcon(appStatus, overallSeverity)` — AppStatus != ready forces warning; otherwise uses severity. An update identical to the current icon and tooltip is skipped (Behaviors → Idle).
- The agents input of `computePageStatuses` is the stored agent status (Behaviors → Agent Status); recompute never detects agents unless the Host-owned inputs changed.

Implementation: `core/wizard-status.ts`, `core/host-sync.ts`, `platform/tray.ts`.

## Engineering

### Development

```bash
npm run dev   # electron-vite dev — Vite dev server + Electron
```

Electron GUI требует доступ к оконной системе macOS. AI-агенты: запускать с `dangerouslyDisableSandbox: true` (sandbox блокирует GUI-процессы).

### Build & Release

Per-package pipeline (full release contract: see /spec/PRODUCT.md → Pre-commit Verification):

```bash
npm run release [-- --mac|--win|--linux]   # default: --mac
```

`build-release.cjs`: bump patch in `package.json` and the root `package-lock.json` (`scripts/sync-lockfile-version.cjs`) → write `resources/BUILD_SHA` (git short SHA) → `electron-vite build` → `electron-builder` → `dist/Duet-{version}.dmg`. Before reporting a successful macOS release, the build mounts that DMG read-only outside the checkout and starts the packaged app with an isolated home, config pointer, and Chromium profile. The smoke test calls `window.api.getAppState()` from the first window and waits for onboarding to render. This catches missing preload dependencies that a development checkout can supply. It requires a macOS GUI session. The verified DMG is then copied into `DuetData/` (release rule in [PRODUCT.md → Pre-commit Verification](../../../spec/PRODUCT.md#pre-commit-verification)).

| Tool | Role |
|------|------|
| electron-vite | Bundle main/preload/renderer |
| electron-builder | Platform installer (DMG/NSIS/AppImage) |

Config: `electron-builder.yml`.
- `appId`: `org.ve68.duet`.
- macOS: DMG, no code signing, no notarize.
- Windows: NSIS installer.
- `extraResources`: `resources/` (tray icons, `claude-wrapper/launcher.cs`), `backend/` (bundled Python backend deployed at runtime).

**CI:** `build-host.yml` builds all 3 platforms on push to main (if `packages/host/` changed). No auto-publish — artifacts downloaded manually from Actions → GitHub Release.

### Testing

```bash
npm run test:run     # vitest (unit)
npm run typecheck    # tsc
```

| Suite | Files | What |
|-------|-------|------|
| Unit | `__tests__/unit/core/`, `__tests__/unit/main/`, `__tests__/unit/platform/`, `__tests__/unit/shared/`, `__tests__/unit/renderer/` | core-flow, config, app-state, deploy, Claude wrapper (real POSIX install into a temp DuetData with a space, Cyrillic and `'` in its path, a fake claude run through the published launcher incl. missing interpreter / script, protocol read from the script, release reuse and rebuild of an incomplete release folder, publish order, busy launcher, cleanup through `.tmp-` renames, a launch across the backend folder swap; Windows build with an injected compiler incl. rename retries and a build leftover after publication; one launch protocol across Extension, Backend and Host), backend, backend start, apps, ai-clients, agent-status, host-sync, instructions, root-workspaces, workspace-index, schema-migrations, wizard-status, agents IPC, user-name IPC, global-prompts IPC, preload channels, Idle structure, tray updates, App idle (jsdom), user name and global prompts on the pages, mappers, navigation |
| E2E | Disabled (CI) | WebdriverIO, monorepo symlink issues |

**Testability:**

| Module | Testable without Electron |
|--------|--------------------------|
| `core/config.ts` | Yes — pure fs, env override via `DUET_CONFIG_FILE` |
| `core/app-state.ts` | Yes — pure functions, depends only on config + fs |
| `core/agent-status.ts`, `core/host-sync.ts` | Yes — dependencies injected, no Electron imports |
| `platform/tray.ts` | Update logic with a mocked `electron`; icons and menu need manual testing |
| `main/window.ts` | No — requires Electron |

### File Map

| When you need to find… | Look in |
|------------------------|---------|
| All IPC types (single source of truth) | `shared/types.ts` |
| Severity type, StatusItem, PageStatus | `shared/types.ts` (types), `core/wizard-status.ts` (functions) |
| VERSION metadata parsing + writing | `core/deploy.ts` (`parseVersionMeta`, `writeVersion`, `readBuildSha`) |
| Claude wrapper install (release, launcher, description, cleanup, outcomes) | `core/claudeWrapper.ts`, called from `core/deploy.ts:runDeploy()` |
| Windows wrapper launcher source | `resources/claude-wrapper/launcher.cs` |
| Deploy warning logic (channel-aware) | `core/deploy.ts:isDeployWarning()` |
| Pointer file path / machine config | `core/config.ts` |
| What triggers tray icon change | `main/index.ts:updateAppState()` → `core/host-sync.ts:recompute()` |
| Who owns the agent status, when it is detected | `core/agent-status.ts`, `core/host-sync.ts` (Behaviors → Agent Status) |
| Why a push is skipped | `core/host-sync.ts:createChangeGate()` (Behaviors → Idle) |
| How IPC channels are registered | `main/ipc-handlers.ts:setupIpcHandlers()` |
| What renderer exposes to pages | `preload/index.ts` (window.api shape) |
| Page status computation | `core/wizard-status.ts:computePageStatuses()` |
| How pages override computed status | `renderer/src/App.tsx` (pageStatuses + statusCallbacks) |
| Severity icons (unified) | `renderer/src/components/ui/severity-icon.tsx` |
| Status table for pages | `renderer/src/components/ui/status-table.tsx` |
| Tray icon file selection (per platform) | `platform/tray.ts:getTrayIconPath()` |
