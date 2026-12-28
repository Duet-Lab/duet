"""Build the VS Code extension from the clone this command runs from and install it into every local editor.

Every editor of the VS Code family on this computer gets the same VSIX through its
own command line (`--install-extension <vsix> --force`). The build keeps the
extension's current version: a release, which raises it, stays `npm run vsix`.
Open editor windows pick the new version up after a reload.

Editors are found two ways, and one editor found both ways counts once:

- application folders that carry a VS Code product (`.app` bundles on macOS,
  `Programs` folders on Windows) and the command line inside them;
- the commands of known editors on PATH (Linux, and editors installed without
  an application folder, such as VSCodium from Homebrew).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

Say = Callable[[str], None]

# Commands of VS Code-family editors that may stand on PATH.
KNOWN_COMMANDS = ("code", "code-insiders", "codium", "cursor", "windsurf", "positron", "antigravity", "antigravity-ide")
# Programs in an editor's `bin/` that are not its command line.
NOT_EDITOR_COMMANDS = ("code-tunnel", "copilot-shim")


class VsixError(Exception):
    """A step failed. The message says what happened and what to do."""


@dataclass(frozen=True)
class Editor:
    name: str
    command: Path


def clone_extension() -> Path:
    """`packages/extension` of the clone this command was installed from."""
    return Path(__file__).resolve().parents[2] / "packages" / "extension"


def update(say: Say, extension: Path | None = None) -> dict:
    """Build the extension and install it into every local editor; fails if any install fails."""
    extension = extension or clone_extension()
    manifest = extension / "package.json"
    if not manifest.is_file():
        raise VsixError(f"{extension} is not the extension's source: this `duet` was installed without its clone.")
    version = json.loads(manifest.read_text(encoding="utf-8"))["version"]
    editors = find_editors()
    if not editors:
        raise VsixError("No editor of the VS Code family was found on this computer.")
    npm = shutil.which("npm")
    if npm is None:
        raise VsixError("npm is not on PATH: building the extension needs Node.js and npm.")
    if not (extension.parents[1] / "node_modules").is_dir():
        say("Installing the clone's dependencies...")
        _run([npm, "ci", "--no-audit", "--no-fund"], extension.parents[1], "install the clone's dependencies")
    vsix = extension / "dist" / f"duet-{version}.vsix"
    say(f"Building the extension {version}...")
    _run([npm, "exec", "--", "vsce", "package", "--no-dependencies", "--skip-license", "-o", str(vsix)],
         extension, "build the extension")
    installed, failed = [], []
    for editor in editors:
        say(f"Installing into {editor.name}...")
        result = subprocess.run(_command(editor.command, "--install-extension", str(vsix), "--force"),
                                capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode == 0:
            installed.append(editor.name)
        else:
            reason = (result.stderr or result.stdout).strip().splitlines()[-1:] or [f"code {result.returncode}"]
            failed.append(f"{editor.name}: {reason[0]}")
    if failed:
        raise VsixError("The extension was not installed into every editor:\n" + "\n".join(failed)
                        + (f"\nInstalled into: {', '.join(installed)}." if installed else ""))
    say("Reload the open editor windows to start the new version.")
    return {"version": version, "vsix": str(vsix), "editors": installed}


def find_editors(applications: list[Path] | None = None, path: str | None = None) -> list[Editor]:
    """Every VS Code-family editor on this computer with the command that installs extensions."""
    found: dict[str, Editor] = {}
    for root in applications if applications is not None else _application_folders():
        for product in sorted(root.glob("*.app/Contents/Resources/app/product.json")) + \
                sorted(root.glob("*/resources/app/product.json")):
            editor = _editor_of(product)
            if editor:
                found.setdefault(_identity(editor.command), editor)
    for name in KNOWN_COMMANDS:
        command = shutil.which(name, path=path)
        if command:
            editor = Editor(name, Path(command))
            found.setdefault(_identity(editor.command), editor)
    return sorted(found.values(), key=lambda editor: editor.name.lower())


def _application_folders() -> list[Path]:
    if sys.platform == "darwin":
        return [Path("/Applications"), Path.home() / "Applications"]
    if sys.platform == "win32":
        return [Path(os.environ[var]) / "Programs" if var == "LOCALAPPDATA" else Path(os.environ[var])
                for var in ("LOCALAPPDATA", "ProgramFiles") if var in os.environ]
    return []


def _editor_of(product: Path) -> Editor | None:
    """The editor whose `product.json` this is, with its command line from `bin/`, or None."""
    try:
        data = json.loads(product.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    bin_folder = product.parent / "bin"
    if not bin_folder.is_dir():
        return None
    commands = [entry for entry in sorted(bin_folder.iterdir())
                if entry.is_file() and entry.stem not in NOT_EDITOR_COMMANDS and not entry.stem.endswith("-tunnel")
                and (sys.platform != "win32" or entry.suffix.lower() == ".cmd")]
    if not commands:
        return None
    # An editor that keeps `code` beside its own command (Cursor) is called by its own.
    own = [command for command in commands if command.stem != "code"]
    name = data.get("nameLong") or data.get("nameShort") or product.parents[3].stem
    return Editor(str(name), (own or commands)[0])


def _identity(command: Path) -> str:
    """One editor reached by two paths — a PATH link and its bundle — is one editor."""
    real = Path(os.path.realpath(command))
    for parent in real.parents:
        if (parent / "product.json").is_file() or parent.suffix == ".app":
            return os.path.normcase(str(parent))
    return os.path.normcase(str(real))


def _command(command: Path, *args: str) -> list[str]:
    # A `.cmd` runs through the command interpreter on Windows.
    if sys.platform == "win32" and command.suffix.lower() == ".cmd":
        return ["cmd", "/c", str(command), *args]
    return [str(command), *args]


def _run(command: list[str], cwd: Path, what: str) -> None:
    result = subprocess.run(command, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()[-30:]
        raise VsixError(f"Couldn't {what} (code {result.returncode}).\n" + "\n".join(detail))
