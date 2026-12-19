"""Keeps the Claude Code plugins in ../plugins.json at its commit, versions and
options.

Run by hooks/check and hooks/apply. dracula-stream comes last there: Claude Code
turns it off while prismantis, which it depends on, is missing.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PIN = json.loads((Path(__file__).resolve().parent.parent / "plugins.json").read_text())
MARKETPLACE = PIN["marketplace"]
SOURCE = PIN["source"]
PLUGINS = {f"{name}@{MARKETPLACE}": plugin for name, plugin in PIN["plugins"].items()}
SETTINGS = Path.home() / ".claude/settings.json"
# The download included.
TIMEOUT_SECONDS = 120


def find_claude():
    # apply may run from launchd, whose PATH lacks the installer's folder.
    path = os.pathsep.join([os.environ.get("PATH", ""), str(Path.home() / ".local/bin")])
    return shutil.which("claude", path=path)


def run(claude, *args):
    # The feature is for ~/.claude, whatever folder this shell's sessions use.
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CONFIG_DIR"}
    command = [claude, "plugin", *args]
    result = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                            text=True, timeout=TIMEOUT_SECONDS)
    if result.returncode != 0:
        output = (result.stderr.strip() or result.stdout.strip())[-500:]
        raise RuntimeError(f"claude {' '.join(command[1:3])}: exit {result.returncode}: {output}")
    return result.stdout


def read_settings():
    if not SETTINGS.exists():
        return {}
    return json.loads(SETTINGS.read_text())


def write_settings(settings):
    target = SETTINGS.resolve()
    with tempfile.NamedTemporaryFile("w", dir=target.parent, prefix=".settings-", delete=False) as file:
        file.write(json.dumps(settings, indent=2, ensure_ascii=False) + "\n")
    shutil.copymode(target, file.name)
    os.replace(file.name, target)


def find_installed(claude):
    listed = json.loads(run(claude, "list", "--json"))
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
    run(claude, "marketplace", "add", f"{SOURCE['repo']}#{SOURCE['ref']}")


def apply(claude):
    register_marketplace(claude)
    for plugin_id, pin in PLUGINS.items():
        plugin = find_installed(claude).get(plugin_id)
        if plugin is not None and plugin["version"] != pin["version"]:
            run(claude, "update", plugin_id)
        if plugin is not None and not plugin["enabled"]:
            run(claude, "enable", plugin_id)
        if plugin is None or changed_options(read_settings(), plugin_id):
            config = []
            for name, value in pin["options"].items():
                text = value if isinstance(value, str) else json.dumps(value)
                config += ["--config", f"{name}={text}"]
            # On an installed plugin this only saves the options.
            run(claude, "install", plugin_id, *config)


def main():
    claude = find_claude()
    if sys.argv[1] == "apply":
        if claude is not None:
            apply(claude)
        return
    if claude is None:
        state, detail = "ok", "Claude Code is not installed here"
    else:
        state, detail = check(claude)
    print(json.dumps({"state": state, "detail": detail}))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        sys.exit(f"agents.claude.theme: {error}")
