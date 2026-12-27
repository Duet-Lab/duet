# Duet

Duet is a personal operating environment. You organize the things you care about in *projects* (`project folders`): each one is a folder of plain files that you own, carrying `context.json` and an `INDEX.md` (`folder-type: project`) that says what it is for, and keeping tickets — tasks, initiatives and routines — on its shelves. Live work happens in multi-root *workspaces* assembled around a ticket or a project window. AI agents get their working context from those project and ticket folders, not from chat history, so the same folders serve you and the agents you work with.

Duet is an organizational technology for indie creators, and its projects form a tree with several roots, not a flat list. The usual AI environments — Claude and ChatGPT projects, Cursor, Codex, Antigravity — keep a flat list of projects, which works while a person has up to five projects in their life. With fifty projects, each holding its own tickets — tasks, initiatives, routines, backlogs, ideas, drafts — a flat list no longer fits in anyone's head, and a tree holds a life far better. In Duet a session in a nested project reads the entry file of its root (and meta-project) as well as its own, and a desk (`ticket-code: inherit`) — a project folder with an environment of its own — works on the tickets of the business it serves and reads that business's entry file too. What the project folders mean to you — enterprises, businesses, divisions, desks — is your own vocabulary, mapped onto `project folders` without locking the platform to one hierarchy.

Duet is built for one person's daily use and developed in the open. It is not a product yet.

## Status: pre-alpha

There are no promises here. The file formats, the MCP tools, the HTTP API, and the folder layout change between commits without migration or notice. There is no release schedule, no support, and no backward compatibility. The specs describe the current state, not a contract.

If you try it anyway, two things are worth knowing. Your own data stays in folders you choose, as Markdown and JSON, so removing Duet loses nothing of yours; Duet keeps its own state in a separate `DuetData` folder. And Duet Host writes into the configuration of AI clients it finds on the machine (Claude Code, Codex, Antigravity, Claude Desktop, and experimental Posit Assistant support in Positron): it registers its MCP server there and installs no global prompts. When you open a project window, Duet writes `GeneralPurpose` (an additive layer over the client's own coding instructions) with its skill-modules, and the project's standalone skills and MCP servers, into the project folder. An agent chosen for a BB thread is installed into an isolated environment under `DuetData/agents/` or `DuetData/workspaces/bb/`, with its skill-modules in `DuetData/modules/`. Read the Host spec before you let it do that on a machine you rely on.

## What is in the repository

A monorepo with three components. The `duet-core` prompt and the skills live in [duet-work](https://github.com/Duet-Lab/duet-work).

| Package | What it is | Spec |
|---------|------------|------|
| `packages/host` | Electron tray app. Runs the setup wizard, writes all configuration, deploys and runs the backend, configures AI clients. | [`packages/host/spec/COMPONENT.md`](packages/host/spec/COMPONENT.md) |
| `packages/backend` | Python HTTP API and MCP server. Scans project folders, keeps the registry, compiles instruction bundles, answers agents (`orientation`, `project_tree`, `resolve_paths`, tickets, `deploy_instructions`). | [`packages/backend/spec/COMPONENT.md`](packages/backend/spec/COMPONENT.md) |
| `packages/extension` | VS Code extension. Tree views over projects and tickets, project and ticket workspace windows, a thin client of the backend. | [`packages/extension/spec/COMPONENT.md`](packages/extension/spec/COMPONENT.md) |

Start with [`spec/PRODUCT.md`](spec/PRODUCT.md): the domain model, the file layout, and how the components talk to each other.

## Installing

This is how the author installs Duet. Nothing is signed, nothing is published to a store or marketplace, and every step may be out of date by the time you read it.

### Requirements

- macOS or Windows. Linux builds come out of CI but have not been used.
- Python 3.10 or newer, on `PATH` or anywhere you can point the wizard at. The backend runs in a virtual environment that Host creates.
- VS Code 1.104 or newer.
- `git`, if any of your projects declares repositories: the backend clones them with the system git.
- Node.js 22 and npm, only to build the VS Code extension.

### 1. Duet Host

There are no GitHub Releases. Every push to `main` that touches `packages/host` runs the [Build Duet Host](https://github.com/Duet-Lab/duet/actions/workflows/build-host.yml) workflow, and the installers are attached to the run as artifacts: `duet-host-mac` (`.dmg`), `duet-host-win` (`.exe`), `duet-host-linux` (`.AppImage`, `.deb`, `.snap`). Open the latest green run on `main`, scroll to *Artifacts*, download your platform. You need to be signed in to GitHub to download, and artifacts expire 90 days after the run.

The builds are unsigned, so the operating system will object.

macOS refuses to open the app. Copy `Duet.app` to `/Applications`, then clear the quarantine flag:

```bash
xattr -dr com.apple.quarantine /Applications/Duet.app
```

Windows SmartScreen shows "Windows protected your PC". Choose *More info*, then *Run anyway*.

### 2. VS Code extension

The extension is not published anywhere, and CI does not build it. Build it from the source you are installing Host from:

```bash
git clone https://github.com/Duet-Lab/duet.git
cd duet
npm install
cd packages/extension
npx vsce package --no-dependencies -o dist/duet.vsix
```

Then install it: in VS Code, open the Extensions view, choose *Install from VSIX...* from the `...` menu, and pick `dist/duet.vsix`. Or from a shell:

```bash
code --install-extension dist/duet.vsix
```

If you work with a coding agent, cloning the repository and asking the agent to run these steps is a fine way to do it.

### 3. First run

Launch Duet Host. On the first run it opens a five-step wizard:

1. **Paths.** Choose `DuetData` (local state, backend, logs), `DuetConfig` (settings; put it on a synced drive if you want several machines to share them), and a name for this machine. Host writes a pointer to these at `~/.org.ve68.duet`.
2. **Python.** Host looks for Python 3.10+ or takes the path you give.
3. **Backend.** Host copies the bundled backend into `DuetData/backend`, creates the virtual environment, and starts the server.
4. **Projects.** Add the root folders of your projects. The first one becomes the meta-project, the operating layer over the others.
5. **AI clients.** Host detects installed clients and offers to configure each one.

Then open VS Code. The extension reads the pointer file, finds the running backend, and shows your projects in the Duet view.

## Developing

```bash
npm install
npm run dev:host      # Host with hot reload
npm run verify        # typecheck, lint, and tests for every package
```

For the extension, open the repository in VS Code and press F5. The backend can be run by hand from `packages/backend` with `python server.py`; see its spec for the environment. The build and release sequence, including the rule that a release runs before the commit it belongs to, is in [`spec/PRODUCT.md`](spec/PRODUCT.md), *Pre-commit Verification*.
