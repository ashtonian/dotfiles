#!/usr/bin/env python3
"""Lint every tracked script with the linter for its interpreter.

Usage: lint.py [shell|zsh|python|workflows]...

  shell      shellcheck over the sh and bash scripts
  zsh        zsh -n over the zsh scripts
  python     ruff check over the Python scripts
  workflows  actionlint over .github/workflows

With no argument it runs all four. The files are what `git ls-files` lists in
the current directory, so a new script is linted without joining a list. A
file's first line names its interpreter; a file without one goes by its
extension. Go is linted by golangci-lint.

The linters come from PATH at the versions install-linters.sh pins. ruff.toml
names the oldest Python the scripts run on and the width they are written to.
There is no list of accepted findings: fix what a linter reports, or silence
the one line with the linter's own directive and say why.

Exit status: 0 clean, 1 findings, 64 usage, 69 a linter is not installed or
this is not a git checkout.
"""
import os
import subprocess
import sys

KINDS = ('shell', 'zsh', 'python', 'workflows')

INTERPRETER_KINDS = {
    'sh': 'shell',
    'bash': 'shell',
    'zsh': 'zsh',
    'python': 'python',
    'python3': 'python',
    # `uv run --script`: a Python script that declares its own dependencies.
    'uv': 'python',
}

EXTENSION_KINDS = {
    '.sh': 'shell',
    '.bash': 'shell',
    '.zsh': 'zsh',
    '.py': 'python',
}

WORKFLOWS = '.github/workflows/'

# Each linter's whole run. The slowest, shellcheck, takes seconds.
LINTER_TIMEOUT = 600


class Unavailable(Exception):
    """A linter or the checkout it needs is missing."""


def interpreter(first_line):
    """The program a `#!` line runs, without its directory or `env`."""
    words = first_line[2:].split()
    if not words:
        return ''
    name = os.path.basename(words[0])
    if name != 'env':
        return name
    for word in words[1:]:
        if word.startswith('-') or '=' in word:
            continue
        return os.path.basename(word)
    return ''


def kind_of(path):
    """Which linter reads `path`, or None for a file none of them does."""
    if path.startswith(WORKFLOWS) and path.endswith(('.yml', '.yaml')):
        return 'workflows'
    with open(path, 'rb') as f:
        first_line = f.readline(256).decode('utf-8', 'replace')
    if first_line.startswith('#!'):
        return INTERPRETER_KINDS.get(interpreter(first_line))
    extension = os.path.splitext(path)[1]
    return EXTENSION_KINDS.get(extension)


def tracked_files():
    listing = subprocess.run(
        ['git', 'ls-files', '-z'], capture_output=True, timeout=60, check=False)
    if listing.returncode != 0:
        reason = listing.stderr.decode('utf-8', 'replace').strip()
        raise Unavailable(f'git ls-files: {reason}')
    names = listing.stdout.decode('utf-8', 'surrogateescape').split('\0')
    return [name for name in names if name]


def files_by_kind():
    found = {kind: [] for kind in KINDS}
    for path in tracked_files():
        # A link is linted as the file it names, and a file deleted from the
        # working tree but not yet from the index is nobody's to lint.
        if os.path.islink(path) or not os.path.isfile(path):
            continue
        kind = kind_of(path)
        if kind is not None:
            found[kind].append(path)
    return found


def run(command):
    """Whether `command` passed; its findings go straight to the terminal."""
    try:
        finished = subprocess.run(command, timeout=LINTER_TIMEOUT, check=False)
    except FileNotFoundError:
        raise Unavailable(f'{command[0]} is not installed; see install-linters.sh') from None
    except subprocess.TimeoutExpired:
        print(f'lint: {command[0]} did not finish within {LINTER_TIMEOUT}s', file=sys.stderr)
        return False
    return finished.returncode == 0


def lint_shell(paths):
    # -x follows `source` lines to files named on the command line or in a
    # `# shellcheck source=` directive, read from the repository root.
    return run(['shellcheck', '-x', '--source-path=.', *paths])


def lint_zsh(paths):
    clean = True
    for path in paths:
        if not run(['zsh', '-n', path]):
            clean = False
    return clean


def lint_python(paths):
    return run(['ruff', 'check', '--no-cache', '--quiet', *paths])


def lint_workflows(paths):
    return run(['actionlint', *paths])


LINTERS = {
    'shell': lint_shell,
    'zsh': lint_zsh,
    'python': lint_python,
    'workflows': lint_workflows,
}


def main(argv):
    wanted = argv[1:]
    if not wanted:
        wanted = list(KINDS)
    for kind in wanted:
        if kind not in KINDS:
            print(f"lint: unknown kind '{kind}'; the kinds are {', '.join(KINDS)}", file=sys.stderr)
            return 64

    try:
        found = files_by_kind()
        failed = []
        for kind in KINDS:
            if kind not in wanted:
                continue
            paths = found[kind]
            if not paths:
                print(f'lint: {kind}: no files')
                continue
            if LINTERS[kind](paths):
                noun = 'file' if len(paths) == 1 else 'files'
                print(f'lint: {kind}: {len(paths)} {noun} clean')
            else:
                failed.append(kind)
    except Unavailable as e:
        print(f'lint: {e}', file=sys.stderr)
        return 69

    if failed:
        print(f"lint: findings in: {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
