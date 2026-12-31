# Duet skill-modules

Load a module's file map or run one of its scripts directly from its installed bundle source:

  duet module load architect:helpers
  duet module run genesis:instruction-craft make_portrait.py -- input.png Agent.portrait.png
  duet module list

`duet module load <bundle>:<module>` prints the module folder, its entry file (`main.md` or `SKILL.md`) with byte and line counts, any `references/` and supporting files, and its runnable commands. Read the whole entry file in order before acting on it; open `references/` when the entry file directs you there.

`duet module run <bundle>:<module> <script> [-- args...]` expands `@addresses` and `--option=@address` arguments (including output files that do not exist yet; use `@@` for a literal leading `@`) to local absolute paths before starting the script:

- **Python (`scripts/<name>.py`)** — must declare a PEP 723 `# /// script` block (pinning direct dependencies with `==`) or an `if __name__ == "__main__":` guard. Runs via `uv run --no-project --script` with `PYTHONDONTWRITEBYTECODE=1` and the module folder on `PYTHONPATH`.
- **TypeScript (`scripts/<name>.ts`)** — its first line must declare permissions: `// deno run --allow-... <name>.ts [usage]`. Runs via `deno run --no-prompt --no-config` with exact versioned imports (`npm:pkg@1.2.3`, `jsr:@std/pkg@1.0.0`).
- **Godot (`scripts/<folder>/project.godot`)** — runs via `godot --path <folder> -- [args...]`. Keep Godot module projects pure text without generating a `.godot/` import cache in synced folders.

Never write runtime outputs into the module's own folder: every session reads that source directory directly.
