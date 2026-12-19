"""Keeps the prismantis plugin, which dracula-stream hands tables, charts and
diagrams to, at the release and the options in ../prismantis.

Run by hooks/check and hooks/apply. Claude Code turns dracula-stream off while
the plugin it depends on is missing.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent / "prismantis"
MARKETPLACE = json.loads((SOURCE / ".claude-plugin/marketplace.json").read_text())
PLUGIN = MARKETPLACE["plugins"][0]
PLUGIN_ID = f"{PLUGIN['name']}@{MARKETPLACE['name']}"
OPTIONS = json.loads((SOURCE / "options.json").read_text())
SETTINGS = Path.home() / ".claude/settings.json"
# The download included.
TIMEOUT_SECONDS = 120


def find_claude():
    # apply may run from launchd, whose PATH lacks the installer's folder.
    path = os.pathsep.join([os.environ.get("PATH", ""), str(Path.home() / ".local/bin")])
    return shutil.which("claude", path=path)


def run(claude, *args):
    # The mod is copied to ~/.claude, whatever folder this shell's sessions use.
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


def find_installed(claude):
    for plugin in json.loads(run(claude, "list", "--json")):
        if plugin["id"] == PLUGIN_ID and plugin["scope"] == "user":
            return plugin
    return None


def is_registered(settings):
    marketplace = settings.get("extraKnownMarketplaces", {}).get(MARKETPLACE["name"], {})
    return marketplace.get("source", {}).get("path") == str(SOURCE)


def changed_options(settings):
    current = settings.get("pluginConfigs", {}).get(PLUGIN_ID, {}).get("options", {})
    return {name: value for name, value in OPTIONS.items() if current.get(name) != value}


def check(claude):
    installed = find_installed(claude)
    if installed is None:
        return "missing", f"{PLUGIN_ID} is not installed, which keeps dracula-stream off"
    if installed["version"] != PLUGIN["version"]:
        return "drift", f"{PLUGIN_ID} is {installed['version']}, not {PLUGIN['version']}"
    if not installed["enabled"]:
        return "drift", f"{PLUGIN_ID} is disabled, which keeps dracula-stream off"
    settings = read_settings()
    if not is_registered(settings):
        return "drift", f"{PLUGIN_ID} does not come from {SOURCE}"
    changed = changed_options(settings)
    if changed:
        return "drift", f"{PLUGIN_ID} options differ: {', '.join(sorted(changed))}"
    return "ok", f"{PLUGIN_ID} {PLUGIN['version']}"


def apply(claude):
    if not is_registered(read_settings()):
        run(claude, "marketplace", "add", str(SOURCE))
    installed = find_installed(claude)
    if installed is not None and installed["version"] != PLUGIN["version"]:
        run(claude, "update", PLUGIN_ID)
    if installed is not None and not installed["enabled"]:
        run(claude, "enable", PLUGIN_ID)
    config = []
    for name, value in OPTIONS.items():
        text = value if isinstance(value, str) else json.dumps(value)
        config += ["--config", f"{name}={text}"]
    # On an installed plugin this only saves the options.
    run(claude, "install", PLUGIN_ID, *config)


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
