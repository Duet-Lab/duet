# Duet

Duet is a personal operating environment. You organize the things you care about in *projects* (`project folders`): each one is a folder of plain files that you own, carrying `context.json` and an `INDEX.md` (`folder-type: project`) that says what it is for, and keeping tickets — tasks, initiatives and routines — on its shelves. Live work happens in multi-root *workspaces* assembled around a ticket or a project window. AI agents get their working context from those project and ticket folders, not from chat history, so the same folders serve you and the agents you work with.

Duet is an organizational technology for indie creators, and its projects form a tree with several roots, not a flat list. The usual AI environments — Claude and ChatGPT projects, Cursor, Codex, Antigravity — keep a flat list of projects, which works while a person has up to five projects in their life. With fifty projects, each holding its own tickets — tasks, initiatives, routines, backlogs, ideas, drafts — a flat list no longer fits in anyone's head, and a tree holds a life far better. In Duet a session in a nested project reads the entry file of its root (and meta-project) as well as its own, and a desk (`ticket-code: inherit`) — a project folder with an environment of its own — works on the tickets of the business it serves and reads that business's entry file too. What the project folders mean to you — enterprises, businesses, divisions, desks — is your own vocabulary, mapped onto `project folders` without locking the platform to one hierarchy.

Duet is built for one person's daily use and developed in the open. It is not a product yet.

## Status: pre-alpha

There are no promises here. The file formats, the MCP tools, the HTTP API, and the folder layout change between commits without migration or notice. There is no release schedule, no support, and no backward compatibility. The specs describe the current state, not a contract.

