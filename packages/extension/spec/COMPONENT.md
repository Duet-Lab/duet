# Extension

VS Code extension — tree views, commands, and workspace management as a thin client over Backend HTTP API, plus the windows of intents (tickets), which it keeps on its own.

> Domain model (workspaces, manifests, invariants, root_workspace_folders order), pointer file, file ownership: see [/spec/PRODUCT.md](/spec/PRODUCT.md). UI layout and per-view contracts: see [UI.md](UI.md). This file documents what Extension itself owns.

## Purpose

Extension combines the following responsibilities.

**A passive view over the entities that Backend exposes via HTTP.** Here it never writes config, never owns process lifecycle, never re-derives domain rules:

1. Read pointer file → discover Backend port.
2. Pull `/workspaces` from Backend.
3. Render two tree views («Все проекты», ПРОЕКТ) — see [UI.md](UI.md).
4. Open workspaces as multi-root VS Code windows (clone repos when needed).
5. Provide one editor command: Copy @-Path.

**The keeper of intent windows.** An *intent* is a ticket of a project; it is *active* while a window of the program is open on it. «Intent» here is the Extension's code name (`intents/`, `duet.intents`) for a ticket's workspace window; in Duet's ontology an Intent is only the замысел of a work, kept in `Intent.md`. Nothing in Backend or in the tickets records that — the Extension keeps it, with files of its own:

6. Mark each window Duet opened — on an intent or on a workspace — in `DuetData/intents/` and show them («Активная Работа» view).
7. Show the tickets of the window's home workspace from `work/` and `backlog/` (Корзина view), open an intent from there, move a ticket between the two folders.
8. Build the workspace file of an intent around the ticket's workspace and give its window a colour and a pinned notepad; give the window of a workspace a colour by the same rules.

