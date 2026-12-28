"""Build Duet Host from the clone this command runs from and put it in place of the installed one.

The build uses the clone's own dependencies and its current version: a release,
which raises the version, stays `npm run release`. The running Host is asked to
quit before its files are replaced and is started again afterwards. The backend
doesn't depend on Host and keeps running throughout.

Where Host lives: `/Applications/Duet.app` on macOS; on Windows, where its
per-user installer puts it, by running that installer silently; on Linux,
`~/Applications/Duet.AppImage`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

Say = Callable[[str], None]

QUIT_BUDGET_S = 30.0
POLL_S = 0.3


class HostError(Exception):
    """A step failed. The message says what happened and what to do."""


def clone_host() -> Path:
    """`packages/host` of the clone this command was installed from."""
    return Path(__file__).resolve().parents[2] / "packages" / "host"


def update(say: Say, host: Path | None = None) -> dict:
    """Build Host from `host` (the clone's by default), install it, and start it."""
    host = host or clone_host()
    manifest = host / "package.json"
    if not manifest.is_file():
        raise HostError(f"{host} is not Duet Host's source: this `duet` was installed without its clone.")
    version = json.loads(manifest.read_text(encoding="utf-8"))["version"]
    npm = shutil.which("npm")
    if npm is None:
        raise HostError("npm is not on PATH: building Host needs Node.js and npm.")
    repo = host.parents[1]
    if not (repo / "node_modules").is_dir():
        say("Installing the clone's dependencies...")
        _run([npm, "ci", "--no-audit", "--no-fund"], repo, "install the clone's dependencies")
    say(f"Building Duet Host {version}...")
    if sys.platform == "darwin":
        _run([npm, "run", "build:mac", "--", "--dir", "--publish", "never"], host, "build Duet Host")
        built = _built_app(host / "dist")
        target = Path("/Applications/Duet.app")
        _quit(say, ["osascript", "-e", 'quit app "Duet"'], ["pgrep", "-x", "Duet"])
        say(f"Installing {target}...")
        replace_tree(built, target, copy=lambda src, dst: _run(["ditto", str(src), str(dst)], host, "copy Duet.app"))
        subprocess.run(["open", str(target)], check=False)
    elif sys.platform == "win32":
        _run([npm, "run", "build:win", "--", "--publish", "never"], host, "build Duet Host")
        installer = host / "dist" / f"Duet-{version}-setup.exe"
        if not installer.is_file():
            raise HostError(f"The build left no installer at {installer}.")
        # A tray app has no window to close: it is ended, which loses nothing now that the backend is apart.
        _quit(say, ["taskkill", "/IM", "Duet.exe", "/F"], ["tasklist", "/FI", "IMAGENAME eq Duet.exe", "/NH"],
              running=lambda out: "Duet.exe" in out)
        say("Installing Duet Host...")
        _run([str(installer), "/S"], host, "run the Duet Host installer")
        target = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Duet" / "Duet.exe"
        if target.is_file():
            subprocess.Popen([str(target)], close_fds=True, creationflags=subprocess.DETACHED_PROCESS)
    else:
        _run([npm, "run", "build:linux", "--", "AppImage", "--publish", "never"], host, "build Duet Host")
        built = host / "dist" / f"Duet-{version}.AppImage"
        if not built.is_file():
            raise HostError(f"The build left no AppImage at {built}.")
        target = Path.home() / "Applications" / "Duet.AppImage"
        _quit(say, ["pkill", "-f", str(target)], ["pgrep", "-f", str(target)])
        say(f"Installing {target}...")
        target.parent.mkdir(parents=True, exist_ok=True)
        replace_tree(built, target, copy=lambda src, dst: shutil.copy2(src, dst))
        target.chmod(0o755)
        subprocess.Popen([str(target)], close_fds=True, start_new_session=True)
    say(f"Duet Host {version} is installed and started.")
    return {"version": version, "path": str(target)}


def replace_tree(source: Path, target: Path, copy: Callable[[Path, Path], None]) -> None:
    """Copy `source` beside `target`, then swap it in; the previous one is put back if the swap fails."""
    fresh, old = target.with_name(target.name + ".new"), target.with_name(target.name + ".old")
    for leftover in (fresh, old):
        _remove(leftover)
    copy(source, fresh)
    if target.exists():
        target.rename(old)
    try:
        fresh.rename(target)
    except OSError:
        if old.exists():
            old.rename(target)
        raise
    _remove(old)


def _built_app(dist: Path) -> Path:
    """The `Duet.app` an unpacked macOS build leaves: `dist/mac-arm64/` or `dist/mac/`."""
    apps = sorted(dist.glob("mac*/Duet.app"), key=lambda path: path.stat().st_mtime, reverse=True)
    if not apps:
        raise HostError(f"The build left no Duet.app in {dist}.")
    return apps[0]


def _quit(say: Say, quit_command: list[str], check_command: list[str],
          running: Callable[[str], bool] = lambda out: bool(out.strip())) -> None:
    """Ask the running Host to quit and wait until it has; nothing to do when it doesn't run."""
    def is_running() -> bool:
        result = subprocess.run(check_command, capture_output=True, text=True)
        return result.returncode == 0 and running(result.stdout)

    if not is_running():
        return
    say("Quitting the running Duet Host...")
    subprocess.run(quit_command, capture_output=True, text=True)
    deadline = time.monotonic() + QUIT_BUDGET_S
    while time.monotonic() < deadline:
        if not is_running():
            return
        time.sleep(POLL_S)
    raise HostError(f"Duet Host did not quit within {QUIT_BUDGET_S:.0f} s. Quit it and run `duet host update` again.")


def _run(command: list[str], cwd: Path, what: str) -> None:
    result = subprocess.run(command, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()[-30:]
        raise HostError(f"Couldn't {what} (code {result.returncode}).\n" + "\n".join(detail))


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    elif path.exists() or path.is_symlink():
        path.unlink()
