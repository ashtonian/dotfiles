"""The guides, where they repeat a fact the code states."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / 'README.md'
STRUCTURE = ROOT / 'STRUCTURE.md'
ENGINE = ROOT / 'cmd/dotfiles/main.go'


class Docs(unittest.TestCase):
    def test_the_profiles_table_lists_the_profiles_the_repository_has(self):
        section = README.read_text().split('\n### Profiles and machines\n', 1)[1]
        table = section.lstrip('\n').split('\n\n', 1)[0]
        documented = re.findall(r'^\| `([\w.-]+)` \|', table, flags=re.MULTILINE)
        shipped = sorted(profile.stem for profile in (ROOT / 'profiles').glob('*.toml'))
        self.assertTrue(shipped, 'profiles/ holds no profile')
        self.assertEqual(sorted(documented), shipped)

    def test_the_documented_commands_are_the_ones_the_engine_takes(self):
        engine = ENGINE.read_text()
        usage = re.search(r'^const usage = "usage: dotfiles ([a-z|]+) \[flags\]"$', engine, flags=re.MULTILINE)
        self.assertIsNotNone(usage, f'{ENGINE} has no usage line')
        commands = usage.group(1).split('|')
        with self.subTest(where='the command doc comment'):
            self.assertEqual(sorted(set(re.findall(r'^//\tdotfiles ([a-z]+)\b', engine, flags=re.MULTILINE))),
                             sorted(commands))
        with self.subTest(where='STRUCTURE.md'):
            listed = re.search(r'^├── cmd/dotfiles/ +# Engine command: (.+)$', STRUCTURE.read_text(), flags=re.MULTILINE)
            self.assertIsNotNone(listed, 'STRUCTURE.md does not list the engine commands')
            self.assertEqual(listed.group(1).split(', '), commands)

    def test_no_guide_repeats_the_go_release_the_weekly_update_moves(self):
        """The pin file is the one place it is written: the canary's update
        changes it there, and a copy in prose is wrong from that commit on."""
        guides = [README, STRUCTURE, *sorted((ROOT / 'docs').glob('*.md'))]
        for guide in guides:
            with self.subTest(guide=guide.name):
                self.assertNotRegex(guide.read_text(), r'go = "\d+\.\d+\.\d+"')


if __name__ == '__main__':
    unittest.main()