The intent views use stock side-bar features. Contracts: [Intents](#intents).

**A file tree of one ticket.** The «Рабочая папка» view (DUE018) shows the folder of the window's ticket the way Explorer shows the folder of a project, with what Explorer lacks — an order of rows set by hand — and it acts on the user's files:

9. Show the files of a ticket, keep the order of its rows in the folder of the project that owns it and what is expanded in `DuetData/views/work/`.
10. Create, rename, duplicate, move and trash files and folders inside that ticket, by the ordinary operations of the editor's file service.

Contracts: [Work view](#work-view).

**Tabs in the title bar (DUE070).** One tab per row of «Активная Работа» and one Layout button with a popup, drawn into the title bar of the program's windows. The Extension API cannot draw there, so this is the only place where the Extension writes outside its own files: into the installed program, and only when the user presses the button in the title of «Активная Работа». Contracts: [Title Bar tabs](#title-bar-tabs-due070).

**A local chat launcher.** The new-chat chooser opens provider-owned conversations in the current window, using bounded local history reads and a Codex preparation process with the full-access policy explicitly chosen by the user. It does not become a model chat client or own Backend lifecycle. Contracts: [Local chat chooser](#local-chat-chooser-due051).

**A launcher of agent chats (DUE069).** The Claude card of the chat chooser (`duet.chats.open`) shows the agents of the window's workspace (`.claude/agents/**/*.md`) as tiles; a tile opens a new Claude Code chat tab that runs that agent, through the Duet wrapper Host installs once per machine. For that the Extension writes one user setting of the editor, `claudeCode.claudeProcessWrapper` — a setting of the editor, not configuration of an AI client, so the rule that AI client configuration lives in Host does not cover it — and launch requests into `DuetData/workspaces/<project>/chatLaunches/`; it opens the chat tab so that the Claude extension writes no setting either (`programmatic`, [The press](#the-press)). Contracts: [Agent chats](#agent-chats-due069).

What the Extension still never does: write `settings.json`, `{machine}.json`, a manifest or the `INDEX.md` of a project, edit a ticket's `INDEX.md` (it only reads `parent`, `ticket-type`, `routine-type`, `icon`, `git-branch-name` and `additional-projects` from it; the user may rename or trash it through «Рабочая папка» like any file), delete user files for good — a deletion goes to the system trash or does not happen, touch the files of the program (`workbench.html`, `product.json`) without the title bar button, write a user setting of the editor other than an empty `claudeCode.claudeProcessWrapper`. Root-project editing, schema migrations, AI client configuration live in Host. Extension's correct response to «I want to add a root project» is to direct the user to the Host wizard.

## Architecture

### Layer Separation

| Layer | Rule | Why |
|-------|------|-----|
| `core/` | No vscode imports | Testable with vitest, no VS Code runtime |
| `vscode/` | Wraps `core/` with VS Code APIs | Thin glue layer |
| `page/` | DOM only: no `vscode`, no Node. Imports only the browser-safe part of `core/titlebar/` (`protocol`, `fileUrl`, `layout`, `drag`) | The title bar page runs inside the window's renderer, not in the extension host. Its own `tsconfig.page.json` (DOM types, no Node types) makes the compiler hold the border |

#### Title Bar tabs (DUE070)

Tabs in the title bar of the program's windows, one per row of «Активная Работа», and one Layout button with a popup around it; on macOS the title bar is 12 px taller and the coloured line under the tabs takes the extra height (DUE073). Design and decisions: `@DUE070/design.md`, `@DUE073/design.md`. Everything else in the window stays as it is; without the patch the program looks as it does today.

#### Parts

| Part | Files | What it does |
|------|-------|--------------|
| The patch | `core/titlebar/patch.ts`, `strip.ts` (pure), `vscode/titlebar/patcher.ts` | Reads and writes `workbench.html`, on macOS the workbench bundle, and `product.json` of `vscode.env.appRoot`; keeps the page files in the global storage |
| The channel | `core/titlebar/protocol.ts`, `vscode/titlebar/channel.ts` | A WebSocket server of the extension in each window; tabs from `IntentsRuntime`, five actions on messages |
| The page | `page/loader.ts`, `page/titlebar.ts` → `dist/page/` | Draws the bar and the popup, reads the visibility of the panels, sends clicks and drops |
| The model | `core/titlebar/tabs.ts`, `layout.ts`, `drag.ts` | Labels and colours of the tabs, their widths and what is cut off, the drag |
| The button | `vscode/titlebar/titleBar.ts` | Context keys, the four commands, the channel at activation |

#### The patch

- **Where.** `workbench.html` is looked for under `<appRoot>/out/` at `vs/code/electron-browser/workbench/` (VS Code, VSCodium, Positron, Antigravity IDE) and `vs/code/electron-sandbox/workbench/` (Cursor). The relative path is the key of its checksum in `product.json`; no key is written in the code. The button is shown (`duet.titlebar.supported`) on macOS and Windows when the file is found, and only where Duet is set up (`duet.hasPointer`): without the pointer the side bar asks to install and start Duet, and nothing of the title bar is registered; Windows is written by the same rules and has not been run.
- **The line.** `<!-- duet-titlebar --><script type="module" src="vscode-file://vscode-app/<global storage>/titlebar/loader.js"></script>` right before `</html>`. All `vscode-file` addresses come from `core/titlebar/fileUrl.ts:vscodeFileUrl`: every segment percent-encoded, a Windows drive as `/c:/`. The line names one data folder: a run of the program with another `--user-data-dir` cannot load it and keeps the stock bar.
- **The taller title bar (DUE073), macOS only.** In `out/vs/workbench/workbench.desktop.main.js` (key `vs/workbench/workbench.desktop.main.js`) the title bar getter of macOS has `(this.isCommandCenterVisible?<35>:this.macTitlebarSize)`; the patch makes it `(this.isCommandCenterVisible?<35>+12/*duet-titlebar*/:this.macTitlebarSize)` (`strip.ts`). Only the branch with the command center grows, so the bar is 47 px with it and keeps its 32/28 px without it. The bundle is read and written as bytes (`latin1`). It takes part in the patch only when the expression or Duet's edit (with any number) is found exactly once and its checksum is in `product.json`; otherwise it is left alone and the tabs work on a 35 px bar. On Windows the bundle is not touched: the getter there is another one. The program keeps its bundle in a cache that a window reload does not drop, so the taller bar comes and goes with a full restart of the program (checked on a copy of 1.148); the tabs follow the reload as before.
- **The checksum.** SHA-256 of the file's UTF-8 bytes (of the bundle's bytes), base64 without `=`, put in place of the one old checksum in the text of `product.json`; the JSON is never written anew, and an old checksum found other than exactly once is refused. Taking the patch off gives back every file byte for byte, and with them the signature of the bundle (checked on a copy of VS Code 1.148 with `cmp` and `codesign --verify --deep --strict`).
- **State** (`duet.titlebar.state`), read from the files at activation and on every focus of the window, never stored. The line decides the side; «checksum matches» below means every checksum matches its file, the bundle's too when it takes part. A bundle without the edit under the line is `on`: switching the tabs off and on again adds the edit:

  | `workbench.html` | checksum matches it | State | Button |
  |---|---|---|---|
  | no Duet line | yes | `off` | `$(circle-large-outline)` «Включить вкладки в заголовке» |
  | the Duet line | yes | `on` | `$(circle-large-filled)` «Выключить вкладки в заголовке» |
  | the Duet line | no | `half-on` | `$(warning)` «Завершить включение…» |
  | no Duet line | no | `half-off` | `$(warning)` «Завершить выключение…» |

- **A command** runs in one critical section: the lock `DuetData/titlebar.lock`, one for the machine, so no two windows patch at once whatever their program or data folder (pid and a random mark, created exclusively; stale when its process is gone or it is older than 15 s, taken over by renaming it aside; released only by its holder; a command waits for it up to 20 s), then the files are read and the state decided anew, then `workbench.html`, the bundle and `product.json` are written in that order, each through a temporary file and a rename, then they are read again. `enable` and `disable` need a consistent state and do nothing when it already is theirs; `finish` brings the bundle to the side of the line and writes the checksums of the files on disk, and never touches `workbench.html`. There is no rollback: every state a cut-off command leaves is recognised and finished by one press. On success the window is reloaded, with no notice of Duet's own. The program's «installation is corrupt» warning in reloaded windows until a full restart (it keeps the checksums it read at start) is left as it is: neither hidden nor commented (decided by the user, D7 and the code review). On failure the window is not reloaded and one line names the state on disk and the reason: no rights to write `<file>`, the program run from outside Applications, the format of the program changed.
- **Risks the user accepted (D8).** While the patch stands the signature of the bundle is broken. macOS checks it when an app is first run from a path; a copied, moved or migrated patched program may be refused. The way back is reinstalling the program; settings, extensions and Duet's data live outside the bundle. An update of the program replaces the bundle: the patch is gone and the button says «off».

#### The page files and the loader

The global storage folder `titlebar/` holds `loader.js`, the page versions `page-<hash>.js` and `current.json` (`{"page": "page-<hash>.js"}`). The extension writes the version it carries when the button enables the patch, before the line, and at every activation while the line stands; `current.json` last and atomically. Old versions are never removed: a live extension of another version in another window may name any of them.

`loader.js` is a **frozen contract**: Chromium may serve it from cache for as long as the line stands, so no change of it may be relied upon. It reads `current.json` with `cache: 'no-store'`, imports the version, calls its `mount(ctx)`, which returns `dispose`; `ctx.upgrade(name)` replaces the running version — `dispose`, import, `mount`, one at a time. Starting is the call of `mount`, so A → B → A works without a reload.

#### The channel

- **Handshake.** Only while the line stands, the extension of each window with a folder opens a `WebSocketServer` on `127.0.0.1:0` (`ws`, bundled into `dist/extension.js`) and writes `{port, token}` to `<storageUri>/titlebar.json` (mode 600, atomically); it closes the server and removes the file on deactivation. The page takes `workspace.id` and `userDataDir` from `window.vscode.context.resolveConfiguration()`, reads `<userDataDir>/User/workspaceStorage/<id>/duet-org.duet/titlebar.json` and connects to `ws://127.0.0.1:<port>/?token=<token>`. It tries every 500 ms for 30 s, then every 5 s while the window lives, and after a lost connection keeps the tabs drawn and starts again. A window without a folder has no storage and no channel: its bar stays stock.
- **Protection.** Only the origin `vscode-file://vscode-app` with the token (compared in constant time) is let in; messages over 64 KB and anything that does not parse are dropped. The extension does only five things: send the tabs, run `duet.intents.switch` for a key `getActive()` shows, write an order of exactly the shown keys, run one of the four layout commands, show once per window that the page found no places in the bar.
- **Messages** (`type`): from the page `hello {page}`, `switch {key}`, `reorder {id, keys}`, `layout {action}` (`left`, `right`, `bottom`, `customize` → `workbench.action.toggleSidebarVisibility`, `toggleAuxiliaryBar`, `togglePanel`, `customizeLayout`), `status {ok, missing}`; from the extension `upgrade {page}`, `tabs {tabs}`, `reordered {id, ok, tabs}`. `hello` and `upgrade` are frozen: a page whose version differs from the one the extension carries is told to load it, and is answered nothing else. `tabs` go to every page on every `IntentsRuntime.onDidChange`; `reordered` answers exactly one `reorder`, after the order is written.

#### The page

It waits up to 20 s for `.part.titlebar > .titlebar-container` with `.titlebar-center` and `.titlebar-right`; without them it changes nothing and sends `status`. It builds its elements with `createElement`/`textContent` (the workbench enforces Trusted Types and allows no inline script), keeps the tabs and the Layout button in the top `min(100%, 35px)` of the bar and gives the coloured line everything below that, 3 px on a stock bar and 15 px on the taller one, lays them over the drag layer of the bar (`z-index`, `-webkit-app-region: no-drag` on every interactive part, so a real click lands on them and the empty bar still moves the window), and only after the first `tabs` puts `duet-tabs-on` on `.monaco-workbench`, which hides the stock content of the centre and the right part (on macOS also of the left; on Windows the menu and the window buttons stay). Everything an instance owns is tied to its `AbortController` and goes in `dispose`.

The visibility of the panels for the popup is read from `nosidebar`, `noauxiliarybar`, `nopanel` on `.monaco-workbench` and followed with a `MutationObserver`. The popup closes on a press outside it, on Escape, and when the window loses focus (a press in a webview never reaches the page).

#### Tabs, layout and drag

- **Tab** (`tabs.ts:titleBarTabs`): emoji, a space and the label of `activeRowText` — `🤖 1: New Claude Chat`, no ticket number, no red dot, no number past the ninth row. The tab of the own window is active: the saturated window colour, white text; the others the same colour at one fifth over the grey bar (`backdropColor`), dark text. A window without a colour is dark grey (`INCOGNITO_COLOR`, D4). The active tab, and only it, carries a second, smaller line in a monospace font, in a light shade of the window colour (`protocol.ts:tabTag`): the ticket number, or `biz` for a workspace window. On a bar at least 10 px taller than the 35 px of the tabs (macOS with DUE073) it stands under the tab, in the line, and the label keeps its place; on a lower bar it stands right under the label, inside the tab. A 3 px line of the active colour runs under the bar; in a window that has no row of its own it is the dark grey, and no tab is active.
- **Layout** (`layout.ts:layoutTabs`, D3): tabs that fit keep their widths (at most 240 px) and the group is centred on the bar, moved only as far as needed to stay between the system buttons and the Layout button. Tabs that do not fit shrink, the widest first, to a common width; a narrow tab takes less padding so the emoji and the number show. When even 56 px each does not fit, the start of the order is shown and the rest is cut off on the right; the own tab is always shown, in the last place when it is beyond the start. The Layout button stands three button widths from the right edge (left of the window buttons on Windows).
- **Drag** (`drag.ts`, D2): a press moved by more than 4 px is a drag, less is a click. The tab follows the pointer within the group, a neighbour gives way in 150 ms once the leading edge passes its middle, and the tab settles into its place on release. A drop is told by a neighbour (`dropPlace`), and the full order is built with the hidden keys in their order (`placeInFull`). Escape, a drop outside the group, a change of the set of windows or of the width of the bar cancels it. After a drop the page draws the new order and sends `reorder`; until `reordered` with that id it holds incoming tabs and starts no new drag, and a press then is neither a drag nor a click (`TabsFeed`). A refusal or a lost connection ends the wait with the last tabs the extension sent.

## Engineering Principles

| Principle | Rule |
|-----------|------|
| **Thin shell** | `vscode/` is only wiring. All non-trivial logic in `core/`. Logic in shell beyond a one-liner → extract to `core/` |
| **No framework imports in core/** | `core/` has zero VS Code imports. Testable with plain Node.js + vitest |
| **Unit tests for core/ only** | Don't mock VS Code APIs. Test pure `core/` functions directly. Shell is validated by TypeScript + integration tests |
| **Pure functions over state** | Prefer explicit args over closures capturing module state |
| **FileSystem DI** | `core/` uses `FileSystem` interface for all file I/O. Tests inject mock FS |
| **Spec-driven** | Code + spec changes in same commit. Read `spec/` before changes, update after |

### Key Decisions

| Decision | Rationale |
|----------|-----------|
| Pointer-based config | `pointer.ts` reads `~/.org.ve68.duet` for paths, `{machine}.json` for port |
| Backend HTTP API as data source | `DuetApiClient` — all entity data via `/workspaces`, `/scan` |
| `WorkspaceEntity[]` sync pattern | Load once on activation, pass to providers, update on refresh. No per-node HTTP calls. The same list feeds the rules of resolution (`core/workspaces.ts`), so no rule asks the server |
| The first folder of a window is its workspace (DUE063) | A session takes its prompt, skills and working directory from the first folder, so every choice of «the window's workspace» — the highlight in «Все проекты», the ПРОЕКТ panel, the chat's cwd, the deploy of instructions — is the first folder. The old rule «a meta workspace among the folders wins» is gone: it dates from windows where the meta workspace could stand anywhere. The first folder counts only when it **is** the folder of a registered workspace — its absolute path equal to one in the registry (`core/workspaces.ts:windowWorkspace`, `workspaceByPath`), never the nearest project up the tree. One exception: the agent tiles of the chat chooser ask the disk, not the registry — the first folder has a `context.json` with a numeric `version` and an `INDEX.md` with a `name` (`readWorkspaceManifest`) — because the Duet wrapper, which has no registry, decides the same way and both must compute one launches folder ([Agent chats](#agent-chats-due069)). A window whose first folder is a ticket folder, a subfolder of a project or a repo has no Duet project: nothing is highlighted, not even a root, the ПРОЕКТ panel shows its info node, the bin has no home, the new-ticket button has no target and says so, the chat refuses. Ticket windows take their identity and their owner from their workspace file (Window markers) |
| FileSystem interface (`fs.ts`) | DI for testing without mocks. Besides reading and writing it has `link` — a second name for a file that never overwrites (`EEXIST`), how a launch request appears whole or not at all — and `chmod`, which does nothing on Windows |
| git clone via spawn | System git handles auth (ssh-agent, credential helper) |
| Workspace files | Multi-root workspace for repo + Drive folder |
| Window markers, not ticket fields | Whether an intent is active is a fact about windows of one program on one machine; it lives in `DuetData/intents/<program>/`, never in the ticket on Drive |
| A board of tickets per window, fed by the file events of the project folder | Agents and people change the workspace folder past the extension, so the folder itself is the source every window shares and its file events are the signal; no message between windows could be. The board (`intents/board.ts`) owns what was read and alone decides when to read; the bin view only shows it. Ticket folders lie on a cloud drive, so nothing is read while the rows are hidden and an event about the shelves costs three `stat` calls |

### Data Sources

Extension does NOT read Duet's `settings.json`. Of Duet's configuration it reads only pointer + machine config. Of the editor's settings it reads the global value of `claudeCode.claudeProcessWrapper` ([Agent chats](#agent-chats-due069)) and `files.exclude` and `explorer.excludeGitIgnore` (row below):

| File | Reader | What Extension uses |
|------|--------|---------------------|
| `~/.org.ve68.duet` | `pointer.ts:readPointer()` | `duetDataPath`, `duetConfigPath`, `machine` |
| `DuetConfig/{machine}.json` | `pointer.ts:readMachineConfig()` | `port` (for backend API) |

It also reads the workspace folder straight from disk, without Backend:

| What | Reader | What Extension uses |
|------|--------|---------------------|
| `<workspace>/context.json` | `intents/tickets.ts:readWorkspaceManifest`, `pathUtils.ts:formatWorkspaceReference` | only that the folder is a workspace: a JSON object with a numeric `version`. `name`, `icon` and `ticket_code` are no longer there (DUE063) and are not read from it |
| `<workspace>/INDEX.md`, frontmatter | `intents/tickets.ts:readWorkspaceManifest` (first 8 KB, top-level keys only), `pathUtils.ts:formatWorkspaceReference` (`name` only) | `name` (Copy @-Path, window marker, chat name), `icon` (intent rows, notepad tab label), `ticket-code` — three capital letters, `inherit`, or none (the chat's ticket check). Read from disk for two reasons: an intent window marks itself before Backend answers, and Backend puts a default icon (`📁`/`📦`) where the project has none, while the intent rule is «no icon — no emoji». The code of a new ticket is the server's to read, at the moment of creation |
| `<workspace>/work/`, `<workspace>/backlog/` | `intents/tickets.ts:TicketReader` | folders right inside them whose name fits the ticket-number rule (`pathUtils.ts:parseTicketFolderName`, the grammar Copy @-Path uses); `archive/` (up to three grouping folders) only to find one ticket by number |
| Ticket `INDEX.md` | `TicketReader` | Reads `parent`, `ticket-type`, `routine-type`, `icon`, `git-branch-name` and `additional-projects`. Start with 2,048 bytes. If a header might continue, read the file under the same timeout. Cache verified headers by mtime and size. A letter in the number takes precedence over `ticket-type`. |
| `<project>/.vscode/duet-intents.json` | `intents/binOrder.ts` | order of the bin |
| `DuetData/intents/<program>/` | `intents/markers.ts:MarkerStore` | window markers, order of active intents |
| The window's `workbench.colorCustomizations` | `vscode/intents/IntentsRuntime.ts` | the colour in force, written into the window marker |
| The folder of the shown ticket, whole | `folderView/snapshot.ts:readSnapshot` | names and kinds of everything in it, read into memory; file content is never read |
| `<owner>/.vscode/duet-work-order/<number>.json` | `folderView/order.ts` | the pinned rows of a ticket: per folder, a list of pinned folders and a list of pinned files |
| `DuetData/views/work/tickets/<owner folder>/<number>.json` | `work/viewFiles.ts` | what is expanded in a ticket, with the «одна папка за раз» rule and its level |
| `DuetData/views/work/windows/<program>/<window key>.json` | `work/viewFiles.ts` | the eye, «показывать открытый файл», the depth of the plus button — of one window |
| `<first folder>/.claude/agents/**/*.md` | `agents/agents.ts:readAgents` (each file whole up to 1 MiB, the frontmatter parsed by the `yaml` package as Claude Code parses it) | `name`, `description`, `icon`, whether `initialPrompt` is there — the agent tiles of the chat chooser's Claude card |
| `DuetData/bin/claude-wrapper[.exe]`, `DuetData/bin/claude-wrapper.json` | `agents/wrapperSetting.ts:readWrapperInstall` | whether Host installed the wrapper, and its `protocol` |
| `DuetData/workspaces/<project>/chatLaunches/` | `agents/launches.ts` | the requests of the button and the `result:` lines a wrapper appends; `wrapper.log` is only opened for the user |
| `files.exclude`, `explorer.excludeGitIgnore` (with the scope of the ticket's project folder) and the `.gitignore` files from that folder down to the ticket and inside it | `vscode/work/WorkView.ts:readFilter` | what Explorer hides, to hide the same |

All entity data flows from Backend:

| Source | Method | Data |
|--------|--------|------|
| `GET /projects` (alias `GET /workspaces`) | `apiClient.workspaces()` | `{ "projects": [WorkspaceEntity], "workspaces": [WorkspaceEntity] }`: every project with `absolute_path`, `parent_id`, `meta`, `description`, optional `git_repos` map and `ticket_code` — `ticket-code` of its `INDEX.md` as written (`"DUE"`, `"inherit"`) or `null` |
| `POST /scan` | `apiClient.scan()` | Triggers backend rescan |
| `POST /deploy-instructions` | `apiClient.deployInstructions(paths)` | Asks backend to deploy `GeneralPurpose` and the `skills` and `mcp_servers` of the project of the first path into its Drive folder; the other paths take no part. Fire-and-forget |
| `POST /tickets/{action}` | `apiClient.ticketAction(action, args)` | `new_ticket` (`name`, `project` — the name of the window's project; the server takes the code and `additional-projects` from it), `move_ticket`, `tickets` (the worktrees of a ticket); see [New ticket](#new-ticket) |

`WorkspaceEntity[]` (from `/workspaces`) is kept in memory and feeds the views — «Все проекты», ПРОЕКТ, Корзина — the chat chooser and, through `vscode/registry.ts`, the commands registered apart from them (opening a workspace or a ticket). All rebuild on project folder change (no HTTP) and reload on `duet.refresh`.

**Root workspace configuration is Host-only.** Extension intentionally has no add/remove/reorder commands and no write path to `settings.json` or `{machine}.json` (see /spec/PRODUCT.md → File Ownership). All edits go through the Host wizard.

### Data Flow

```
activation → apiClient.workspaces() → WorkspaceEntity[] → WorkspaceTreeProvider  («Все проекты» view)
                                                        → WorkspacePanelProvider (ПРОЕКТ view)
                                                        → BinProvider, ChatChooser, vscode/registry.ts

refresh    → apiClient.scan()
           → apiClient.workspaces() → updateWorkspaces() on every holder
```

Both providers are synchronous wrappers around a snapshot:

- **«Все проекты» view** (`WorkspaceTreeProvider`) works over `WorkspaceEntity[]` — the full list of workspaces loaded once on activation. Each entity carries `meta`, `git_repos` (`Record<alias,url> | null`), and `parent_id`; role differences (meta / root / has git products / regular) are derived from these fields rather than from a `type` enum. A project has git products iff `git_repos` has one or more aliases; it may still have nested Drive child workspaces. The workspace of the window — its first folder, and only it — is highlighted.
- **ПРОЕКТ view** (`WorkspacePanelProvider`, view ID `duet.context`) works over the same `WorkspaceEntity[]` and the window's first folder; the tree is built by the pure function `core/tree/workspacePanel.ts:buildWorkspacePanel`. What the panel shows: [UI.md](UI.md).

**Tree order:** owned by Backend's `/workspaces` response (see /spec/PRODUCT.md → Invariants). `core/tree/workspaceTree.ts` is a passive view that preserves API order and never re-sorts.

**View IDs do not change with the vocabulary.** `duet.contexts` («Все проекты»), `duet.context` (ПРОЕКТ) and the commands `duet.contextSettings`, `duet.contexts.select` keep their IDs: VS Code remembers where a view lies by its ID, and «Все проекты» has been moved to the second side bar.

#### Rules of resolution (DUE063)

The server and the extension count the same rules (`core/workspaces.ts`); the extension counts them from the registry and from paths, never asking the server, because a window labels itself before the server answers.

| Rule | Function | What it says |
|------|----------|--------------|
| Tickets workspace of W — a *desk* is a workspace with `ticket-code: inherit` | `ticketsWorkspaceOf` | W itself when its `ticket_code` is a code of its own; for `inherit` (a desk), the nearest ancestor by `parent_id` with a code of its own — never a workspace without a code or another desk between them, which neither are its tickets workspace nor come into its window; no ancestor with a code — an error that names W; no `ticket_code` — W has no tickets. `inherit` is never a code (`ownTicketCode`). That the tickets project is an ancestor follows from today's limits of the system, so it is called tickets workspace, not parent |
| Owner of a ticket | `ownerOfTicketPath` (for a ticket window, of the ticket folder its file lists: `IntentsRuntime.own.ownerPath`) | the folder above the nearest shelf up the path of the ticket folder: `work/` or `backlog/` right above it, or `archive/` up to three grouping folders above it (`archive/202611/DUE062_…`). Path shape only — a folder that moved or is gone still has its owner |
| Additional projects of a ticket | `TicketReader.additionalWorkspaces`, `additionalWorkspaces`, `ticketRepos` | Resolve the nearest explicit `additional-projects` locally. No field means follow the parent; `[]` stops. Index all three shelves once if needed, including up to three grouping levels. A missing, duplicate, cyclic or unreadable link is an error: the window opens with the owner alone and says why. An address that names no registered project costs the window only that folder, with a warning. Repos: each additional project brings the nearest non-empty `git_repos` up its tree and its own `reference_repos`; without any, the owner does |

## Local chat chooser (DUE051)

`duet.chats.open` contributes a stock `editor/title` add button and a Command Palette entry, with no user-settings or keybinding changes. It reveals at most one unfinished chat-chooser webview (Russian label `Новый чат`) per window. The chooser shows only available `anthropic.claude-code` / `openai.chatgpt` extensions; neither available produces an explanatory empty state. The Claude card opens new chats with an agent of the workspace, or a plain one ([Agent chats → The Claude card](#the-claude-card)); opening a chat from Claude's local history is not connected — the history is shown, and a row says so. User-facing labels, progress and Duet-generated errors follow the approved Russian mockup; provider diagnostics and saved conversation names are preserved as supplied. VS Code's public extension registry does not distinguish missing from disabled providers, so the empty state asks the user to install or enable them instead of claiming which condition applies.

The window context comes from `IntentsRuntime.own`, not the selected sidebar row. The first folder of the window must be `own.workspacePath`; the chat is named after that project (`name` of its `INDEX.md`). In a ticket window the ticket's number is checked against the `ticket-code` of the project that owns it (`own.ownerPath`), not of the first folder; a window whose folders list no ticket folder is refused in one line — in a ticket window built around a workspace with `ticket-code: inherit`, whose first folder has no code of its own, the chat is made. The known codes are collected as before, from the `INDEX.md` of every registered workspace; the code of the first folder is counted by the rule of the tickets workspace, so the window of such a workspace knows the code it inherits. `ChatScopeReader` reuses `readWorkspaceManifest` and caches by the stamp of `INDEX.md`. No backend route is added. Remote/virtual workspaces are unsupported. Session membership requires exact normalized cwd in the window's roots and an exact, case-insensitive whole ticket ID in the first human request (including program/routine forms). Without a current ticket, known ticket prefixes exclude ticketed chats; incomplete provenance/registry/metadata is not silently treated as an unticketed chat.

`core/chats/sessions.ts` reads bounded local JSONL prefixes via FileSystem DI, caches summaries by mtime/size, formats known Claude command envelopes as readable slash-command titles without changing membership input, excludes subagents and unfinished Duet preparations, and never sends transcripts to a model. Codex's paginated `thread/list` supplies names/current metadata with explicit top-level source kinds and cwd filters; SQLite is not read. Display pagination does not limit the count. Both provider lists are ordered by session creation time descending, not file modification or last activity; unknown creation times sort last. The row timestamp shows creation time too. The number is count + 1 for this provider and scope only. Initial input is the exact ticket ID or the user-specified Russian text `Новый Чат`; the saved name is `<ticket or workspace name> (N)`.

New Codex conversations use the selected `chatgpt.cliExecutable`, otherwise the installed extension's bundled platform executable, never PATH fallback. Its experimental schema is checked before creation. A separate stdio `codex app-server` receives experimental API opt-in and explicit workspace cwd (the first folder), all runtime workspace roots, danger-full-access sandbox and approval policy never (the app-server equivalent of --dangerously-bypass-approvals-and-sandbox). The thread/start response verifies runtimeWorkspaceRoots at the top level, falling back to optional thread environments only if the primary field is absent. The first turn completes and `thread/name/set` persists the name before the process releases its writer and the shell opens `openai-codex://route/local/<id>` with `chatgpt.conversationEditor`. No client configuration is edited and editor continuation uses Codex's own settings. The full-access choice applies to preparation, including MCP calls, and the chooser states explicitly that the first message can change files without approval prompts. Interactive requests that still require user input are not answered on the user's behalf.

The stock cancellable notification is visible immediately on the new-tab action, uses a neutral title with preparation/opening messages as changing stages, and shows no invented percentages. A disabled creation action has an adjacent explanation, tooltip and aria-describedby reference. Session creation times use relative Russian labels with the full local date/time in a tooltip. Unrelated extension registry changes do not cancel a running operation; loss of Codex availability or a workspace-root change does. Double clicks cannot create a second operation. Exact TabInputCustom URI/viewType establishes handoff; new names are checked with a bounded wait and the native title truncation rule. A title mismatch after handoff closes the chooser with a warning, not another creation or archive. Old native tabs may say "Codex" because the third-party title loader only queries its 50 newest interactive threads; saved names in the chooser remain available. Internal Codex renderer errors are not duplicated or inspected through a private DOM.

A local journal under `ExtensionContext.globalStorageUri/chat-preparations/` stores only preparation IDs, scope hashes, names and phases. Cross-window number reservations use per-operation atomic local files with a non-waiting bakery protocol; dead processes and previous boots do not retain a reservation. Cancellation interrupts the owned turn, closes its transport and reversibly archives only its own unhanded preparation. Failed opening retains the same ID for explicit recovery or discard. A corrupt journal fails closed without deleting unknown data; the chooser names the exact record and directory, offers to reveal that directory, and explains that the record must be repaired or restored before refreshing. JSON-RPC error.message is shown as bounded plain text; stderr and raw error payloads are not displayed. Handoff is marked before disposing the chooser, so disposal never cancels/archives the native editor's writer. No transcript, settings or ticket content is written into the workspace folder.

Logic and orchestration live in `core/chats/`; `vscode/chats/` supplies extension discovery, current window roots, progress, webview and native tab effects. The agents of the Claude card come from one `core/agents/card.ts:AgentCard` per window, which the controller subscribes to (`ChooserAgents`) and copies into `ChooserState.agents`; the card is not part of `busy` or of the provider listing, so a refresh of the history and a Codex operation leave it alone, while a running Codex operation disables the tiles like every other action. CSP permits only nonce-tagged local inline code/styles; session text and agent fields are inserted using textContent, the page receives only the model (no injected logic besides the existing pure helpers), and incoming actions are checked against fresh context/catalog, the owned recovery journal, or the agent names the card shows. This feature owns only its child Codex process, never Backend or unrelated sessions.

## Agent chats (DUE069)

An agent tile in the Claude card of the chat chooser opens a new Claude Code chat tab that runs one agent of the window's workspace: its file becomes the system prompt (`claude --agent <name>`). The Claude extension for VS Code takes no agent, so the agent travels by a file: the tile (below, *the button*) puts a *launch request* into the project's launches folder and opens the tab; the program named in `claudeCode.claudeProcessWrapper` — the Duet *wrapper*, through which the Claude extension launches every `claude` — takes the request and adds `--agent <name>`. The wrapper is one per machine, installed by Host into `DuetData/bin/` ([Host → Deploy Service](../../host/spec/COMPONENT.md)); its logic is `packages/backend/claude_wrapper.py` ([Backend](../../backend/spec/COMPONENT.md)), which also gives a resumed chat the agent it started with. Design and decisions: `@DUE069/design.md`. What the user sees: [UI.md → The Claude card](UI.md#новый-чат--the-claude-card-of-the-chat-chooser-due051-due069). The agents were first a tree view of their own (`duet.agents`); the user moved them into the chooser (decision Р9, 2026-11-29) so that a new chat has one entry point, and the view and its command `duet.agents.newChat` are gone.

Logic lives in `core/agents/` without `vscode` and with the disk behind `FileSystem`; `vscode/agents/` is the glue.

### Agents

- One tile per agent file that Claude Code 2.1.332 loads, under the name it loads it by (`agents.ts:readAgents`, `agentOf`). The ground truth is `src/test/unit/fixtures/claude-agent-loading.json`: 145 cases run on the real Claude Code binary (stream-json `initialize`, isolated `HOME` and config), and `agents.test.ts` asserts for every case that the card shows the file exactly when Claude Code loads it, with Claude Code's name and description, except the cases listed there with the rule that refuses them (the request line and duplicate names, below). Retired and generated agents (below) are rules of Duet's own that no case covers; unit tests do.
- The files, as Claude Code finds them: every `*.md` (the extension in lower case; hidden files too) in `<first folder>/.claude/agents/` and its subfolders, symbolic links followed to files and to folders. Each real folder is read once (`agents.ts:findAgentFiles`, `FileSystem.realpath` and a set of the real folders visited), as Claude Code does: a link back up ends there with no copies, and two links to one folder read it once; there is no depth limit. One physical file reached by two paths — two links to it, or the file and a link beside it — counts once, under the first of its paths: the entries of a folder are taken in the order of their names, a folder's with a separator after it, so the walk meets paths in their sorted order (`eachFileOnce`). Two different files with one name stay a duplicate (below). A file larger than 1 MiB is skipped, as Claude Code skips it; a smaller one is read whole.
- The frontmatter, as Claude Code reads it (`agents.ts:readAgentFrontmatter`): BOM dropped; the text matched by Claude Code's own fence regex `^---\s*\n([\s\S]*?)---\s*\n?`, copied from its code — so the frontmatter ends at the first `---` after the opening one, even inside a value (`description: a---b` reads `a`), and a body line `---` closes a frontmatter that has no closing fence. That text is parsed as YAML 1.2 with the core schema by the `yaml` package (Claude Code uses `Bun.YAML.parse`), `agents.ts:parseYaml`: the last of two equal keys wins; `yes`/`on`/a date are text, `True`/`010`/`.inf` are not; tags are not resolved (`resolveKnownTags: false`), so `!!binary aGk=` and `!!timestamp 2001-12-14` stay the text written, as for Claude Code; `<<` merges, and a quoted `"<<"` or `'<<'` merges too, as in Bun (the `yaml` package merges only a plain one, so a quoted merge key is made plain before the document becomes values). A `<<` whose value is not a map (`<<: hello`, `<<: [hello]`, an empty `<<:`) does not fail the frontmatter, as it does not for Claude Code: the `yaml` package throws «Merge sources must be maps or map aliases», and then the text is parsed again with merging off and the top-level `<<` key dropped. Known difference: in such a document the valid merges are lost too (`<<: [{name: x}, hello]` gives no `name`), and a `<<` key below the top level stays a plain key there; what Bun does in these mixed cases was not probed. When that fails, Claude Code's second pass, also copied from its code: every top-level `key: value` line whose value is not quoted (or a `[…]` list) and contains one of ``{}[]*&#!|>%@` `` or `: ` gets its value double-quoted, leading tabs become spaces, and the text is parsed again — so one broken line makes a comment after another value part of that value (`name: reviewer # c` then loads as `reviewer # c`). A document that is not a map has no fields. Nothing else interprets YAML by hand.
- Claude Code's loader checks, in its order (`agents.ts:claudeAgentProblem`): `name` a non-empty string, not starting with `-`, at most 256 characters (`.length`), no `:` after `normalize('NFKC')` (reserved for plugin agents); `description` a non-empty string (a blank one is valid); a top-level `PreToolUse`, `PermissionRequest` or `PreSkillShellCommand` that holds anything but an empty list, or a `hooks` that is set but not a map, drops the agent. The description is then Claude Code's: a literal `\n` becomes a line break. An agent Claude Code refuses is dropped from its list, and a VS Code chat runs with `--output-format stream-json`, where an unknown `--agent` is not an error: the chat would start with the default prompt while the wrapper reports `agent-added`.
- Duet's rule for the request line (`launches.ts:agentNameProblem`): one line, no control characters, no whitespace at its ends — the button and the wrapper trim a request value (JavaScript's `trim()` set), so a name such as `"  Soc  "`, `"rev\tiewer"`, the `reviewer\n` of `name: |`, or one ending in a no-break space would reach `--agent` changed. Claude Code loads such agents; the card does not show them.
- `icon` is Duet's own field (Claude Code ignores unknown fields): the first character of the first line of its text — one grapheme, so an emoji of several code points (a ZWJ sequence, a flag, a keycap) stays whole and a word or a shortcode such as `:owl:` keeps only its first letter (`agents.ts:firstGrapheme`) — shown large on the left of the tile in a box that clips what does not fit — no icon, no emoji, and the tile starts with the name. The tooltip of the tile is the description. `initialPrompt` counts when it is text that is not blank, as for Claude Code, and changes nothing in the card: Claude Code sends it at every launch with `--agent`, so a chat of such an agent sends it again when it is resumed — a consequence of the wrapper, accepted by the user.
- An agent with `duet-retired` in its frontmatter, whatever the value, is not shown: Duet has retired it, and its file stays only for the chats that already run it (backend, `services/deploy_instructions.py`). Resuming such a chat does not change: the wrapper takes the agent from its history.
- A file Duet generated is not shown either (`agents.ts:duetGenerated`): its body opens with Duet's banner `<!-- AUTO-GENERATED by Duet from ` right after the frontmatter, the backend's own test (`services/deploy_instructions.py:_is_generated`); the banner elsewhere in the body does not count. Such a file is an agent of an instruction bundle that an earlier deploy put into the project folder: a project folder now runs `GeneralPurpose` ([Deploy Instructions Trigger](#deploy-instructions-trigger)) and an agent of Duet is chosen in BB, so the card offers only the agent files the user wrote. Resuming a chat of such an agent does not change.
- Files that share a name are none of them shown (`agents.ts:withoutDuplicates`): Claude Code loads the one whose path sorts last, but the request carries only the name, so a tile would promise a file the button cannot choose. The reason names the other files by their path below `.claude/agents/`. The check runs after the others, so a file that is skipped for another reason does not count.
- A file that is not shown is named, with the reason, in the output channel «Duet Agents», once per file and reason.
- What is not mirrored: Claude Code's deeper hook checks (a hook event's entries, guarded hooks nested in other fields) and its search of `.claude/agents/` in the parent folders of a working folder outside a git repository. In those cases the card may show an agent Claude Code drops, or hide one it loads. Files in linked folders are read but their changes are not seen by the watcher (it follows the real folder only), so such a change shows at the next refresh.
- Tiles are ordered by name without regard to case; names that differ only in case by the name, then by file (`card.ts:agentTiles`).
- The window has a Duet workspace when its first folder has a `context.json` with a numeric `version` and its `INDEX.md` a `name` (`readWorkspaceManifest`) — the rule the wrapper applies to its working folder, which is the first folder, so the button and the wrapper compute one launches folder. The registry is not asked. Otherwise the card says «Окно не открыто на проекте Duet»; no agents — «Нет своих агентов Claude Code».
- While a chooser page shows the card (`AgentCard.subscribe`, `vscode/agents/agentChats.ts:CardWatch`): one watcher on the first folder, `{context.json,INDEX.md,.claude,.claude/agents,.claude/agents/**}` — recursive, as the reader scans subfolders — and the changes of the window's folders, of the set of extensions and of the wrapper's readiness (`WrapperSetting.onDidChangeReadiness`) read the card again 100 ms after the last event. The watch ends when the last page closes; «Обновить» and a page opening read it too, and «Обновить» also runs the wrapper's procedure again (`AgentCard.refresh(true)`) — a page opening draws the last readiness.

### The Claude card

The agents part of the Claude card (`core/agents/card.ts:AgentCard`, its model `core/chats/view.ts:AgentCardView`, drawn by the page in `chooserHtml`): one `AgentCard` per window, created at activation (`vscode/agents/agentChats.ts:registerAgentChats`) and handed to `ChatChooser`, so that a launch outlives the page that started it and a page opened during the wait shows it. Instead of the tiles, one line, first match wins: a window problem (`windowProblem`: «Расширение Claude Code не установлено или выключено — без него Duet не откроет чат с агентом», «Окно удалённое — обёртка Duet работает только в локальном окне»); «Окно не открыто на проекте Duet»; «Нет своих агентов Claude Code»; the reason the wrapper is not ready ([The setting of the editor](#the-setting-of-the-editor); drawing asks the last readiness the procedure told, `WrapperSetting.current`; a press and «Обновить» run it again, and the procedure runs by itself when the setting changes, so a fixed or broken setting shows in the card without a reload). Without the pointer the card has no wrapper and says «Обёртка Duet не установлена — разверните бэкенд в Duet Host». The page sends `{action: 'agent', name}`; the card starts nothing for a name it does not show.

«Обычный чат» (`AgentCard.plainChat`) opens a new tab with the default agent. It is shown in every state of the card, the empty ones too. The plain chat and the tiles share one busy state of the card (`AgentCard.busy`, `AgentCardView.busy`; `waiting` is null while the plain chat holds it): while it is held both refuse to start and the page disables their elements — the wrapper gives a pending request to any new chat, so a plain tab opened during a launch would take the agent of the pressed tile, and a tile pressed while the plain tab's `claude` has not yet started would give its agent to that tab. That start comes after the open command settles: Claude Code 2.1.332 resolves `claude-vscode.editor.open` once the panel exists and starts the tab's `claude` some 100 ms later in the background, so the settling of the command proves nothing. Hence the plain chat is a launch like a tile's ([The press](#the-press), the same steps and checks, run again at the press), with a request that has no `agent:` line (`requestText` with `agent: null`): it publishes the request, opens the tab with `OPEN_CHAT_ARGS` and holds the busy state until the outcome, with the same deadline on the monotonic clock; the outcome expected is `result: no-agent` (`awaitLaunch`'s `expect`). Outcomes (`outcomeLine(null, …)`): *confirmed* — no line; *not launched* — «Обычный чат открылся без подтверждения обёртки: <reason>» with «Открыть журнал», or «Не удалось открыть вкладку Claude: <message>» when the open command failed; *unconfirmed* — the warning «Не удалось подтвердить запуск обычного чата» with «Открыть журнал». A request that cannot be published is the line «Не удалось положить запрос на запуск обычного чата: <message>», and no tab opens. When no wrapper would take a request — a window problem, no Duet project, a name that cannot name the launches folder, the wrapper not ready, no DuetData, or a check that throws — the plain chat publishes nothing and only opens the tab, holding the busy state until the open command settles and at most 15 s from the click on the monotonic clock, as a tile's open command is bounded (`openWithoutRequest`): a failure is «Не удалось открыть вкладку Claude: <message>», a command still running then the warning «Команда открытия вкладки Claude не завершилась за 15 с». The busy state is released in `finally`, after a failure too, and lives in the card, not the page, so a chooser closed and opened again shows it as it shows a wait. The link that started the open keeps focus (`aria-busy`, `aria-disabled`, not `disabled`) and shows a spinner and «Открываю…» after its text. It covers the card's own opens only, not a Claude chat started elsewhere (the Claude extension's own button, another window).

### The launch request

Folder: `DuetData/workspaces/<workspace name>/chatLaunches/` (`launches.ts:launchesFolder`), mode 700; whoever needs it first creates it — the button when it publishes, the wrapper when it logs. A workspace name that cannot be one path segment (a separator, a dot folder, a control character) is refused by the button.

**Id** `<deadline>_<rand>`: the click plus 15 s in UTC as `YYYYMMDDHHmmss`, then 8 lowercase hex characters (`^(\d{14})_([0-9a-f]{8})$`). Names sort as deadlines; the random part keeps an id unique through all its names. A pending request is valid while the UTC time truncated to whole seconds is not past its deadline; after that the wrapper ignores it.

**Body**, UTF-8, `key: value` lines, LF; a line splits at its first `:`, key and value trimmed:

```text
protocol: 1
agent: Socrates
created: 2026-11-28T15:30:00.123Z
workspace: DuetDev
```

The plain chat's request is the same lines without the `agent:` line. A request with no `agent:` line is the plain chat's; one whose `agent:` line is there but empty, or names an agent with a control character, is an error.

**States** are file names, and every change is a rename made by one owner:

| From | To | Who | When |
|---|---|---|---|
| — | `.<id>.tmp` | the button | writes the body, mode 600 |
| `.<id>.tmp` | `<id>.txt` (pending) | the button | a hard link (`FileSystem.link`, never overwrites), then the temporary name is removed: a request is never seen half written, and no window can rewrite another's |
| `<id>.txt` | `_<id>.txt` (taken) | a wrapper | a new chat before the deadline; the rename succeeds for one process only. It then appends `--- taken <ISO time> pid <pid>` and `result: agent-added` (a request with an agent), `result: no-agent` (the plain chat's, launched unchanged), or `result: error <reason>` |
| `<id>.txt` | `_expired_<id>.txt` | the button | the deadline passed, or the open command failed; fails when a wrapper already took it |

Only the new owner writes into a file after a transition: the wrapper into `_<id>.txt`, nobody into `_expired_…`. Arguments and environment of a launch go only to `wrapper.log`, never into the request. Files stay as a record for debugging; each press removes the files of requests whose deadline is more than 30 days old, in every state — `.<id>.tmp`, `<id>.txt`, `_<id>.txt`, `_expired_<id>.txt` — (`staleLaunchFiles`, `removeStaleLaunches`): such a request is long past its deadline, no wrapper takes it and no button waits on it. `wrapper.log`, its rotated copies and any other file are never removed.

**Protocol** `1` (`launches.ts:LAUNCH_PROTOCOL`, the same number in `claude_wrapper.py` and in Host's `release.json` and `claude-wrapper.json`) names this format, its transitions and its `result:` lines. Kept in every version: the `protocol:` line, the claim by renaming to `_<id>.txt` and the line `result: error …` — so a wrapper of any version can refuse a foreign request (`result: error protocol <n> unsupported, wrapper protocol <m>`) and a button of any version can read why.

### The press

A press of a tile (`card.ts:AgentCard.press`, the steps after the checks in `launches.ts:pressNewChat`, `awaitLaunch`):

1. Checks, each refused with its reason as the line of the card and nothing else done: the Claude extension `anthropic.claude-code` is installed; the window is local (`vscode.env.remoteName === undefined`); the first folder is a Duet project with a usable name; the wrapper is ready (the procedure below, run again at the press).
2. Creates the folder, removes stale files, publishes the request. When that fails, the line «Не удалось положить запрос на запуск чата с агентом X: <message>» and no chat.
3. Runs `claude-vscode.editor.open` with no session, prompt, column, group or full editor, and the options `{ programmatic: 'pin-to-panel' }` (`launches.ts:OPEN_CHAT_COMMAND`, `OPEN_CHAT_ARGS`): a new chat tab in the editor area, whose `claude` the Claude extension launches through the wrapper when the tab mounts. Without `programmatic` the Claude extension (2.1.332) also writes `claudeCode.preferredLocation = "panel"` into the user settings at every call, flipping the choice of a user who keeps Claude in the sidebar; with it nothing is written.
4. Shows the wait on the pressed tile — a spinner and «Открываю…» in place of its description (the tile keeps focus: `aria-busy`, `aria-disabled`, not `disabled`); the other tiles and «Обычный чат» are disabled — and polls `_<id>.txt` every 100 ms. The wait counts from the click on a monotonic clock (`performance.now()`, injected in `core/` as `LaunchClock`) and lasts the 15 s of the request, the open command included — the command is not awaited apart, so one that never returns does not hold the button; the wall clock only names the deadline for the wrapper.
5. One of three outcomes, the line of the card (`card.ts:outcomeLine`, `failureText`):
   - *confirmed* — `_<id>.txt` has `result: agent-added`: the spinner goes, no line. The line means that a wrapper took this request and chose the arguments with `--agent`, written before it starts `claude`; it does not prove that `claude` started with the agent (on POSIX the process that could tell is already `claude`);
   - *not launched* — it has `result: error …`, or at the deadline (at once when the open command failed) the button expired the pending request: «Чат открылся без агента X: <reason>» with «Открыть журнал»;
   - *unconfirmed* — the expiry failed because a wrapper took the request, and no `result:` line came within 2 s more: a warning «Не удалось подтвердить запуск с агентом X» with «Открыть журнал». The request is not taken back: the wrapper owns it.

A `result:` line counts once it is complete; a last line without its LF counts only when it already reads `agent-added`, `no-agent` or `error …`. The success a press does not expect — `no-agent` for a tile, `agent-added` for the plain chat — answers a request the press did not make and is *not launched*, «обёртка ответила ошибкой: no-agent». A press while another one waits, or while the plain chat waits, starts nothing, in this page or another. «Открыть журнал» opens `chatLaunches/wrapper.log` of the launch the line is about in an editor, or says in a notification that there is none yet; the page sends no path. A new press or the plain chat clears the line; so does closing the last chooser page.

An outcome no page shows is not lost: when no chooser page is visible at the end of the wait — closed, or hidden behind the chat tab that `claude-vscode.editor.open` opened in its group — a line other than *confirmed* is also a VS Code notification (error or warning) with «Открыть журнал». A hidden page keeps the line as well; a closed one keeps nothing.

### The setting of the editor

`claudeCode.claudeProcessWrapper` is machine-scoped: only the user settings of the editor hold it. The wrapper belongs to the machine and the extension of each editor (VS Code, Cursor, VSCodium, …) only points its own setting at it (`core/agents/wrapperSetting.ts`, `vscode/agents/wrapperSetting.ts`). In a local window with the Claude extension installed, the procedure:

1. reads `DuetData/bin/claude-wrapper` (`claude-wrapper.exe` on Windows) and `claude-wrapper.json` (`{"protocol": 1, "hostVersion", "release"}`);
2. when the launcher exists, the description names protocol 1 and the global value is empty, writes the launcher's path with `ConfigurationTarget.Global`; a value that is already the launcher is kept, another program's is never touched (decided by the user: no setting to opt out);
3. tells readiness: the launcher exists, the protocol is 1, the global value is the launcher (paths normalized, on Windows without case). Otherwise the reason: «Обёртка Duet не установлена — разверните бэкенд в Duet Host», «Обёртка Duet другой версии: …», «Настройка claudeCode.claudeProcessWrapper пуста, а записать в неё путь к обёртке Duet не удалось», «В claudeCode.claudeProcessWrapper указана другая программа — Duet не может выбрать агента»; when the check itself throws, «Не удалось проверить обёртку Duet: <message>».

It runs at activation, whenever `bin/claude-wrapper.json` is created, changed or deleted (a watcher on `bin/`, and one on `DuetData` for `bin` itself, which Host creates at its first deploy — the extension does not), when `claudeCode.claudeProcessWrapper` changes (`onDidChangeConfiguration`, `affectsConfiguration`; the procedure's own write of an empty setting comes back this way and finds the value kept), when the set of extensions changes, at every press and at «Обновить» of the chooser. One run at a time. A window opened before Host deployed the backend so learns of the installation without a restart. Readiness is a convenience, not a guard: a request of another protocol is refused by the wrapper itself. Claude programs started before the setting was written are not wrapped; open tabs get the wrapper at their next start (a window reload).

The setting and the agent card need the pointer only; they are registered at activation, before Backend is asked for anything (`registerAgentChats`). The chooser itself needs no Backend either. `WrapperSetting` tells the card when the readiness changes (`onDidChangeReadiness`) and keeps the last result (`current`); the procedure is the one above.

## Surface

### Tree Views

| View ID | Provider | Data source | Renders |
|---------|----------|-------------|---------|
| `duet.intents` (Активная Работа) | `IntentsProvider` | window markers of the program (`MarkerStore`) | Flat list: workspace windows and active intents of every project, in one order set by dragging; each row in the colour of its window |
| `duet.bin` (Корзина) | `BinProvider` | ticket folders of the shown project + markers | Tickets from `work/` and `backlog/` by container; a ticket with an open window is in the colour of that window. Home: the owner in a ticket window, the tickets workspace of the first folder in any other ([Bin](#bin-the-board-of-tickets)) |
| `duet.work` (Рабочая папка) | `work/WorkView` | the folder of one ticket on disk, its order file, the two view files | The files and folders of the shown ticket, without a row for the ticket itself |
| `duet.contexts` (Все проекты) | `WorkspaceTreeProvider` | `apiClient.workspaces()` (`WorkspaceEntity[]`) | Full forest of root projects and descendants. A project is highlighted when its folder is the first folder of the window; a first folder that is not a registered project folder highlights nothing, not even the root it lies under |
| `duet.context` (ПРОЕКТ) | `WorkspacePanelProvider` | the same `WorkspaceEntity[]` | Root workspace → the workspace of the window → workspaces directly under it. First folder not a workspace → single info node |

Per-view rendering rules (icons, decorations, accordion behavior) live in [UI.md](UI.md).

### Commands

#### `duet.openFolder` — open a workspace

Both project open buttons first call `TicketReader.findRoutine(path, PROJECT_CURATION)`: an immediate `work/` or `backlog/` ticket of the project's own shelves with `ticket-type: routine`, `routine-type: project-curation` and its **own** `additional-projects` empty or absent. The search never goes through `inherit`: the button of DuetDev (`ticket-code: inherit`) would otherwise open the curation of its tickets project DuetLab (`DUEA01`) instead of the desk's window. The Curator of a desk lies on the same shelves and names the desk in `additional-projects`: the business's button passes over it, and with no other Curator opens the project window. The list is read from the ticket itself, never inherited through `parent`. Of several own routines `pickRoutine` takes the first by number in `work/`, else the first by number in `backlog/`. A damaged `additional-projects` in a routine of the class is an error naming its `INDEX.md`: whose routine it is, is unknown. `pickRoutine` is pure; strict search shares the bin's header cache but rejects unreadable shelves, unreadable INDEX or an unclosed header; a missing shelf or missing INDEX is absence. It never falls back to a project on failure. `isRoutineAt` checks the same criterion, `additional-projects` included, again on the resolved folder: before the ticket is moved or its open window focused, and after repository preparation, before the window file is written. A Curator that has gained an additional project in between is refused.

A found Curator goes through `vscode/commands/openTicket.ts:TicketOpener`, the same service used by bin rows and new tickets, with an explicit owner and current/new-window mode; its window is built by the rule of a ticket window. Existing-window focus, backlog → work, workspace and colour rules are unchanged. Repository preparation lives in `workspaceRepos.ts`, shared without circular command imports. With no Curator, the following workspace-window path applies:

| Step | Action |
|------|--------|
| 1 | Clone every `git_repos` alias that is missing into `paths.reposPath/<alias>.git` (nothing to do for a workspace without repos) |
| 2 | Write `DuetData/workspaces/<project>.code-workspace` (`core/workspace.ts:workspaceWindowFolders`): the workspace W, then its tickets workspace when that is not W (when W is a desk, `ticket-code: inherit`), then one folder per alias, then, for a meta workspace, its additional folders; a folder already placed is not repeated. Plus the `settings` block with the window colour. |
| 3 | Open the file |

The window of DuetDev (`ticket-code: inherit`) is thus «DuetDev, DuetLab, the repos of DuetDev», built from what is declared, so opening it again by button never loses its tickets workspace.

Until 0.0.48 a workspace without `git_repos` was opened as a plain folder and only one with repos got a file. That was a defect, not a design: a window opened as a folder has no file of Duet's, so it could not carry a colour, and the same workspace behaved differently only because of whether it declared repos. The one case left where the folder is opened directly is a workspace whose name cannot be a file name (`isSafeRepoName`).

For any workspace whose manifest declares `reference_repos`, missing clones are fetched into `paths.reposPath/<name>.git` before the folder/workspace is opened. Clone failure or user cancel aborts the open — an unreachable repo must be removed from the manifest before the workspace can be opened. Alias names are validated against path traversal (`isSafeRepoName`).

**Git clone UX:**
- `withProgress` notification (cancellable).
- Output to "Duet Git" channel.
- `git clone --progress -- <url> <target>` — the `--` separator disarms URLs that begin with `-`. Built by `buildGitCloneArgs`.
- Finalize pattern: single `resolved` flag prevents duplicate logs on cancel/error/close race.

Implementation: `vscode/commands/openFolder.ts`, `core/workspace.ts`.

#### Intent commands

All hidden from the Command Palette (`commandPalette: when: false`): they act on a row or belong to a view's title.

| Command | Where | Action |
|---------|-------|--------|
| `duet.intents.refresh` | «Активная Работа» title | Re-read the window markers |
| `duet.intents.switch` | click on an «Активная Работа» row — and nowhere else | Bring the window of the row forward (see [Switching](#switching-to-a-window)). The bin never switches: it is for managing the backlog and the order |
| `duet.intents.switchByNumber` | Cmd+1 … Cmd+9 (macOS), `when: duet.hasPointer`; hidden from the Command Palette | The same switch for the row that shows this number in «Активная Работа» now (`intents/active.ts:rowByNumber`); the digit comes as the `args` of the keybinding. An extension's keybinding outranks the editor's own for the same keys, so these replace «focus editor group N»; the user's own keybindings still outrank them |
| `duet.intents.newTicket` | «Активная Работа» title, `when: duet.ready` | Ask for a name, create the next ticket in the home workspace of the bin in `work/` and open its window (see [New ticket](#new-ticket)) |
| `duet.bin.refresh` | Корзина title | Restore Корзина to the window’s home workspace and Work to its window binding, then re-read |
| `duet.bin.openHere`, `duet.bin.openNew` | inline on a bin ticket without an open window | Open the intent in the current / a new window — the same two buttons, icons and window behaviour as `duet.openInCurrentWindow` / `duet.openInNewWindow` for a workspace |
| `duet.bin.toBacklog` | inline on a bin ticket from `work/` without an open window | Move the ticket folder to `backlog/` |
| `duet.titlebar.enable` / `.disable` / `.finishOn` / `.finishOff` | «Активная Работа» title, the third button, `when: duet.hasPointer && duet.titlebar.supported` and one value of `duet.titlebar.state` each | Put the title bar patch on, take it off, or finish an operation that was cut short (see [Title Bar tabs](#title-bar-tabs-due070)) |

`duet.titlebar.*` are registered at activation once the pointer is read, whatever the backend; `duet.intents.*` are registered as soon as the pointer is read; `duet.bin.*` after Backend has answered, with the rest of the backend-dependent commands — and `duet.intents.newTicket` with them: its button is in the «Активная Работа» title, but the workspace it needs comes from Backend, so the button is hidden until `duet.ready`. Bin commands run one at a time, and a command of a row first finds its ticket on disk by number (`intents/tickets.ts:resolveTicketNow`): a row is what the board read last, and no action runs on a stale path. Implementation: `vscode/commands/intents.ts`. Commands capture the row's workspace before entering the queue; a started operation never writes into a different preview. Drops carry provider identity and board generation, and recheck the generation after asynchronous reads. Order calculation retains the original tree and order across any later preview change.

#### Work view commands

All `duet.work.*`, all hidden from the Command Palette. Registered with the view, as soon as the pointer is read (`vscode/work/registerWorkView.ts`).

| Commands | Where | Action |
|----------|-------|--------|
| `showHidden` / `hideHidden`, `refresh`, `smartCollapse` / `smartExpand` / `smartExpandBlocked` | the title: three buttons, the «…» is added by the platform | The eye; back to the ticket of the window, read anew; collapse all while a folder is seen expanded, else expand to the chosen depth. A button changes its look by a pair of commands with opposite `when`; `smartExpandBlocked` does nothing and only carries the reason in its title |
| `newFileInRoot`, `newFolderInRoot`, `resetRootOrder`, `collapseAll`, `expandAll`, `expandLevel1`, `expandLevel2`, `collapseLevel` | under «…» | Acts on the whole tree. The root has no row and the tree gives no menu on empty space, so the root's create and reset are here |
| `depth1` / `depth2` / `depthAll`, `oneFolder.enable` / `.disable`, `level1` … `level3`, `follow.enable` / `.disable`, each value with an `.on` twin | under «…», two of them in submenus | Settings. A menu item of an extension cannot carry a check mark, so a value is a pair of commands with the mark in the title — `○`/`●`, `☐`/`☑`; the twin that shows the chosen value does nothing |
| `newFile`, `newFolder`, `openWith`, `revealMac` / `revealWin` / `revealLinux`, `selectForCompare`, `compareWithSelected`, `compareSelected`, `copyPath`, `copyAtPath`, `rename`, `duplicate`, `delete`, `pin`, `unpin`, `resetOrder` | context menu of a row | See [UI.md → Рабочая папка](UI.md). `newFileClosed`, `newFolderClosed`, `compareWithSelectedSelf` are greyed twins whose title tells why the item cannot be used |
| `rename` (Enter, F2), `delete` (Delete; Cmd+Backspace on macOS), `copyAtPath` (Cmd+Shift+C / Alt+Shift+C) | keys, while the focus is in the tree of the view | The keybinding passes the focused row through its `args` — `{ "$treeViewId": "duet.work", "$focusedTreeItem": true }`, which the extension host replaces with the row; a key otherwise gets no argument, and the selection is not where the focus is after the arrows. These commands carry no `enablement`: it would join the keybinding's `when`, and a disabled command would hand Enter back to the stock «open» |
| `duet.bin.select`, `duet.bin.copyAtPath` | the command of a ticket row of Корзина and the keys that move its focus; its context menu | Show the ticket in the work view; copy its `@`-reference. Registered with the bin; without the work view `duet.bin.select` only selects |

What is available is told to the menus by context keys `duet.work.*`, all computed by one function, `folderView/availability.ts:availability`: `ready`, `busy`, `hasViewState`, `hasFolders`, `hasExpanded`, `anyExpanded`, `showHidden`, `followEditor`, `depth`, `oneFolder`, `oneFolderLevel`, `block1` / `block2` / `blockAll` / `blockDepth` (a mass expansion to that depth would reach the level the rule acts from), `rootManual`, `orderLocked`. Every `when` is written so that a key not yet set gives the default.

#### `duet.copyAtPath` — copy `@`-reference

User-facing command in the Explorer right-click menu (group `6_copypath`). Copies the resource as an alpha path in the first form that applies: inside a ticket folder — the short ticket form `` `@<ticket>/<relative-to-ticket>` ``; inside a workspace — `` `@<workspace name>/<relative>` `` through the nearest project folder (a `context.json` beside an `INDEX.md` with `name`); otherwise (repos under DuetData) — `` `@<rootFolder>/<relative>` ``.

Examples: `packages/host/spec/COMPONENT.md` inside the `Duet.git` workspace folder copies as `` `@Duet.git/packages/host/spec/COMPONENT.md` ``; `DuetLab/work/DUE009_AlphaPaths/Решения.md` copies as `` `@DUE009/Решения.md` ``; `!СЕМЬЯ/ЗОЖ/план.md` copies as `` `@СЕМЬЯ/ЗОЖ/план.md` ``.

**Why it exists:**
1. **Multi-root disambiguation.** Native VS Code Copy Relative Path strips the workspace root, so `packages/host` could come from any open folder. Including the root folder name removes that ambiguity.
2. **Matches Duet's `@`-style.** Throughout Duet, paths relative to a project folder are written with a leading `@` and the workspace name as the first segment. Reusing this syntax keeps a single visual convention across hand-written notes, AI prompts, and Explorer-copied references.

**Decisions:**

| Decision | Rationale |
|----------|-----------|
| Workspace head = `name` from the frontmatter of the `INDEX.md` of the nearest project folder — one with a `context.json` (walking up from the resource itself) | Alpha paths use the workspace name as Duet registers it, not the folder name (DUE009, decision В3): the folder `!СЕМЬЯ` is the workspace `СЕМЬЯ`, and `@!СЕМЬЯ/…` would not resolve. The nearest workspace wins, so a file of `Duet` inside `DuetLab` copies as `@Duet/…`. Read straight from disk, no Backend call; a workspace without a non-empty `name` is skipped, and a `name` left in `context.json` is not read |
| Fallback head = `path.basename(workspaceFolder.uri.fsPath)` | For resources outside any workspace — repos under `DuetData/repos` (`@Duet.git/…`), whose dir name is their alpha-path head. Falls back to `folder.name` for filesystem roots where basename is empty |
| Inside a ticket → `` `@DUE009/<rest>` `` | The short form stays valid when the ticket moves between `work/`, `backlog/` and `archive/`; the long `@DuetLab/work/DUE009_…/` breaks. The ticket is the outermost folder matching `^[A-Z]{3}(\d{3}\|[A-Z]\d{2})(_\|$)` below a `work`/`backlog`/`archive` folder, at most three grouping folders deep (e.g. `archive/2026/09/`), the same grammar and depth Backend's `resolve_paths` resolves. Pure path logic, no Backend call; whether the project has declared its `ticket-code` yet is `resolve_paths`' concern (it tells the agent which line to add) |
| Forward slashes always | The `@`-reference is platform-agnostic; `formatAtReference` normalizes `\` → `/` |
| Empty relative → `` `@<root>` `` | When the resource IS the workspace root, trailing `/` dropped |
| No success notification | Native Copy Path is silent; multi-select would otherwise spam toasts |
| Multi-select: newline-joined | Matches native Copy Relative Path. VS Code Explorer passes `(resource, resources)` |
| Resources outside workspace: skip with warning | Single aggregated warning (`+N more`). Clipboard receives the resolvable subset; if nothing resolves, clipboard untouched |
| Hidden from Command Palette | Command needs a resource argument — no useful effect from palette (`commandPalette: when: false`) |
| `when: workspaceFolderCount > 0` | Hides menu in single-file windows |
| Keybinding `Cmd+Shift+C` (mac) / `Alt+Shift+C` (win/linux) | Active in either Explorer tree or editor. Resolves target via `activeTextEditor`. Folders out of reach for keybinding — use right-click menu |
| Registered before pointer guard | Works even when Duet Host is not configured |

**Known limitation:** for resources outside any project (the basename fallback), two project folders with the same basename give the same `@<name>/...`. No detection — user expected to keep root basenames unique.

Pure logic: `core/pathUtils.ts:formatTicketReference(absolutePath)` (ticket form or `null`), then `formatWorkspaceReference(absolutePath, readText)` (workspace form or `null`; file reading injected), then `formatAtReference(rootName, relativePath)`. Shell: `vscode/commands/copyAtPath.ts`.

### Workspace Files

Two rules build every window (DUE063). The first folder is always the workspace whose prompt, skills and working directory a session gets.

- **The window of a workspace W:** W, then its tickets workspace when that is not W (W is a desk), then the repos of W, then the other roots and DuetData when W is a meta workspace (`core/workspace.ts:workspaceWindowFolders`).
- **The window of a ticket T:** the owner first, the ticket folder second, then its additional workspaces in order, the repos of the window (`core/workspaces.ts:ticketRepos`) with the worktrees of T's branch among them, the additional folders of a meta owner (`core/intents/workspaceFile.ts:ticketWindowFolders`). Examples: a ticket of DuetLab without additional workspaces — «DuetLab, T, repos of DuetLab»; a `DUE` ticket with `@DuetDev` — «DuetLab, T, DuetDev, repos of DuetDev».

In both, a folder that is already in the list is not repeated (`uniqueFolders`, by normalized absolute path; the relative repo paths are never compared).

Generated artifacts:

| Workspace | Location | When Generated | Folders |
|-----------|----------|----------------|---------|
| `{Workspace}.code-workspace` | `DuetData/workspaces/` | On open of any project | The window of a project, above: absolute Drive paths, repos relative (`../repos/<alias>.git`, declared order). Assembly is hardcoded **workspace-first**. **Meta workspace** (`meta: true`): after its own folder and repos come the folders of all the other roots, in tree order, then `DuetData` as a named folder (`core/workspace.ts:metaExtraFolders`, absolute paths). The condition is the flag, not a name. The roots and the registry are taken from the loaded tree, so opening needs no backend call |
| `{Ticket folder}.code-workspace` | `DuetData/workspaces/{Owner}/` | On open of an intent by button | The window of a ticket, above: Drive folders absolute, repos relative (`../../repos/<alias>.git`). The file lies under the **owner** whatever project the window is built around, so a change of `additional-projects` keeps its path, its colour and its tabs. Carries a `settings` block. A separate builder — `core/intents/workspaceFile.ts`; see [Intent workspace file](#intent-workspace-file). |

```json
{
  "folders": [
    { "path": "/absolute/path/to/Drive/DuetLab/DuetDev" },
    { "path": "/absolute/path/to/Drive/DuetLab" },
    { "path": "../repos/Duet.git" },
    { "path": "../repos/duet-work.git" }
  ]
}
```

| Aspect | Value |
|--------|-------|
| Workspace window file | `DuetData/workspaces/{Workspace}.code-workspace` |
| Repo paths | Relative from `workspaces/` (one per `git_repos` alias) |
| Drive paths | Absolute (not portable) |
| Workspace-window builder | `core/workspace.ts:WorkspaceManager.writeWorkspaceFile(name, spec, settings)` over `workspaceWindowFolders(spec)` |

Folder order is hardcoded **project-first**: the project folder is always emitted first. The first folder in a VS Code multi-root workspace is the default cwd for terminals and agents and the anchor for file pickers — keeping the workspace first makes it the terminal default and the folder whose instructions a session gets. Single entry point — no separate single-repo variant and no folder-only variant. A workspace without `git_repos` and without a parent of tickets produces a 1-folder file.

**Alias safety:** aliases originate from user-authored manifest JSON. Before opening a workspace with `git_repos`, `openFolder.ts:findUnsafeAliases` checks every alias in both `git_repos` and `reference_repos`; if any name fails `isSafeRepoName` (path separators, dots-only, control characters, leading dot), the open is **aborted** with a user-visible error — no clone, no workspace file.

## Behaviors

### Backend Health Monitoring

Host owns the full backend lifecycle (start, stop, health). Extension is a pure consumer:

| Step | What |
|------|------|
| 1. Read pointer | `readPointer()` → `duetDataPath`, set `duet.hasPointer` |
| 2. Read port | `readPort()` → port (default 19680), create `DuetApiClient` |
| 3. Set initializing | `duet.initializing=true`, `duet.ready=false` → spinner |
| 4. Load workspaces | `apiClient.workspaces()` |
| 5. Register providers | Create and register all tree providers |
| 6. Set ready | `duet.ready=true`, `duet.initializing=false` → main views appear |

**On failure** (no pointer, no port, backend offline):
- `duet.ready=false` → status view shows "Установите и запустите Duet Host".
- User clicks "Перезагрузить окно" → `workbench.action.reloadWindow`.

The intents runtime starts before this sequence, right after the pointer is read: the window's marker, then the «Активная Работа» view. It needs only `duetDataPath`, so with Backend offline the side bar shows «Активная Работа» above the status view. The Корзина view and its commands are registered in step 5.

**Contracts:**
- No spawn, no venv, no install — all managed by Host.
- Single check on activation (no polling, no retry command).
- `duet.ready=true` set AFTER providers registered (prevents "no data provider" flash).
- Backend-independent command `openDataFolder` works regardless of backend state.

### Deploy Instructions Trigger

Extension asks Backend to deploy the instructions of the window's project — its first folder — into its Drive folder via `apiClient.deployInstructions(workspacePath)`: `GeneralPurpose` over the client's own instructions, in every project folder, and the declared `skills` and `mcp_servers`. The request names no agent: an agent of Duet is chosen in BB. Only the first folder is deployed, never every project at a scan. The call is **debounced** (500ms) and **fire-and-forget** — the response's `warnings` and `errors` (the symlinks the deploy refused to follow) and a failed call are logged to the "Duet Backend" output channel, never surfaced as blocking UI. Backend is idempotent and runs deploys one at a time.

Fires on:
- **Activation** — after the workspaces load, with the current project folder paths.
- **`onDidChangeWorkspaceFolders`** — with the new folder paths.
- **`duet.refresh`** — after the rescan.

The Duet Backend output channel includes compatibility notes and the server diagnostic for failed agent builds (422) and installations (500). A build error leaves the installed set alone; an install error can leave a partial update.

Implementation: `vscode/extension.ts` (`triggerDeployInstructions`).

### Intents

An intent — the Extension's code name for a ticket whose workspace window it tracks, not Duet's Intent (`Intent.md`) — is a ticket of a project: a folder right inside `work/` or `backlog/` whose name fits the ticket-number rule. It is active while a window of this program is open on it; close the window and the intent is paused. Tickets carry no field for that. Pure logic: `core/intents/`; wiring: `vscode/intents/`, `vscode/providers/IntentsProvider.ts`, `vscode/providers/BinProvider.ts`, `vscode/commands/intents.ts`. What the user sees: [UI.md](UI.md).

#### Window markers

An intent window is a window opened by a workspace file Duet built for a ticket — `DuetData/workspaces/<owner>/<ticket folder>.code-workspace` (`intents/window.ts:intentWindowOf`). The ticket is known by its number; where its folder lies now is a field of the marker, not part of the definition.

A workspace window writes a marker too, so «Активная Работа» lists it. It is recognised in two ways: by a workspace file lying right in `DuetData/workspaces/` (`intents/window.ts:workspaceWindowOf`) — how a project is opened by button — or, in a window without a workspace file, by a `context.json` with `version` and an `INDEX.md` with `name` in its first folder — a project folder opened directly: by Duet before 0.0.48, or by hand. Such a window is listed and can be switched to, but has no colour until the project is opened by button. The key of a workspace among the markers is `@<name>` (`workspaceKey`); a ticket number never starts with `@`. A workspace opened both ways shares one key and one row.

**Identity of a window** (`intents/window.ts:windowIdentityOf`, held as `IntentsRuntime.own`): what the window is opened on is decided by the workspace file it was opened by, and only by it — once, at the start of the window. A file in `DuetData/workspaces/<owner>/<ticket folder>.code-workspace` makes the window of that ticket: its number comes from the file name. A file right in `DuetData/workspaces/` makes the window of a project. The drive is not read for it, and it is never computed again.

| Field | Meaning |
|-------|---------|
| `workspacePath` | the first folder: the workspace whose prompt and skills a session gets, and the chat's cwd |
| `ownerPath` | in a ticket window, the project that owns the ticket: the folder above the shelf — `work/`, `backlog/`, or `archive/` with its grouping — of the ticket folder the file lists — the folder whose name carries the ticket's number, the number of the file's name; `core/workspaces.ts:ownerOfTicketPath`, paths only, so a listed path the ticket has since left still names the owner. No registry is asked. A window whose folders were broken by hand, so that the file lists no ticket folder, has none — and gets no help. In a workspace window, the first folder |
| `nameFromFile` | the name the path of the workspace file spells — the owner for a ticket window — used until the manifest is read |

The marker, its label and emoji, «Рабочая папка», the chat's ticket check, the watch over branches and the second-folder follow find the ticket through `ownerPath` and the number — never through the window's folders. 

| Rule | Why |
|------|-----|
| File per process: `DuetData/intents/<program>/windows/<key>-<pid>.json`, `<key>` = ticket number or `@<project>`, `<pid>` = extension host of the window | One ticket may be open twice (a window from «Recent», a conflict copy); with a file per ticket the first window to close would erase the other's marker |
| `<program>` = `vscode.env.uriScheme` (`vscode`, `vscodium`, `cursor`, …); a window reads and writes only the folder of its own program | Each program has its own windows, colours and order. Between programs the rule is «whoever acts is right»: no window checks another program before acting |
| Written first in `activate`, before anything waits on Backend; removed in `deactivate` with a synchronous unlink | A window started while Backend is down must not look closed, or its workspace file would be rebuilt under it. The extension host is shut down right after `deactivate`, an async unlink may not finish |
| Content: `subject` (`intent` or `workspace`), the key (field `ticket`), ticket folder name, the name, folder and emoji of the workspace — the owner of the ticket in an intent window, the window's own workspace otherwise — the ticket's emoji (`ticketIcon`: its own `icon`, else the nearest one up its `parent` chain — `tickets.ts:TicketReader.inheritedIcon`), what opening again brings the window forward (workspace file, or the folder of a project opened as a folder), where the ticket lies (`work`/`backlog`/`archive`/`missing`), colour in force, pid, time of the write | Everything the «Активная Работа» view shows — icon, name, colour — comes from markers alone, so it needs no Backend. The file is the marker as it is (`markers.ts:serializeMarker`, `parseMarker`); markers of builds before DUE063 are not read as workspace windows, and windows are reopened after the upgrade |
| Dead marker: its process is gone, or it was written before the last system boot. Any reader removes it | A crashed window cannot clean up; after a reboot a pid may belong to another process |
| On window focus, on a change of `workbench.colorCustomizations` and on a file event of the shelves of the owner the window checks its marker and writes it again when it is gone or no longer true | Restores a marker removed from outside; keeps the colour honest; a ticket moved to the backlog or the archive shows its new place in every window without waiting for its own window to be focused |
| Reservation `<key>-<pid>.reserve.json`, written by the window where «open» was clicked (an intent in Корзина, a workspace in «Все проекты»), with the chosen colour; counts for 30 s or until the real marker of the ticket appears; its pid is not checked | Between the click and the start of the new window the intent would look closed and its colour free. «Open in the current window» ends the process that wrote it |
| One watcher on `intents/<program>/` with `**/*.json`; the folder is created before the watcher; every event leads to one re-read of the whole folder, debounced 100 ms | Markers lie in the `windows/` subfolder, which a plain `*.json` does not see. The same watcher carries `active.json`, so an order changed in one window changes in the others at once. `active.json` is written by a drag and by a re-read that finds a window the order does not hold: its key is put at the end (`intents/active.ts:listNewRows`); every window does the same and comes to the same list |
| A row stays 1.5 s after its marker is gone (`intents/active.ts:applyLinger`) | A window reload removes the marker and writes a new one; without the delay the row would blink |

(The word «pointer» is taken by `~/.org.ve68.duet`; this thing is a *window marker*.)

#### Switching to a window

The API has no call that brings another window forward. Switching is opening the intent's workspace file again with `vscode.openFolder` — the call a workspace is opened with: the program brings forward the window that already has the file. Checked on VS Code 1.140: no second window opens with either value of `forceNewWindow`. The command passes `forceNewWindow: true`, so that if no window has the file after all, a new one opens instead of the current window being replaced.

A tab of the title bar is another view of the same rows: a click on a tab runs the same `duet.intents.switch` with the row of its key, so «only «Активная Работа» switches windows» covers the tabs too.

#### Intent workspace file

`DuetData/workspaces/<owner>/<ticket folder>.code-workspace`. The path does not change when the ticket moves between `work/`, `backlog/` and the archive, nor when its `additional-projects` changes, so the window, its colour and its tabs survive every move; nothing is left in the ticket or on Drive. Renaming the ticket folder gives a new file (and loses the remembered colours) — not handled.

| Rule | Why |
|------|-----|
| Duet owns the whole file: rebuilt on every open of the intent by button, and after the rebuild it holds nothing but what Duet writes now. Only the remembered colours survive | One canon for all intents; a hand edit is not a setting |
| Never written while a window has it open: a ticket with a live marker is switched to, not rebuilt | Rewriting the settings of a living window would recolour it under the user |
| Deterministic text, written only when the bytes differ, through a temporary file and a rename | No needless write; DuetData is a local disk |
| Folders: the window of a ticket ([Workspace Files](#workspace-files)): the owner, the ticket folder, its additional projects, then the repos as `../../repos/<alias>.git`; Drive folders by absolute paths of this machine. The repos are cloned first, exactly as for a project (`workspaceRepos.ts:prepareWorkspaceRepos`). A change of `additional-projects` does not rebuild a window that is open: the button only brings it forward; the new folders come when the window is closed and opened again | The first folder gives a session the prompt and the skills of the owner, which also holds the rules and the neighbouring tickets; the second tells the window and the agent what is being worked on; the additional projects hold the context the work needs besides |
| A ticket with a branch also gets its worktrees, in addition to the main clones and never instead of them: the worktree of a repo right after its main clone, the worktree of a repo the window doesn't have otherwise (one another desk of the owner declares) after the last repo and before the additional folders of a meta owner; the additional workspaces stand before all repos and worktrees. Each has a `name`, `<alias> (<branch>)`, and an absolute path (`worktrees.ts:repoFolders`). See [Worktrees of a ticket window](#worktrees-of-a-ticket-window) | The person sees the ticket's branch in the explorer and in the git panel of the window they work in; the main clones keep the window right even without the worktrees |
| File absent → first open. File present but unreadable → opened as it is, with one line of notice | A rebuild would roll the intent's main colour again |
| Read as JSON with comments (`core/jsonc.ts`) | That is the dialect of `.code-workspace` |
| `duet.intent.canon` — version of what Duet writes (now `7`: since `2` the colour block also sets the selection of lists, since `3` the backdrop of highlighted text, since `4` the tab label carries the intent's emoji, not always the project's, since `5` the file may carry worktrees with a `name`, since `6` the ticket folder is second, since `7` the owner is first and the additional workspaces follow the ticket folder). A file with a newer version is opened as it is; a file of an older one is rebuilt at the next open by button | Several programs carry their own installed Duet; two versions must not rewrite the file after each other |
| `duet.intent.colors` — the colours the intent remembers, main first. Absent key and a palette colour in the file → that colour is the main one | Files of older builds keep their colour |
| Both keys are declared in `contributes.configuration` | Otherwise VS Code marks them as unknown settings |

`settings` of the file, for ticket `DUE017_IntentSwitcher` of a workspace with icon 🚀:

```json
"settings": {
  "workbench.editor.customLabels.patterns": { "**/DUE017_IntentSwitcher/Notepad.md": "🧰 Intent Switcher" },
  "symbols.files.associations": { "Notepad.md": "sanity", "INDEX.md": "text", "AGENDA.md": "notebook" },
  "workbench.editor.pinnedTabsOnSeparateRow": true,
  "workbench.editor.showTabIndex": true,
  "workbench.colorCustomizations": {
    "titleBar.activeBackground": "#1f6f43", "titleBar.activeForeground": "#ffffff",
    "statusBar.background": "#1f6f43", "statusBar.foreground": "#ffffff",
    "titleBar.inactiveBackground": "#1f6f43", "titleBar.inactiveForeground": "#ffffff",
    "list.activeSelectionBackground": "#1f6f43", "list.activeSelectionForeground": "#ffffff",
    "list.focusOutline": "#1f6f43",
    "list.filterMatchBackground": "#1f6f4333"
  },
  "duet.intent.colors": ["#1f6f43"],
  "duet.intent.canon": 7
}
```

#### The ticket folder and the worktrees of a ticket window

The second folder of a ticket window is the ticket's own, and it follows the ticket. This changes the folder, never the identity of the window. When the ticket moves between the shelves of its owner — `work/`, `backlog/`, the archive with its grouping folders — the old path points at nothing; so every check of the window (below) first finds where the ticket lies now, by the owner and the number (`work/shown.ts:locateTicket` and `chooseOwnPlace`: the folder named as the window knows it, or the only one), and replaces the second folder when it is a folder of this ticket and lies elsewhere (`worktrees.ts:reconcileFolders`, `isTicketFolderOf`). This needs no branch — most tickets have none — and works when the old path is already gone, for a window VS Code restored after the move: the number comes from the window's file and the owner from the ticket folder the file lists. A ticket that is gone, found twice, or whose folders did not answer leaves the second folder alone; a second folder that is not this ticket's is never replaced; the first folder is never touched. After a replacement the marker is checked again (`IntentsRuntime.followTicket`), so «Активная Работа» shows the new place in every window.

A ticket gets a branch only when the person asks; the server then makes a worktree of each repo the ticket touches, `DuetData/repos/<alias>.wt-<number>`, and records the branch in the fields `git-branch-name` and `git-branch-repos` of its `INDEX.md` (`packages/backend/spec/COMPONENT.md`, "Ticket branches"). The window is the person's workplace, so it shows them; an agent doesn't need the window, because it gets the paths from the ticket tools and `orientation`.

| Rule | Why |
|------|-----|
| Whether a ticket has worktrees, the extension learns from `git-branch-name`, read with the rest of the head of `INDEX.md` (`TicketReader.ticketBranch`). Without the field the server isn't asked and the window is built as before | Most tickets have no branch; their windows cost nothing more |
| The paths come from the server: the `worktrees` of the ticket's record in `POST /tickets/tickets` (`ServerTicketService.worktrees`). Only worktrees whose folders exist go into the window; a missing one is named in one line | The rule of worktree paths lives in the server in one place, as the rule of ticket names does |
| When the server doesn't answer or `INDEX.md` can't be read, the window opens with the main clones only, and one line says the worktrees weren't added and why | The window without its worktrees is incomplete, not wrong: the main clones are always there, and refusing to open would only take the workplace away |
| An open ticket window checks its folders on every event about its own ticket folder or its `INDEX.md` (the ticket number from the path), by watchers on the shelves of the owner — `{work,backlog,archive}/**/<number>*`, so the archive with its grouping folders too (`vscode/intents/worktreeSync.ts`) — and once at every start (`core/intents/worktreeSync.ts:WorktreeSync`). The branch is read from the ticket folder where it lies now | The server writes `INDEX.md` after it creates a worktree and after it removes one, so the event comes when the folder is already there or already gone. There is no channel from the server to the extension, and none is needed |
| The check adds the worktrees the server names and that exist, at the places of the composition rule, and removes a worktree folder of its own ticket (`repos/<alias>.wt-<number>`) only when that folder is gone; an existing folder is never removed. When the server doesn't answer, it only removes the gone ones and says that the worktrees will be updated on the next change of the ticket or when the window is reopened (`worktrees.ts:reconcileFolders`). When `INDEX.md` can't be read, the branch is unknown, not absent: nothing is added, gone folders still leave, and the window says why | Closing or shelving a ticket removes its worktrees; the window follows |
| The new list is built from the window's current list, so folders the person added by hand stay. It is built from the folders as they are right before the edit, after the server and the disk were asked, and a list that changes during the disk checks is read again: the person may change the folders while the check waits. The first folder, the workspace, is never touched. One `updateWorkspaceFolders` call — the second folder and the worktrees together — replaces only the slice between the common start and the common end of the two lists (`worktrees.ts:folderEdit`), and the next check waits for `onDidChangeWorkspaceFolders` | The VS Code documentation: changing the first folder restarts the window's extensions, and no new call may come before the change is reported |
| The start check runs after the activation's first request to the server (`apiClient.workspaces()`): with the server's answer when it succeeded, by the "server didn't answer" rule when it failed. That outcome binds the start check only; every later check asks the server afresh. Events that come earlier only mark that a check is due. All checks go through one `coalesce`: an event during a check leads to one more pass | A worktree made between the building of the file and the start of watching, and a window VS Code restored from an old file, are covered without an event; a window that starts before the server doesn't ask it blindly |
| A ticket without the field and without worktree folders of its own in the window doesn't ask the server, at start or on events; it only follows with its second folder | Windows of tickets without branches do nothing more |
| A window whose file is opened as it is (unreadable, or written by a newer Duet) never checks its folders | Its folders don't belong to this extension |
| `TicketOpener.open` still never writes the file of an open window. The check changes the folders through VS Code, which writes only the `folders` key of the file (`setFolders`, VS Code 1.146.0); colours and canon stay. The next open by button rebuilds the file with the same composition | The rule "Duet doesn't write into the file of an open window" holds: nobody rebuilds it from outside |
| `add_worktree` while a desk ticket window is open — «DuetDev, ticket, DuetLab» — adds the worktrees to that window: the owner and the number find the ticket, the worktrees go after their main clones among the repos of DuetDev. The window of the workspace DuetDev gets no worktrees: they belong to the ticket | The branch is the ticket's, whatever window it is worked in |
| Calls of `move_ticket` from the bin are unchanged. The bin moves tickets only between `work` and `backlog` and doesn't shelve a ticket with an open window; the server's refusal of a ticket whose branch isn't ready comes back as «Не удалось перенести …» with its reason | Closing a ticket is the agent's act, through the server's readiness check |

VS Code's own worktree detection in the git panel (`git.detectWorktrees`) is off by default in VS Code 1.146 and in the user settings of VS Code, Cursor and VSCodium, so a worktree that is a folder of the window is shown once. Duet doesn't change the setting: client settings aren't Duet's.

The colour block (`workspaceFile.ts:windowColorBlock`) is everything in the window that carries its colour. A workspace file cannot aim at one view, so each colour acts in every list of the window — which is the point: the window is painted, and everything in it is in its colour.

| What | Colour | Shade |
|------|--------|-------|
| Title bar, status bar | background | the window colour itself — the dark version, under white text |
| Selection of lists: the saturated fill of the selected row while its list has the focus; the outline of the focused row | background, outline | the dark version, white text. The pale selection of a list without focus stays the theme's |
| Backdrop of highlighted text in lists: the name in this window's own row of «Активная Работа» and in the row of its ticket in Корзина; a match found by typing in any tree | background | the light version — the window colour at one fifth strength (`colors.ts:backdropColor`). Its outline is left to the theme |

The light version is the colour with transparency, not a fixed light colour: over a light side bar it gives a light tint, over a dark one a dark tint, and over the selection in the same colour it vanishes, so the text on it is readable in every case. The shades are held by tests (`intentWorkspaceFile.test.ts`, «readability of the window colours»): contrast of text against what lies behind it, for all eight colours on the side-bar backgrounds of the stock light and dark themes — at least 4.5 everywhere, 3.5 for the one case of this window's own row on a light theme, where the text and its backdrop are two shades of one colour. The activity bar is not coloured.

**Workspace window file.** `DuetData/workspaces/<project>.code-workspace` carries the folders of a workspace window ([Workspace Files](#workspace-files)) and a `settings` block of three keys: the colour block above, `duet.intent.colors` and `duet.intent.canon` (`workspaceFile.ts:planWorkspaceColor`). The colour is chosen on every open of the workspace by button, by the same rules as for an intent, and held by a reservation. When a window already has the file open, the file is written back with the colour block it has — folders are refreshed, a living window is never recoloured. A workspace without repos has the same file, and so the same colour rules. Without the intents runtime the file is written without a `settings` block, folders only. A program still on 0.0.44 that opens the workspace strips the block; the next open by a newer version rolls the main colour again.

**Intent name** (`intents/naming.ts`, one function for the view rows, the tab label and the notepad heading): the ticket folder name without the number; underscores become spaces, a space goes where PascalCase starts a word, by Unicode case — `IntentSwitcher` → «Intent Switcher», `UIResearch` → «UI Research», `DuetWork2` → «Duet Work2», `DuetWork_Full` → «Duet Work Full». The emoji of an intent is one wherever the intent is shown — its row in «Активная Работа» and the tab label of its notepad (`naming.ts:intentIcon`): the ticket's own `icon`; else the one of its nearest parent ticket that has one; else `icon` of the project that owns the ticket (its `INDEX.md`); none of the three — no emoji. The tab label is written into the workspace file, so it takes the emoji the ticket has when the intent is opened by button.

**Window colour** (`intents/colors.ts`), eight colours that carry white text: `#1f6f43`, `#1f4f8f`, `#6b3fa0`, `#1f7a7a`, `#5a6a1f`, `#8f4a1f`, `#8f1f3f`, `#8f1f7a`. «Taken» means held by an open window of this program (markers and reservations).

1. First open: a random colour among those not taken; remembered as the main one.
2. Later opens use the main colour.
3. Main colour taken by another window → a spare, chosen the same way and remembered; two spares at most. The main colour stays the main one.
4. All three taken → a random free colour, not remembered.
5. More windows than colours → a random one among those met least often among the open windows; not remembered.

#### Bin: the board of tickets

**The home of the bin** (`core/workspaces.ts:binHome`): in a ticket window, the tickets of its owner; in any other window, the tickets workspace of the first folder — when the first folder is the folder of a registered workspace; otherwise the bin has no home — in the window of a desk, the workspace whose tickets the desk works on. The title names it: «Корзина DuetLab». A first folder without `ticket-code` has no bin. A first folder with `inherit` and no ancestor with a code of its own is a mistake of configuration: the bin shows its message instead of rows, and the new-ticket button refuses with the same words.

`BinProvider` keeps the window's home separately from a temporary preview. Real selection in «Все проекты» and the internal `duet.contexts.select` row command use `WorkspaceViews.select`; the row command also handles a repeated click after a return. Selecting a workspace empties Work, while `duet.bin.select` accepts a current ticket row and shows its real owner's files. Separator/placeholder rows do nothing. Workspace-folder changes clear preview; a rescan preserves a still-existing preview and otherwise returns to the home.

`WorkspaceViews.home` is the single return used by both refresh buttons, without calling commands recursively: clear preview, restore Корзина's home, call `WorkView.goHome` (empty in a workspace window, own ticket in a ticket window). Work has a separate `clearForWorkspace`, never a substitute call to `goHome`. Pending startup, selection and home reads are invalidated before waiting for disk or saved expansion. Every source switch increments the board generation, so even A → B → A discards the first A's late results. Hidden preview changes read nothing. `RelativePattern` watchers follow the displayed source outside the window; the runtime's own-marker watcher stays on the owner of the window's ticket.

The tickets of the shown project, the order and the rows built from them are held by one object per window — the board, `core/intents/board.ts:TicketBoard`. Корзина shows the board and reads no disk itself; the bin commands act through it. Shared state of windows is built the same way in both views — a folder on disk, a watcher on it, one joined reading (`intents/coalesce.ts`), a word to the view — and kept in two places on purpose: what is open is a fact about a machine and a program and lies in DuetData; where tickets lie is a fact about the workspace and lies in its folder.

| Rule | Why |
|------|-----|
| The signal that the tickets changed is a file event of the project folder (`vscode/intents/boardWatch.ts`): `{work,backlog}/*`, `.vscode/duet-intents.json`, `{work,backlog}/*/INDEX.md` | A ticket is archived, created, renamed or given another `parent` by an agent or by hand, past the extension; another window or program writes the order. A reading asked for by the commands of one window would never reach the others |
| The kind of an event is not looked at, only where it happened | A file written again may come as a create or a rename (checked on Google Drive for desktop, macOS) |
| Events within 300 ms give one answer. For the shelves and the order file the answer is three `stat` calls — `work/`, `backlog/`, the order file — and a reading only when they differ from the last one; for an `INDEX.md` it is a reading | A folder's modification time changes when a ticket comes or goes, not when a file inside a ticket changes. The stamps are how a move made by this window, which the command has already read, is not read a second time when its event comes |
| While the rows are hidden an event costs nothing; showing them reads the folders | Every window that shows the workspace gets every event; only the ones that show the bin read |
| A reading is two folder listings and a `stat` per ticket; file content is read only for an `INDEX.md` that changed (`TicketReader`) | The folders are on a cloud drive |
| Listeners are told only when what was read differs from what they have | No redraw, and no blink, for an event that changed nothing shown |
| The file events are the only signal: the board is not asked to look again when the window gets the focus | Decided by Andrei, 2026-10-05: such a check would hide an event that never came. Whether events arrive for changes brought by cloud sync from another machine is not verified; the refresh button of the view is there for that case |
| An intent window checks its own marker on the same kind of events, by a watcher of its own on the shelves of the owner of its ticket (`IntentsRuntime.watchOwnTicket`, gathered over 500 ms): the manifest, two folder listings, the archive when needed and the emoji chain are read, and the marker is written only when it is no longer true | Where the ticket lies and its emoji are fields of the marker; they follow the folder, not the next focus of the window. The watcher belongs to the runtime, not to the board: the marker must be true without the backend and whatever workspace the bin shows |
| A command that changed the workspace folder has the board read at once | Its own window shows the result without waiting for the event |

The rows are redrawn through one gate: tree refreshes that come within 25 ms are sent as one, because two refreshes a few milliseconds apart make VS Code ask for the children of rows the second one has already replaced («No tree item with id …» in the extension host log). A window opening or closing only redraws the rows.

The order of the bin is `<project>/.vscode/duet-intents.json` — one flat list of ticket numbers per project, so it is the same for every program and machine. The order inside any group is the relative order of its numbers in the list; a list per parent would break when a ticket changes its parent. The containers — processes and programs — take their order among themselves from the same list. Written only by dragging: the first drag in a group lists all its visible rows as shown (`intents/order.ts:mergeOrderBlock`); opening and closing a window never write it. Read together with the folders; only this exact file name is read, so conflict copies are harmless; an unreadable file leaves the last order read well, and that order is then not written back — a drag is refused in one line before anything is moved, or an older order would replace the newer one in the file. Numbers found in the archive are dropped from the list on write. The file lies on Drive: written in place by a single write.

#### New ticket

`duet.intents.newTicket` (`vscode/commands/intents.ts:BinActions.create`). The ticket is made by the Backend, not by the extension: `core/intents/ticketService.ts` calls `POST /tickets/new_ticket`, the same code the agents' `new_ticket` tool runs, so the number, the folder name and the frontmatter are decided in one place (rules: [backend COMPONENT.md → Ticket tools](../../backend/spec/COMPONENT.md#ticket-tools)). The extension asks the name, shows the result and opens the window. The ticket is made in the home of the bin — the tickets project of the first folder, the owner in a ticket window; a window without one refuses in one line, and a first folder with `inherit` and no ancestor with a code says so. The request names the window's project — the first folder's, `windowWorkspace` — and nothing else: the server's `new_ticket(project=…)` makes the ticket in its tickets project under that project's code and, for an ordinary desk, writes `additional-projects: ["@DuetDev"]`, so the desk joins the window of the ticket. The home of the bin comes from the registry the extension loaded (see [Data Sources](#data-sources)): after a `ticket-code` is edited by hand, the window follows it once the registry is reloaded — `duet.refresh` or a window reload.

| Behavior | Why it matters |
|----------|----------------|
| The only question is the name, in an input box. Escape cancels; Enter on an empty box goes on with no name | One gesture. The number is Duet's to give, never the user's to type |
| The name goes to the Backend as typed; the Backend makes the folder name (PascalCase, only letters and digits: `ui research`, `UI research` → `UiResearch`; `синхронизация корзины` → `СинхронизацияКорзины`). The input box only counts the letters and digits (`ticketNameLength`) and refuses more than 100; the Backend's word rule (four or more words are rejected) is not checked in the box: it comes back as the Backend's refusal after Enter, and the next box opens with the refused name in it (`BinActions.refusedName`), so a refusal does not cost the typing | One strict rule, kept in one place, gives one name however the text was typed and whoever made the ticket — a person or an agent. A slash or a dot cannot make a nested or hidden folder. The folder name also names the workspace file of the window |
| Number: the extension passes no code — only the name of the window's workspace; the Backend reads its `ticket-code` at that moment, takes the code of its tickets workspace and one above the highest project number among all tickets of `work/`, `backlog/` and `archive/`. No code, or `inherit` with no ancestor that has one — the Backend's refusal, shown as it came. A folder that cannot be read — a cloud drive may fail so — is the Backend's refusal and nothing is created | The archive holds numbers too; counting the shelves alone would hand out a taken one, and so would counting a shelf that failed to read as empty |
| The folder is `work/<number>_<Name>`, or `work/<number>` without a name | A new ticket never lands inside an existing one |
| The Backend holds a lock while it counts and creates, so two of its callers cannot take one number. After creating, the number is still looked up again: when another folder carries it too — made by hand in the same moment — one line names both folders and no window is opened | A clash is rare and can be fixed by hand, but only when it is seen; opening by number would otherwise bring the other ticket's window forward |
| `INDEX.md` is written by the Backend: `folder-type: ticket`, `ticket-type: task`, `opened:` the local day, `parent: null`, `additional-projects` for an ordinary desk, and a heading. When the write fails, the Backend removes the folder and the number stays free | Without it the ticket has no type in Корзина, and an agent cannot tell a fresh ticket from one that lost its map |
| Then the ticket is opened in a new window by the same path as «open in a new window» of a bin row; the board reads the folders before that, and also when creating failed. The notepad is made by that window at its start. When the window could not be opened, one line says that the ticket exists and where | One way to open an intent; the notepad belongs to the window. A ticket made without a window must not go unnoticed |
| Runs in the queue of the bin commands; the name is asked before it takes its turn. A workspace whose name cannot be a file name is refused before the question; when the home of the window changed while the name was being typed, one line says so and nothing is created | No interleaving with a move or a drop, and an open input box holds up nothing |
| The Backend's refusal is shown as it came, in English; when the Backend does not answer, one line says that tickets are created and moved by it | The extension keeps no copy of the rules to fall back on: a second copy is how a button and an agent come to disagree |

#### Notepad

In an intent window, and only there, at start (`vscode/intents/notepad.ts`, decisions in `intents/notepad.ts:planNotepadFix`):

| Rule | Why |
|------|-----|
| No `Notepad.md` right in the ticket folder → created with `# DUE017 · Intent Switcher · Notepad` and an empty line. The ticket folder itself is never created | The notepad is part of the intent's window |
| File present: no level-one heading as the first line → added; a wrong one → replaced, its text kept on the next line as a quote `> …`; a right one → the file is not touched | The heading names the intent in the tab; the user's own heading is not lost |
| A wrong heading of the shape `# <number> · … · Notepad` — one Duet wrote — is replaced without a quote | Otherwise quotes pile up with every rename of the ticket |
| The first line is looked for after the frontmatter, which counts only when line one is exactly `---` and a closing `---` follows; empty lines before the heading are skipped | A notepad may carry metadata |
| The edit goes through the editor's document and is saved; a notepad with unsaved changes is left alone this time | Writing the file past an open editor would fight the user's unsaved text |
| Then, unless a pinned tab with the notepad exists, it is opened and pinned, and the tab that was active becomes active again | The notepad must not take the user out of the chat |
| Pinning happens at most once per window session: `vscode.env.sessionId` is kept in `workspaceState` | The extension may restart inside a living window; pinning again would undo the user's choice to unpin or close, which holds until the window starts again. Checked on VS Code 1.140: `sessionId` survives an extension-host restart and changes on a window reload |

### Work view

«Рабочая папка» (DUE018). What the user sees: [UI.md → Рабочая папка](UI.md). The behaviour is set by the accepted model of the ticket; Explorer is the ceiling of caution — no protection stricter or more complex than Explorer's is built unless the user named the case.

Pure logic: `core/folderView/` — a tree of one folder with an order of its own, a filter and an expansion memory, knowing nothing of tickets, because the same parts are meant for views to come — and `core/work/`. Wiring: `vscode/work/`. The ticket of the window is found through its owner (`IntentsRuntime.own.ownerPath`), so a ticket window built around another workspace shows its ticket.

#### Which ticket

`work/shown.ts:nextShown` — a pure function over «what is shown» and an event: the start and the refresh button, a workspace selection (empty), a ticket row of the bin from any workspace, the shown folder gone. The shown ticket is a number *and* a folder path: the bin shows two folders of one number as two rows. The folder is found by `locateTicket`, which, unlike the bin's reader, tells «no such ticket» from «the folders did not answer». Every choice takes a request number; a reading that ends under an older one is dropped, and a file operation holds the paths of the ticket it began in (`WorkView.exclusive`).

#### The tree

| Rule | Why |
|------|-----|
| The folder is read into memory whole (`folderView/snapshot.ts`), each folder with a timeout; `getChildren`, `getTreeItem`, `getParent` answer from the snapshot at once | An asynchronous answer lets two readings of one folder meet («Element with id … is already registered»), and «expand all» needs the whole tree |
| On macOS a name is brought to NFC as it is read | File events come in NFC while `readdir` gives the name as stored; the user's drive holds names in both forms |
| The tree element is a string `<number>\|<kind>\|<path>`; the row id adds a number of the window and, for a folder, its *epoch* | The extension host finds a row by the identity of its element. The window's number keeps a row dropped from another window from being taken for the view's own |
| One watcher on the ticket folder; an event names a folder to read again, 250 ms after the first event and without restarting the count; overlapping readings are joined (`intents/coalesce.ts`); a folder whose listing did not change is not redrawn | The ticket lies inside a folder the window watches already, so the events are Explorer's own. An agent that keeps writing must not hold the tree back |
| Redraws go through one gate of 25 ms, as in the bin; while a drag is under way nothing is drawn | Two refreshes a few milliseconds apart make the tree ask for rows already replaced; a row must not move from under the pointer |
| A symbolic link to a folder is read while its target lies inside the ticket and is not a folder above the link; else its row shows one line with the reason | The view shows one ticket, not the disk |

#### Hidden files

`folderView/filter.ts:computeHidden` repeats Explorer's own filter (`FilesFilter.isVisible`, VS Code 1.104). The matcher of `files.exclude` (`folderView/glob.ts`) and the reading of `.gitignore` (`folderView/ignore.ts`) are that version's rules written out: Explorer's matcher is not exposed to extensions, the extension has no dependencies, and glob libraries differ in dialect. The visible editors are the active tabs of the tab groups. A newer VS Code may judge a pattern differently — in case, for one — and then the two trees differ until these files follow it.

#### Order and pins

The order of a folder is computed, never stored: folders by the alphabet, then files by the alphabet (`names.ts:compareDefault`), with the pinned rows of each kind first (`order.ts:mergeOrder`). Only the pins are kept: `<owner>/.vscode/duet-work-order/<number>.json` — next to the order of the bin, one file per ticket: `{ "version": 2, "folders": { ".": { "dirs": [names…], "files": [names…] }, "sub/folder": { … } } }`, names in NFC. The file name is the one of the earlier model.

| Rule | Why |
|------|-----|
| A folder has two lists of pins, of folders and of files; a pin speaks of its own kind only (`mergeOrder`) | Folders and files are never mixed |
| A list that is absent means the pins the folder starts with: for the files of the root — `PINNED_FILES` (`INDEX.md`, `AGENDA.md`, `Notepad.md`), anywhere else none (`startingPins`). The list is written out when a person first changes it, and a folder whose pins are again the starting ones loses its key (`applyOrderOps`) | The file holds only what a person changed; «reset» is «delete the key» |
| A pin is a name: a name that is not on the disk is not shown and stays in the list; a deletion and a move to another folder do not touch it. Only «Открепить», a reset and a rename through the view change it (`pin`, `unpin`, `reset`, `rename`) | The file may arrive from another machine before the file it speaks of — the lesson already written into `binOrder.ts`; and a starting pin must survive the file being made anew |
| A drop inside one folder becomes operations on pins (`workCommands.ts:reorder`): `pin` for the dropped rows that are not pinned, then `place` next to the pinned target. A drop into another folder is a move and writes no pins, except `moveFolder` that carries the keys of a moved folder | Moving and pinning are told apart by the folder, which a person sees before dropping — not by what happens to lie under the pointer |
| Kept the way the order of the bin is: only the exact file name is read; before a write the file is read again and the operation is applied to what was read, touching only the keys it names; one write in place (`order.ts:changeOrder`). No lock and no journal | The neighbour's way, and Explorer's level of caution: two windows that change the pins of one ticket in the same instant leave one of the two changes |
| A file that cannot be read or parsed, or carries a newer `version`, is never written: the rows stand by the last pins read well, and a change is refused with the reason (`orderLock`). The same while two folders carry the ticket's number | Unreadable pins must not be replaced by none |
| A file of version 1 — the free arrangement, a list of names per folder — is read as a file with no pins (`parseOrder`) and replaced by the first write. An extension older than this one reads a file of version 2 as «newer»: it shows the default order and refuses to write | Nothing is migrated: the free arrangement was given up, not converted |
| The view does not recognise a rename made past it: the new name is not pinned, the old one waits in the list | Explorer has no such thing, and no sign of «the same file» is reliable — an agent's write through a temporary file changes the inode |

#### Expansion

VS Code keeps the expansion of a row of an extension's tree by its id, in the memory of the window only, and gives no call to collapse one row; while a row with an id is in the tree, the state its `TreeItem` declares is ignored. So the view keeps the set of expanded folders itself (`work/tree.ts:WorkTree`), always declares the state from it, and to change a folder against the tree's memory raises the folder's *epoch*, which is part of its id: the tree draws that folder anew in the declared state, and every other row keeps its id — and with it the selection and the scroll. One counter for the whole tree, as in the bin, would drop the selection at every press; collapsing all and revealing folder by folder, as `AccordionController` does, would raise a hidden view and scroll it.

| Rule | Why |
|------|-----|
| The set changes in two ways: the tree reports what a person did (`didExpand`, `didCollapse`), or the view decides (`enforce`). An event that repeats what the set holds is the echo of the view's own redraw | — |
| «Одна папка за раз» is one pure function, `expand.ts:oneAtATime`, applied wherever a folder is expanded | The rule must not depend on who expanded |
| During a drag of the view's own rows an expansion is recorded and nothing else happens; at the end the rule is applied once — for the folder of the target after a drop, of the source after a cancel (`WorkTree.endDrag`). The end is known from `handleDrop` and from the cancellation of the token `handleDrag` was given; a drop taken outside the tree reports neither and counts as a cancel at the next event of the view or of the editor | Decided by the user: while dragging, nothing collapses |
| With the rule on, expansions of folders below the one just expanded that come within 50 ms are the tail of the platform's recursive gesture: they are not taken, and those folders are drawn collapsed | The gesture sends an event per folder of the branch |
| What is expanded, the rule and its level are written together to `DuetData/views/work/tickets/…`, 500 ms after the last change of this window and synchronously in `deactivate`; only a window that changed them writes. The file is read on every entry into a ticket and never watched | A ticket comes back whole; a window already showing it does not jump after another one |
| The file of the active editor is shown by expanding the way to it in the view's own set and then calling `reveal` with `expand: false`, only while the view is visible | Left to `reveal`, the expansions would come back as if made by hand; `reveal` raises a hidden view |

#### File operations

`vscode/work/workDisk.ts` — through `workspace.fs`, the file service Explorer itself uses: a rename moves the open tab along and a trash closes it exactly as after the same act in Explorer, and since `workspace.fs` sends no rename events to extensions, no link is rewritten and nothing lands in the editor's undo stack. Deleting uses the trash; when it refuses, the object stays. One operation runs at a time and nothing is queued.

An operation acts on what the disk says at the moment of the change, not on what the tree showed when it was asked for — between the two a name box or a question may stand open for any time, and every reading of the disk takes its own:

| Rule | Where | Why |
|------|-------|-----|
| Every operation that writes into a folder first reads that folder and the one above it, and goes on only when the folder is there and read. A folder that did not answer, a link out of the ticket and a folder that is gone each refuse in one line | `WorkView.unconfirmed`, `folderTrouble` | A listing that failed used to read as an empty folder: a taken name passed for a free one, and a move made a deleted folder again |
| A new file is created by the disk's own exclusive create (`fs.writeFile` with `wx`), not by `workspace.fs.writeFile` | `workDisk.ts` | `workspace.fs.writeFile` writes over a file that is there; Explorer's own create refuses one. The exclusive flag also closes the gap between the check and the write |
| What is unsaved is asked again right before each rename, move and delete, and by the real place of the files — a file open under one path is found when the row reaches it through a link to its folder. A row that is a link itself is acted on as the link | `WorkView.unsaved` | The refusal of T78 was checked only before the name box and before the question |
| An operation writes the order into the file of the ticket it began in, named when it began; the tree is touched only while that ticket is still shown | `Operation.writeOrder`, `WorkView.writeOrderOf` | The order used to go to whatever ticket was shown when the operation ended |
| A name that differs from the renamed one in case alone passes only when no other object of the folder bears it | `WorkView.isTaken` with `except` | Two names that differ in case are two files on a disk that tells them apart |
| An act on several objects that stops half-way says why, what was done before and what was not begun | `partial` in `workCommands.ts` | The set must not have to be repeated whole |
| A write or a deletion of any `.gitignore` in the ticket or above it reads the rules of hiding anew | `WorkView.diskChanged`, the `**/.gitignore` watcher in `watch` | A change of its text changes no listing, and after a deletion no listing holds the file |

A test of these rules goes through the command of the view (`workView.test.ts`, «Ревью: …»), not through the pure function alone: the drop that always landed before its target passed the planner's own test, which handed it a target taken from the same array of rows.

#### What is not built

No row for the ticket; no folded folder chains; no nesting of related files; no git marks; no search of its own; no «open to the side» and no terminal; no cut, copy and paste; no undo of file operations; no relative path; no create buttons in the title; no opening of `INDEX.md` when a ticket is chosen; no rewriting of links; no permanent deletion.

### Tree Decorations

`TreeDecorationProvider.ts` is a `FileDecorationProvider`: a row names an address as its `resourceUri`, and the provider answers with the colour of the row's text. Registered at the start of activation, before Backend is asked for anything — «Активная Работа» needs it with Backend down.

| URI Scheme | Format | Decoration |
|------------|--------|------------|
| `duet-tree` | `duet-tree:/separator/<index>` | `disabledForeground` colour — separator rows of «Все проекты» read as gaps |
| `duet-tree` | `duet-tree:/intent-color/<colour id>/<key>` | the colour of a window — rows of windows in «Активная Работа», rows of tickets with an open window in Корзина |

A decoration can name a colour only by a theme colour id, never by its hex value, so the eight colours of the palette are declared in `contributes.colors` as `duet.intent.color1` … `duet.intent.color8` (`intents/colors.ts:intentColorId`): in light themes the palette colour itself, in dark themes a lighter shade of it. The colour is a function of the address alone: a window that changes its colour gives its rows a new address, so no change event is needed. A row with a `resourceUri` must carry an icon of its own, or the tree draws a file icon from the icon theme; the intent views give every row an icon picture (`vscode/providers/rowLook.ts`, `intents/rowIcon.ts`) — the emoji drawn as a 16-pixel SVG, or an empty one. The user setting `explorer.decorations.colors` switches these colours off, as it does everywhere.

«Все проекты» does not use the colour decoration — its node labels carry their own emoji-based status (see UI.md).

`NotepadDecorationProvider.ts` is a second `FileDecorationProvider`, for one real file: in an intent window the name of its own `Notepad.md` — on the tab, and wherever else the editor lists the file — takes the colour of the window, from the same declared colours and by the same rule «the colour in force now»; a change of the window colour is told to the editor through `onDidChangeFileDecorations`. Only the notepad of the ticket the window is opened on, never its folder (`propagate: false`), and nothing in a workspace window. The editor gives a single file only the colour of its name; a tab's background can be set only per state of the tab, the same for every file of the window.

## Engineering

### Build & Release

Per-package pipeline (full release contract: see /spec/PRODUCT.md → Pre-commit Verification):

```bash
npm run vsix   # bump + build + package → dist/duet-{version}.vsix
```

`build-vsix.js`: bump patch in `package.json` and the root `package-lock.json` (`scripts/sync-lockfile-version.cjs`) → update UI title → esbuild --production → vsce package. The built VSIX is then copied into `DuetData/` (release rule in [PRODUCT.md → Pre-commit Verification](../../../spec/PRODUCT.md#pre-commit-verification)).

| Script | What |
|--------|------|
| `esbuild.js` | Bundle extension to `dist/extension.js` (CJS for Node, `ws` inside); the title bar page to `dist/page/loader.js` and `dist/page/titlebar.js` (ESM for the browser, `platform: 'browser'`) |
| `build-vsix.js` | Orchestrates: version bump + package + vsce |

`check-types` runs `tsc` twice: the root `tsconfig.json` (Node, `src/page` excluded) and `tsconfig.page.json` (DOM, no Node types). `ws` and `@types/ws` are devDependencies: the VSIX is packed with `--no-dependencies`, so everything the runtime needs is inside the bundles.

Extension is a thin UI client — no backend bundling. Host handles backend deployment via `deploy.ts`.

### Testing

| Layer | Tool | Approach |
|-------|------|----------|
| `core/` | vitest | Unit tests with mock `WorkspaceEntity[]` and `DuetApiClient`; the cases of DUE063 — the rules, the windows of the design's examples, the identity of a window from its file, the second folder that follows, the bin and the new-ticket button of a desk — in `deskWorkspace.test.ts` |
| `vscode/` providers and commands of the intent views and of the work view | vitest | Run against a stand-in for the `vscode` module: the intent views declare theirs in the test file; the work view uses `test/unit/helpers/fakeVscode.ts` — a tree view a test can play the person on — and `helpers/memDisk.ts`, a disk in memory. `workManifest.test.ts` reads `package.json`: a menu is all declaration |
| The title bar | vitest | `titlebarPatch.test.ts` — the pair of files on the `workbench.html` and checksums of VS Code 1.148 (`test/unit/fixtures/titlebar/`), commands on a real temporary folder, the lock; `titlebarChannel.test.ts` — addresses, messages, the handshake, a `ws` server refusing a wrong origin or token; `titlebarServer.test.ts` — the production `TitleBarChannel` against real sockets, with `vscode` stood in: version handshake, a page that reconnects, reorder, the allowed actions; `titlebarTabs.test.ts` — labels, layout, drag, `TabsFeed`. What only a window shows — the bar, real clicks and drags, the popup, zoom, the warning, a full restart — is checked by hand on a copy of the program with its own profile |
| Agent chats | vitest | `agents.test.ts` — the card's reader against Claude Code over `fixtures/claude-agent-loading.json` (every case: shown exactly when Claude Code loads it, with its name and description, the name read back unchanged from a request; the cases not shown on purpose listed with their reason), and reading agents (valid, `icon` and its first grapheme, `initialPrompt`, the reasons a file is skipped, the fence and Claude Code's second pass, merge keys, a blank description and hooks as probed on Claude Code, its name rules, a name the request cannot carry, order, two files with one name, the 1 MiB limit, subfolders and `*.md` only, symbolic links to files and folders, a link cycle read once, two links to one folder and two paths of one file counted once, real duplicates through links, the same on a real disk through `nodeFs.realpath`; tags left as text, merge keys with no map, a quoted merge key, `kindOf` of objects that are not maps) and the workspace name rule over `tests/shared/workspace-name-cases.json`, the cases the wrapper's tests read too; `agentLaunches.test.ts` — ids and their order, the body, publication without overwriting (two windows at once; a window publishing while another publishes and a wrapper takes), the three outcomes with a scripted wrapper on a memory disk and two fake clocks, the plain chat's request without the agent line confirmed by `result: no-agent`, the success a press does not expect, a failed open command and one that throws at once, the wait on the monotonic clock, stale files in every state, the arguments of the open command, and `link` and the modes on a real temporary folder; `wrapperSetting.test.ts` — the setting when empty, ours and foreign, readiness with no, a compatible and an incompatible wrapper, and its change when `claude-wrapper.json` appears or changes; `agentChats.test.ts` — the real `WrapperSetting` and `AgentCard` wired by `registerAgentChats` on a real temporary folder, only the VS Code API a stand-in: another program in the setting, then the person fixes it (or empties it and the procedure writes it) and the tiles appear without a reload, set back and they hide with the current reason, a change with no event drawn only after «Обновить», another setting running nothing; `agentCard.test.ts` — the page model (tiles by name, empty lines, the three outcomes as lines), the card on a memory disk with a scripted wrapper and a fake clock (the empty states in their order, readiness asked fresh only at a press, the request of a press, the three outcomes, a failed open, a refused press, a failed publication, an unknown name, a second press and the plain chat during a wait, the plain chat publishing its request without the agent line and held until `result: no-agent`, a tile pressed right after the plain chat refused until its outcome, the plain chat's outcomes (a wrapper error, the other success, nobody taking the request, no result line, a failed open), its deadline on the monotonic clock with an open command that never settles, a request it cannot publish, its request in a workspace with no agents, the plain chat with no request when no wrapper would take one (not ready, a window problem, no DuetData, a check that throws) held only until its open command settles and released with a warning at 15 s when it never does, a chooser closed and opened again during either wait, «Обновить» checking readiness again, a page closed or hidden during the wait turning the outcome into a notification); `chats.test.ts` — the Claude card drawn by the page script on a DOM stand-in (heading, tiles with and without icon, tooltip, the messages a tile, the link and «Открыть журнал» send, the wait, the plain chat opening with its spinner and «Открываю…», the lines, the empty states, the grid, ellipsis and icon clip rules) and the controller passing only known actions on, «Обновить» with a recheck. Previews of the page in a light and a dark theme are rendered from `chooserHtml` and looked at in a browser; a real window, the real Claude tab and the real wrapper are checked by hand |
| `vscode/` in a real window | @vscode/test-electron | Integration tests (planned). What only a real window shows — a click, a drag, the keys, the trash, the cloud drive — is checked by hand |

### File Map

| Concept | File |
|---------|------|
| Pointer reading (sync) | `core/pointer.ts` |
| DuetData paths | `core/paths.ts` |
| Backend API client | `core/api-client.ts` (incl. `deployInstructions`) |
| Deploy-instructions trigger | `vscode/extension.ts` (`triggerDeployInstructions`) |
| Rules of resolution: tickets workspace, owner of a ticket, additional workspaces and repos of a ticket, workspace of a window, home of the bin | `core/workspaces.ts` (`ticketsWorkspaceOf`, `ownerOfTicketPath`, `additionalWorkspaces`, `ticketRepos`, `windowWorkspace`, `binHome`) |
| The registry for commands registered apart from the views | `vscode/registry.ts` (`getWorkspaces`, `getRootFolders`) |
| Workspace tree logic («Все проекты» view) | `core/tree/workspaceTree.ts`, `vscode/providers/WorkspaceTreeProvider.ts` |
| ПРОЕКТ view | `vscode/providers/WorkspacePanelProvider.ts` |
| ПРОЕКТ tree shape | `core/tree/workspacePanel.ts` (`buildWorkspacePanel`) |
| Sidebar state (context keys) | `core/sidebar-state.ts` |
| Workspace window generation | `core/workspace.ts` (`workspaceWindowFolders`, `WorkspaceManager.writeWorkspaceFile`) |
| Copy @-path command | `vscode/commands/copyAtPath.ts`, `core/pathUtils.ts` (`formatTicketReference`, `formatWorkspaceReference`, `formatAtReference`) |
| Intent name, row text, notepad heading | `core/intents/naming.ts` (`rowText`) |
| Intent and workspace window by workspace-file path, identity of a window, workspace key, program folder name | `core/intents/window.ts` (`windowIdentityOf`) |
| Row icon picture, row colour address | `core/intents/rowIcon.ts`, `vscode/providers/rowLook.ts` |
| The runtime for commands registered apart from it | `vscode/intents/current.ts` |
| Window markers, reservations, order of active intents | `core/intents/markers.ts` (`MarkerStore`, `splitMarkers`, `serializeMarker`) |
| Active windows from markers, their order, row text, linger | `core/intents/active.ts` (`orderActive`, `reorderActive`, `activeRowText`) |
| Window colour, theme colour ids | `core/intents/colors.ts` (`chooseIntentColor`, `intentColorId`) |
| Intent workspace file and its folders, colour block, colour of a workspace window | `core/intents/workspaceFile.ts` (`ticketWindowFolders`, `planIntentWorkspace`, `windowColorBlock`, `planWorkspaceColor`), `core/jsonc.ts` |
| Ticket folders, frontmatter, move between shelves, the name, icon and code of a project | `core/intents/tickets.ts` (`TicketReader`, `resolveTicketNow`, `readWorkspaceManifest`) — reading only; creating a ticket and moving it between shelves is the Backend's, through `core/intents/ticketService.ts` (`ServerTicketService` → `POST /tickets/{action}`) |
| Bin layout and drop decision | `core/intents/binTree.ts` (`buildBinTree`, `decideBinDrop`) |
| Remembered order (both views) | `core/intents/order.ts`, `core/intents/binOrder.ts` |
| Notepad heading decision | `core/intents/notepad.ts` (`planNotepadFix`) |
| Intents state of a window (own marker, watcher) | `vscode/intents/IntentsRuntime.ts` |
| The ticket folder and the worktrees of a ticket window: composition, check of an open window | `core/intents/worktrees.ts` (`repoFolders`, `reconcileFolders`, `isTicketFolderOf`, `folderEdit`), `core/intents/worktreeSync.ts` (`WorktreeSync`), `vscode/intents/worktreeSync.ts` (`watchWorktrees`) |
| «Активная Работа» / Корзина views | `vscode/providers/IntentsProvider.ts`, `vscode/providers/BinProvider.ts` |
| Board of tickets, its watcher, joined readings | `core/intents/board.ts`, `vscode/intents/boardWatch.ts`, `core/intents/coalesce.ts` |
| Intent commands | `vscode/commands/intents.ts` (`BinActions`, `switchToIntent`); `vscode/commands/openTicket.ts` (`TicketOpener`) |
| Linked workspace preview / return | `vscode/intents/workspaceViews.ts` (`WorkspaceViews`) |
| Workspace repo preparation | `vscode/commands/workspaceRepos.ts` |
| Notepad at window start | `vscode/intents/notepad.ts` |
| Tree decorations (separators, window colours) | `vscode/providers/TreeDecorationProvider.ts` |
| Colour of the notepad's name on its tab | `vscode/providers/NotepadDecorationProvider.ts` |
| Accordion controller | `core/tree/AccordionController.ts` |
| Work view: names, default order, name of a copy, judging a typed name | `core/folderView/names.ts` |
| Work view: a folder read into memory, what to read again on file events | `core/folderView/snapshot.ts` |
| Work view: what is hidden — `files.exclude`, `.gitignore`, visible editors | `core/folderView/filter.ts`, `glob.ts`, `ignore.ts` |
| Work view: the order of a folder, the pins file and its operations | `core/folderView/order.ts` |
| Work view: rows, the empty row, screen order | `core/folderView/rows.ts` |
| Work view: expansion as pure functions, «одна папка за раз» | `core/folderView/expand.ts` |
| Work view: meaning of a drop, targets of a command, focus after a deletion | `core/folderView/drop.ts` |
| Work view: what is available — the context keys | `core/folderView/availability.ts` |
| Work view: which ticket is shown, the header, finding the ticket folder | `core/work/shown.ts` |
| Work view: the tree of one ticket — expanded set, epochs, drag, filter | `core/work/tree.ts` (`WorkTree`) |
| Work view: the ticket file and the window file | `core/work/viewFiles.ts`, `core/paths.ts` |
| Work view: provider, watchers, header, context keys, name box | `vscode/work/WorkView.ts` |
| Work view: commands on files, drop, import | `vscode/work/workCommands.ts` (`WorkActions`), `vscode/work/workDisk.ts` |
| Work view: registration and the table of commands | `vscode/work/registerWorkView.ts` |
| One-line notices | `vscode/notify.ts` (`say`, `inform`) |
| Title bar: the pair of files, its state and the commands on it | `core/titlebar/patch.ts` (`readPair`, `planCommand`), `vscode/titlebar/patcher.ts` (`runCommand`, `installPage`, `locateWorkbench`) |
| Title bar: `vscode-file` addresses, the protocol of the channel | `core/titlebar/fileUrl.ts`, `core/titlebar/protocol.ts` |
| Title bar: tabs from rows, their layout, the drag | `core/titlebar/tabs.ts`, `core/titlebar/layout.ts`, `core/titlebar/drag.ts` |
| Title bar: the button, the channel | `vscode/titlebar/titleBar.ts`, `vscode/titlebar/channel.ts` |
| Title bar: the page and its loader | `page/titlebar.ts`, `page/loader.ts` |
| Agent chats: agents of a workspace | `core/agents/agents.ts` (`readAgents`, `readAgentFrontmatter`) |
| Agent chats: the launch request, its states, the wait and its outcomes | `core/agents/launches.ts` (`requestId`, `publishRequest`, `awaitLaunch`, `pressNewChat`, `LAUNCH_PROTOCOL`) |
| Agent chats: `claudeCode.claudeProcessWrapper` and readiness | `core/agents/wrapperSetting.ts` (`checkWrapper`, `planSetting`, `readiness`), `vscode/agents/wrapperSetting.ts` (`WrapperSetting`) |
| Agent chats: the agents of the chooser's Claude card — tiles, empty lines, the press, the wait, the outcome, the plain chat | `core/agents/card.ts` (`AgentCard`, `agentTiles`, `outcomeLine`), the model in `core/chats/view.ts` (`AgentCardView`), drawn by `chooserHtml` |
| Agent chats: registration at activation, the watch, the notification, «Открыть журнал» | `vscode/agents/agentChats.ts` (`registerAgentChats`) |
| Entity types in Extension | `core/api-client.ts` → `WorkspaceEntity` type |
