"""Can a command installed with `uv tool install` update itself while it is running?

On Windows a running .exe can't be overwritten, and `uv tool upgrade` copies a
fresh launcher over the old one. This probe installs a tiny stand-in command
from a local Git repository, publishes a new commit, and updates the command
in the ways Duet might. It talks to the real uv, needs the network for PyYAML,
and touches nothing outside its own temporary folder.

It reports what happened instead of passing or failing:

    python tests/probes/tool_update.py
"""

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

NAME = "probecli"
PYTHON = "3.13"
OLD_YAML, NEW_YAML = "6.0.2", "6.0.3"
EXE = ".exe" if os.name == "nt" else ""

MANIFEST = """\
[project]
name = "probecli"
version = "0.1.0"
requires-python = ">=3.10"
dependencies = [{dependency}]

[project.scripts]
probecli = "probecli:main"

[build-system]
requires = ["hatchling>=1.26"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/probecli"]
"""

PROGRAM = '''\
MARK = "{mark}"


def main():
    import os, shutil, subprocess, sys, time
    from importlib.metadata import version
    from pathlib import Path

    action = sys.argv[1]
    if action == "show":
        import yaml
        print(MARK, "yaml", yaml.__version__, "compiled", yaml.__with_libyaml__)
    elif action == "hold":
        # Another agent's `duet`, busy: its launcher runs and its compiled module is loaded.
        import yaml
        ready, release = Path(sys.argv[2]), Path(sys.argv[3])
        ready.write_text(str(yaml.__with_libyaml__))
        while not release.exists():
            time.sleep(0.1)
        print("held by", MARK)
    else:
        if "yaml" in action:
            import yaml
        if action.startswith("aside"):
            launcher = Path(os.environ["UV_TOOL_BIN_DIR"]) / "{exe}"
            aside = launcher.with_name("probecli.old{suffix}")
            launcher.rename(aside)
            shutil.copy2(aside, launcher)
        if "libraries" in action:
            # The same move for every compiled module, loaded or not.
            site = Path(yaml.__file__).parents[1]
            for library in [path for end in ("pyd", "dll", "so") for path in site.rglob("*." + end)]:
                moved = library.with_name(library.name + ".old")
                library.rename(moved)
                shutil.copy2(moved, library)
        sys.exit(subprocess.run(["uv", "tool", "upgrade", "probecli"]).returncode)
'''


class Sandbox:
    """One stand-in command with its own tool folder and its own 'GitHub'."""

    def __init__(self, root: Path):
        self.repo, self.bin, self.root = root / "repo", root / "bin", root
        self.env = {**os.environ, "UV_TOOL_DIR": str(root / "tools"), "UV_TOOL_BIN_DIR": str(self.bin),
                    "UV_NO_PROGRESS": "1", "NO_COLOR": "1", "PYTHONUTF8": "1"}
        (self.repo / "src" / NAME).mkdir(parents=True)
        self.git("init", "-q", "-b", "stable")
        self.publish("one", f'"PyYAML=={OLD_YAML}"')
        done = self.run("uv", "tool", "install", "--python", PYTHON, f"git+{self.repo.as_uri()}@stable")
        if done.returncode:
            raise SystemExit(f"The stand-in did not install:\n{done.stderr}")

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-c", "user.name=probe", "-c", "user.email=probe@example.com",
                        "-c", "core.autocrlf=false", *args], cwd=self.repo, check=True)

    def publish(self, mark: str, dependency: str) -> None:
        (self.repo / "pyproject.toml").write_text(MANIFEST.format(dependency=dependency), encoding="utf-8")
        program = PROGRAM.replace("{mark}", mark).replace("{exe}", NAME + EXE).replace("{suffix}", EXE)
        (self.repo / "src" / NAME / "__init__.py").write_text(program, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", mark)

    def run(self, *command: str) -> subprocess.CompletedProcess:
        return subprocess.run(command, env=self.env, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=300)

    def call(self, *args: str) -> subprocess.CompletedProcess | None:
        launcher = self.bin / (NAME + EXE)
        return self.run(str(launcher), *args) if launcher.exists() else None

    def state(self) -> dict:
        shown = self.call("show")
        return {"bin": sorted(path.name for path in self.bin.iterdir()),
                "show": "no launcher" if shown is None else shown.stdout.strip() or last_lines(shown.stderr)}


def last_lines(text: str, count: int = 6) -> str:
    return "\n".join(text.strip().splitlines()[-count:])


def scenario(title: str, update: str, *, holders: int = 0, dependency: str = f'"PyYAML=={OLD_YAML}"') -> dict:
    root = Path(tempfile.mkdtemp(prefix="tool-update-"))
    box = Sandbox(root)
    before = box.state()
    box.publish("two", dependency)

    release, running = root / "release", []
    for number in range(holders):
        ready = root / f"ready-{number}"
        running.append(subprocess.Popen([str(box.bin / (NAME + EXE)), "hold", str(ready), str(release)], env=box.env,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True))
        deadline = time.monotonic() + 60
        while not ready.exists():
            if time.monotonic() > deadline:
                raise SystemExit("The busy copy did not start.")
            time.sleep(0.1)

    done = box.run("uv", "tool", "upgrade", NAME) if update == "outside" else box.call(update)
    after = box.state()
    release.touch()
    held = [process.communicate(timeout=60)[0].strip()[-200:] for process in running]

    # Does the ordinary command heal whatever the update left behind?
    again = box.run("uv", "tool", "upgrade", NAME)
    healed = box.state()
    result = {"scenario": title, "update_exit": done.returncode, "update_said": last_lines(done.stderr),
              "before": before, "after": after, "busy_copies_ended_with": held,
              "repeat_exit": again.returncode, "repeat_said": last_lines(again.stderr, 3), "after_repeat": healed}
    shutil.rmtree(root, ignore_errors=True)
    return result


def main() -> None:
    uv = subprocess.run(["uv", "--version"], capture_output=True, text=True, check=True).stdout.strip()
    print(f"{platform.platform()} | {uv} | Python {PYTHON} for the stand-in\n", flush=True)
    newer, missing = f'"PyYAML=={NEW_YAML}"', '"no-such-package-duet-probe>=9"'
    for title, update, options in [
        ("1. uv upgrades it, nothing is running", "outside", {}),
        ("2. it calls uv itself", "plain", {}),
        ("3. it moves its launcher aside, then calls uv", "aside", {}),
        ("4. uv upgrades it while two copies are busy", "outside", {"holders": 2}),
        ("5. it moves its launcher aside while two copies are busy", "aside", {"holders": 2}),
        ("6. like 3, and the new version can't be installed", "aside", {"dependency": missing}),
        ("7. like 3, and a compiled dependency changes", "aside", {"dependency": newer}),
        ("8. like 7, and the updater has that dependency loaded", "aside-yaml", {"dependency": newer}),
        ("9. like 7, and a busy copy has it loaded", "aside", {"dependency": newer, "holders": 1}),
        ("10. it moves its launcher and compiled modules aside; it and two busy copies have them loaded",
         "aside-yaml-libraries", {"dependency": newer, "holders": 2}),
        ("11. like 10, and the new version can't be installed",
         "aside-yaml-libraries", {"dependency": missing, "holders": 2}),
    ]:
        print(json.dumps(scenario(title, update, **options), indent=2, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    sys.exit(main())
