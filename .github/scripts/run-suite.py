#!/usr/bin/env python3
"""Run the Python suite, and fail when a test skips for a reason not allowed.

Usage: run-suite.py [-s DIR] [-t DIR] [-p PATTERN] [--allow-skip REGEX]...

A test that lacks a prerequisite skips itself. On a developer's machine that
is the right answer; in CI it hides that the test never runs. Each
--allow-skip is a regular expression searched for in a skip's reason, and
names a skip this run accepts. Any other skip fails the run, so a workflow
either installs the prerequisite or allows the skip where a reader sees it.

  -s DIR      the package holding the tests (default: tests)
  -t DIR      the directory that package is imported from, so that a test file
              imports what the tests share as `tests.<module>` (default: .)
  -p PATTERN  the test files to load (default: test*.py)

Exit status: 0 passed, 1 a failure, an error or a skip not allowed, 64 usage.
"""
import argparse
import collections
import re
import sys
import unittest


class Usage(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print(f'run-suite: {message}', file=sys.stderr)
        sys.exit(64)


def skip_pattern(text):
    try:
        return re.compile(text)
    except re.error as e:
        raise argparse.ArgumentTypeError(f"'{text}' is not a regular expression: {e}") from None


def allowed(reason, patterns):
    for pattern in patterns:
        if pattern.search(reason):
            return True
    return False


def main(argv):
    parser = Usage(prog='run-suite.py', add_help=False)
    parser.add_argument('-s', dest='start', default='tests')
    parser.add_argument('-t', dest='top', default='.')
    parser.add_argument('-p', dest='pattern', default='test*.py')
    parser.add_argument('--allow-skip', dest='allow', action='append', default=[], type=skip_pattern)
    options = parser.parse_args(argv[1:])

    suite = unittest.defaultTestLoader.discover(options.start, pattern=options.pattern, top_level_dir=options.top)
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)

    reasons = collections.Counter(reason for _, reason in result.skipped)
    refused = []
    for reason in sorted(reasons):
        if allowed(reason, options.allow):
            verdict = 'allowed'
        else:
            verdict = 'not allowed'
            refused.append(reason)
        print(f'run-suite: {reasons[reason]} skipped, {verdict}: {reason}', file=sys.stderr)

    if not result.wasSuccessful():
        return 1
    if result.testsRun == 0:
        print(f'run-suite: {options.start} holds no test matching {options.pattern}', file=sys.stderr)
        return 1
    if refused:
        print('run-suite: install what those tests need, or allow each skip with --allow-skip', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