If you try it anyway, two things are worth knowing. Your own data stays in folders you choose, as Markdown and JSON, so removing Duet loses nothing of yours; Duet keeps its own state in a separate `DuetData` folder. And Duet Host writes into the configuration of AI clients it finds on the machine (Claude Code, Codex, Antigravity, Claude Desktop, and experimental Posit Assistant support in Positron): it registers its MCP server there and installs no global prompts. When you open a project window, Duet writes `GeneralPurpose` (an additive layer over the client's own coding instructions) with its skill-modules, and the project's standalone skills and MCP servers, into the project folder. An agent chosen for a BB thread is installed into an isolated environment under `DuetData/agents/` or `DuetData/workspaces/bb/`, with its skill-modules in `DuetData/modules/`. Read the Host spec before you let it do that on a machine you rely on.

## Using the command line

Already set up in Duet Host? You can work with projects and tickets without starting or installing a server. The commands below use the same folders as your other clients. Replace the example names with your own.

```sh
duet project scan                 # Index the configured roots on this computer.
duet project list                 # Find the project name and ticket code.
duet orient .                     # Start in the project's directory.
duet ticket list --project Studio
duet ticket show ART042
duet path resolve '@ART042/INDEX.md'
```

Only the scan writes data here. Run it again after adding or moving projects when no server is watching. A ticket number stays the same when its folder moves.

**Running in a sandbox?** Duet uses the permissions of the process that runs it. Before working with projects, even for a single ticket, it checks DuetData and every configured root. If some folders are unavailable, the command stops and lists the paths together. Use your client's permission prompt to request access to those folders in one go, or reconnect an offline drive. If you can't get access, stop and report the paths. Don't create empty folders or edit the root list to get past the check. Even a ticket lookup needs to open its local lock file. If it's missing, allow Duet to create it under `DuetData/.locks`. Help, the guide, and `duet shell data-path` still work without project access.

**Before writing:** if an older server is running, stop or update it first. Old servers don't coordinate writes with the command line. You don't need a server for any of the following:

```sh
duet ticket create "Color study" --project Studio
# Use the number Duet just returned, not the example number below.
duet ticket edit ART042 --description "Compare two palettes"
duet ticket prepare ART042
```

Each successful create assigns a new number. If you lose the response, check the owner's work, backlog, and archive shelves before trying again. A move can remove worktrees and branches. Read `duet ticket move --help` first.

**Find your next command:** `duet` shows the main groups, `duet ticket` lists ticket operations, and `duet help ticket edit` shows arguments, effects, and an example. Try `duet guide paths` for addresses, `duet guide json` for scripting, or `duet guide commands` for the complete list. Integration commands under `duet shell` operate on workspace files; they don't drive a running editor.

```sh
duet ticket show ART042 --json
duet shell workspace folders ART042 --json
```

With `--json`, read one JSON object from stdout. Exit status 0 means the operation succeeded, 1 means it failed, and 2 means a usage error. Check individual items in a batch. [Response formats, side effects, and concurrency](spec/PRODUCT.md#command-line).

New to Duet? Follow [Installing](#installing) below first. For a configured machine that only needs the command line, install the Python package with `uv tool install .` from the repository. Use the editable installation below for building Host or the extension and deploying the server from source.

## What is in the repository

A monorepo with four components. The `duet-core` prompt and the skills live in [duet-work](https://github.com/Duet-Lab/duet-work).

| Package | What it is | Spec |
|---------|------------|------|
| `src/duet` | The `duet` command and the Python package it runs. Manages projects, tickets, instructions, and workspace files directly. Also runs the setup commands used by Host. | [`spec/PRODUCT.md`](spec/PRODUCT.md#backend-lifecycle--version) |
| `packages/host` | Electron tray app. Runs the setup wizard, writes all configuration, runs `duet backend` to deploy and start the backend, configures AI clients. | [`packages/host/spec/COMPONENT.md`](packages/host/spec/COMPONENT.md) |
| `packages/backend` | HTTP and MCP adapters for the same operations. Handles server startup, file watching, and client connections. | [`packages/backend/spec/COMPONENT.md`](packages/backend/spec/COMPONENT.md) |
| `packages/extension` | VS Code extension. Tree views over projects and tickets, project and ticket workspace windows, a thin client of the backend. | [`packages/extension/spec/COMPONENT.md`](packages/extension/spec/COMPONENT.md) |

Start with [`spec/PRODUCT.md`](spec/PRODUCT.md): the domain model, the file layout, and how the components talk to each other.

## Installing

This is how the author installs Duet. Nothing is signed, nothing is published to a store or marketplace, and every step may be out of date by the time you read it.

### Requirements

- macOS or Windows. Linux builds come out of CI but have not been used.
- [uv](https://docs.astral.sh/uv/getting-started/installation/), which installs the `duet` command and a Python for it. The backend runs in a virtual environment that `duet` creates.
- VS Code 1.104 or newer.
- `git`, if any of your projects declares repositories: the backend clones them with the system git.
- Node.js 24 (the version in `.nvmrc`) and npm, to build Duet Host and the VS Code extension.

### 1. The `duet` command

Clone the repository and install the command from it, in editable mode, so it runs the code of this clone:

```bash
git clone https://github.com/Duet-Lab/duet.git
cd duet
uv tool install --editable .
uv tool update-shell
```

The last command adds the folder of `uv`'s commands to `PATH`; open a new terminal afterwards. Then `duet help` works from any folder, on macOS, Windows, and Linux. After a `git pull` that changes the command's dependencies, run `uv tool install --editable . --reinstall`.

`duet backend status` says whether the backend is installed and running; `deploy`, `start`, `stop`, and `restart` do the rest. Each prints its progress, and with `--json` one JSON object, for agents and for Host. `duet backend deploy` installs `packages/backend` of the clone the command runs from, or another folder given with `--source`. A started backend keeps running until `duet backend stop`, whoever started it. Commands that change the backend take turns, so Host and several agents can call them at once.

The backend commands cover the server only. What belongs to Duet Host — the Claude wrapper for VS Code, the AI clients' settings, the README in `DuetData` — is updated by a deploy started from Host, not by `duet backend deploy` from a terminal.

### 2. Duet Host

With the clone from step 1, the command builds Host from it and installs it:

```bash
duet host update
```

It builds with the clone's current version, quits a running Host, puts the new one in place (`/Applications/Duet.app` on macOS; on Windows by running its installer silently; `~/Applications/Duet.AppImage` on Linux), and starts it. Run it again after pulling or changing Host. The backend keeps running meanwhile.

Without a local build, take an installer from CI instead:

There are no GitHub Releases. Every push to `main` that touches `packages/host` runs the [Build Duet Host](https://github.com/Duet-Lab/duet/actions/workflows/build-host.yml) workflow, and the installers are attached to the run as artifacts: `duet-host-mac` (`.dmg`), `duet-host-win` (`.exe`), `duet-host-linux` (`.AppImage`, `.deb`, `.snap`). Open the latest green run on `main`, scroll to *Artifacts*, download your platform. You need to be signed in to GitHub to download, and artifacts expire 90 days after the run.

The builds are unsigned, so the operating system will object.

macOS refuses to open the app. Copy `Duet.app` to `/Applications`, then clear the quarantine flag:

```bash
xattr -dr com.apple.quarantine /Applications/Duet.app
```

Windows SmartScreen shows "Windows protected your PC". Choose *More info*, then *Run anyway*.

### 3. VS Code extension

The extension is not published anywhere, and CI does not build it. The command builds it from the clone from step 1 and installs it into every editor of the VS Code family on the computer — VS Code, VSCodium, Cursor, Positron, Antigravity IDE, and the like — each through its own command line:

```bash
duet vsix update
```

Reload the open editor windows afterwards. The build keeps the extension's current version; the VSIX stays in `packages/extension/dist/`.

### 4. First run

Launch Duet Host. On the first run it opens a four-step wizard:

1. **Paths.** Choose `DuetData` (local state, backend, logs), `DuetConfig` (settings; put it on a synced drive if you want several machines to share them), and a name for this machine. Host writes a pointer to these at `~/.org.ve68.duet`.
2. **Backend.** Host runs `duet backend deploy`: the command copies the backend into `DuetData/backend`, creates the virtual environment, and starts the server.
3. **Projects.** Add the root folders of your projects. The first one becomes the meta-project, the operating layer over the others.
4. **AI clients.** Host detects installed clients and offers to configure each one.

Then open VS Code. The extension reads the pointer file, finds the running backend, and shows your projects in the Duet view.

## Developing

```bash
npm ci
npm run dev:host      # Host with hot reload
npm run verify        # typecheck, lint, and tests for every package
```

For the extension, open the repository in VS Code and press F5. After changing the backend, `duet backend deploy` puts it into service; `uv run pytest` runs the command's own tests. The build and release sequence, including the rule that a release runs before the commit it belongs to, is in [`spec/PRODUCT.md`](spec/PRODUCT.md), *Pre-commit Verification*.
