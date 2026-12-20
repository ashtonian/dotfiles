"""Keeps the Claude Code plugins in ../plugins.json at its commit, versions and
options.

Run by hooks/check and hooks/apply. dracula-stream comes last there: Claude Code
turns it off while prismantis, which it depends on, is missing.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PIN = json.loads((Path(__file__).resolve().parent.parent / "plugins.json").read_text())
MARKETPLACE = PIN["marketplace"]
SOURCE = PIN["source"]
PLUGINS = {f"{name}@{MARKETPLACE}": plugin for name, plugin in PIN["plugins"].items()}
SETTINGS = Path.home() / ".claude/settings.json"
# Each run, downloads included, ends before the engine's timeout for it in
# ../feature.toml ([check] 1m, [hooks] 5m). The engine kills only this process,
# so a claude that hangs has to be stopped here, or it outlives the run.
BUDGET_SECONDS = {"check": 45, "apply": 270}


def find_claude():
    # apply may run from launchd, whose PATH lacks the installer's folder.
    path = os.pathsep.join([os.environ.get("PATH", ""), str(Path.home() / ".local/bin")])
    return shutil.which("claude", path=path)


class Claude:
    """`claude plugin`, within what is left of the run's budget."""

    def __init__(self, path, budget_seconds):
        self.path = path
        self.budget_seconds = budget_seconds
        self.deadline = time.monotonic() + budget_seconds
        # The feature is for ~/.claude, whatever folder this shell's sessions use.
        self.env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CONFIG_DIR"}

    def plugin(self, *args):
        name = f"claude plugin {args[0]}"
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(f"{name}: not started, the run's {self.budget_seconds}s are spent")
        # A session of its own, so stopping it also stops what it started, such as git.
        with subprocess.Popen([self.path, "plugin", *args], env=self.env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              start_new_session=True) as process:
            try:
                stdout, stderr = process.communicate(timeout=remaining)
            except subprocess.TimeoutExpired:
                stop(process)
                raise RuntimeError(f"{name}: no answer within the run's {self.budget_seconds}s") from None
            except BaseException:
                # A terminal's Ctrl-C reaches this process, not claude's session.
                stop(process)
                raise
        if process.returncode != 0:
            output = (stderr.strip() or stdout.strip())[-500:]
            raise RuntimeError(f"{name}: exit {process.returncode}: {output}")
        return stdout


def stop(process):
    """Kill process and the process group it leads."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def read_settings():
    if not SETTINGS.exists():
        return {}
    text = SETTINGS.read_text()
    try:
        settings = json.loads(text)
    except ValueError as error:
        raise ValueError(f"reading {SETTINGS}: {error}") from None
    return settings


def write_settings(settings):
    target = SETTINGS.resolve()
    with tempfile.NamedTemporaryFile("w", dir=target.parent, prefix=".settings-", delete=False) as file:
        file.write(json.dumps(settings, indent=2, ensure_ascii=False) + "\n")
    shutil.copymode(target, file.name)
    os.replace(file.name, target)


def find_installed(claude):
    output = claude.plugin("list", "--json")
    try:
        listed = json.loads(output)
    except ValueError as error:
        raise ValueError(f"claude plugin list --json printed no JSON list: {error}") from None
    return {plugin["id"]: plugin for plugin in listed if plugin.get("scope") == "user"}


def registered_source(settings):
    return settings.get("extraKnownMarketplaces", {}).get(MARKETPLACE, {}).get("source")


def changed_options(settings, plugin_id):
    current = settings.get("pluginConfigs", {}).get(plugin_id, {}).get("options", {})
    return sorted(name for name, value in PLUGINS[plugin_id]["options"].items() if current.get(name) != value)


def check(claude):
    installed = find_installed(claude)
    settings = read_settings()
    for plugin_id, pin in PLUGINS.items():
        plugin = installed.get(plugin_id)
        if plugin is None:
            return "missing", f"{plugin_id} is not installed"
        if plugin["version"] != pin["version"]:
            return "drift", f"{plugin_id} is {plugin['version']}, not {pin['version']}"
        if not plugin["enabled"]:
            return "drift", f"{plugin_id} is disabled"
        changed = changed_options(settings, plugin_id)
        if changed:
            return "drift", f"{plugin_id} options differ: {', '.join(changed)}"
    if registered_source(settings) != SOURCE:
        return "drift", f"{MARKETPLACE} does not come from {SOURCE['repo']} at {SOURCE['ref'][:7]}"
    return "ok", ", ".join(f"{name} {plugin['version']}" for name, plugin in PIN["plugins"].items())


def register_marketplace(claude):
    settings = read_settings()
    current = registered_source(settings)
    if current == SOURCE:
        return
    if current is not None:
        # `marketplace add` refuses a source other than the saved one, and
        # `marketplace remove` would take the plugins and their options with it.
        settings["extraKnownMarketplaces"][MARKETPLACE]["source"] = SOURCE
        write_settings(settings)
    claude.plugin("marketplace", "add", f"{SOURCE['repo']}#{SOURCE['ref']}")


def apply(claude):
    register_marketplace(claude)
    for plugin_id, pin in PLUGINS.items():
        plugin = find_installed(claude).get(plugin_id)
        if plugin is not None and plugin["version"] != pin["version"]:
            claude.plugin("update", plugin_id)
        if plugin is not None and not plugin["enabled"]:
            claude.plugin("enable", plugin_id)
        if plugin is None or changed_options(read_settings(), plugin_id):
            config = []
            for name, value in pin["options"].items():
                text = value if isinstance(value, str) else json.dumps(value)
                config += ["--config", f"{name}={text}"]
            # On an installed plugin this only saves the options.
            claude.plugin("install", plugin_id, *config)


def main():
    mode = sys.argv[1]
    path = find_claude()
    if mode == "apply":
        if path is not None:
            apply(Claude(path, BUDGET_SECONDS[mode]))
        return
    if path is None:
        state, detail = "ok", "Claude Code is not installed here"
    else:
        try:
            state, detail = check(Claude(path, BUDGET_SECONDS[mode]))
        except FAILURES as error:
            # A check reports its own failure and exits 0, so the engine shows
            # the reason (docs/MACHINE-FEATURES.md, Hooks and checks).
            state, detail = "error", str(error)
    print(json.dumps({"state": state, "detail": detail}))


# What a failing claude, an unreadable settings.json or claude's output raise.
FAILURES = (OSError, ValueError, RuntimeError)

if __name__ == "__main__":
    try:
        main()
    except FAILURES as error:
        sys.exit(f"agents.claude.theme: {error}")
