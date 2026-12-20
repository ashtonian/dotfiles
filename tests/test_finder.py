import hashlib
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ZSH = ROOT / 'features/shell.zsh/home/.config/zsh/55-finder.zsh'


def load(name):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / 'bin' / name))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


desktop = load('configure-desktop')
tools = load('finder-tools')


class Finder(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "Mac's home #1"
        self.home.mkdir()
        self.enterContext(patch.object(desktop, 'HOME', self.home))

    def test_existing_projects_url_only(self):
        self.assertNotIn('NewWindowTarget', desktop.finder_preferences()['com.apple.finder'])
        folder = self.home / 'Projects'
        folder.mkdir()
        self.assertTrue(desktop.projects_folder().samefile(folder))
        with patch.object(desktop, 'run') as run:
            desktop.finder()
        calls = [c.args for c in run.call_args_list]
        self.assertIn(('defaults', 'write', 'com.apple.finder', 'NewWindowTargetPath',
                       '-string', desktop.projects_folder().as_uri() + '/'), calls)
        for key in ('WarnOnEmptyTrash', 'FinderSpawnTab', '_FXSortFoldersFirstOnDesktop'):
            self.assertIn(('defaults', 'write', 'com.apple.finder', key, '-bool', 'true'), calls)
        self.assertTrue(all(c[0] == 'defaults' for c in calls))
        for old in ('LSQuarantine', 'skip-verify', 'EmptyTrashSecurely', 'QLEnableTextSelection',
                    'BrowseAllInterfaces', 'PlistBuddy -c "Set :DesktopViewSettings'):
            self.assertNotIn(old, (ROOT / 'config.sh').read_text() + str(calls))

    def test_read_only_check_reports_drift(self):
        prefs = desktop.finder_preferences()
        prefs['com.apple.finder']['FXInfoPanesExpanded'] = {
            'General': True, 'OpenWith': True, 'Privileges': True}

        def export(cmd, verb, domain, target, **kwargs):
            self.assertEqual((cmd, verb, target), ('defaults', 'export', '-'))
            return subprocess.CompletedProcess([], 0, stdout=plistlib.dumps(prefs[domain]))
        with patch.object(desktop, 'run', side_effect=export):
            desktop.check_finder()
            prefs['com.apple.finder']['WarnOnEmptyTrash'] = False
            with self.assertRaisesRegex(RuntimeError, 'WarnOnEmptyTrash'):
                desktop.check_finder()

    def test_installer_preserves_custom_workflows_and_quotes_paths(self):
        tools.install(self.home)
        tools.install(self.home)
        contents = self.home / 'Developer Tools.workflow/Contents'
        info = plistlib.loads((contents / 'Info.plist').read_bytes())
        self.assertEqual(info['NSServices'][0]['NSSendFileTypes'], ['public.item'])
        path = contents / 'document.wflow'
        action = plistlib.loads(path.read_bytes())['actions'][0]['action']
        self.assertEqual(action['ActionParameters']['inputMethod'], 1)
        script = self.home / 'echo paths'
        script.write_text('#!/bin/sh\nprintf "%s" "$1"\n')
        script.chmod(0o700)
        doc = plistlib.loads(tools.workflow(script)['document.wflow'])
        command = doc['actions'][0]['action']['ActionParameters']['COMMAND_STRING']
        arg = "name with 'quotes', $HOME and spaces"
        self.assertEqual(subprocess.check_output(['/bin/sh', '-c', command, 'sh', arg], text=True), arg)
        path.write_bytes(b'user edit')
        with self.assertRaises(ValueError):
            tools.install(self.home)
        self.assertEqual(path.read_bytes(), b'user edit')

    def test_actions(self):
        one = self.home / '-one $(echo).json'
        one.write_text('{"x": 1}')
        two = self.home / 'file 2'
        two.touch()
        with patch.object(tools.subprocess, 'run') as run, patch.object(tools, 'preview') as preview:
            run.return_value.stdout = 'example'
            for action in tools.MENU:
                tools.perform(action, [one, two] if action == 'Compare in VS Code' else [one])
            run.assert_any_call(['pbcopy'], input=hashlib.sha256(one.read_bytes()).hexdigest(),
                                text=True, check=True)
            run.assert_any_call(['open', '-a', 'Visual Studio Code', one], check=True)
            run.assert_any_call(['open', '-a', 'Terminal', self.home], check=True)
            self.assertTrue(preview.called)
            with self.assertRaises(ValueError):
                tools.perform('Compare in VS Code', [one])
            with self.assertRaises(FileExistsError):
                tools.perform('Create symbolic link', [one])
            self.assertTrue(one.with_name(one.name + '.link').samefile(one))

    def test_previews_show_what_a_failing_tool_reported(self):
        bin_dir = self.home / 'bin'
        bin_dir.mkdir()
        for name in ('du', 'jq', 'yq', 'git'):
            tool = bin_dir / name
            tool.write_text(f'#!/bin/sh\necho "partial output"\necho "{name}: the reason" >&2\nexit 3\n')
            tool.chmod(0o700)
        item = self.home / 'item'
        item.write_text('{')
        with patch.object(tools, 'preview') as preview, patch.dict(os.environ, PATH=str(bin_dir)):
            for action, name in (('Calculate size', 'du'), ('Pretty-print JSON', 'jq'),
                                 ('Validate YAML', 'yq'), ('Show Git status', 'git')):
                tools.perform(action, [item])
                shown = preview.call_args.args[0]
                self.assertIn('partial output', shown, action)
                self.assertIn(f'{name}: the reason', shown, action)
                self.assertIn(f'{name} exited with status 3', shown, action)
                self.assertNotIn('Valid YAML', shown)

    def test_an_interrupted_install_can_be_repeated(self):
        with patch.object(Path, 'rename', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            tools.install(self.home)
        self.assertEqual(list(self.home.iterdir()), [], 'nothing is left in Services')
        tools.install(self.home)
        self.assertTrue((self.home / 'Developer Tools.workflow/Contents/document.wflow').is_file())

    @unittest.skipUnless(shutil.which('zsh'), 'requires zsh')
    def test_shell_navigation(self):
        def zsh(script):
            return subprocess.check_output(['zsh', '-fc', script, 'zsh', ZSH], cwd=self.home,
                                           env=dict(os.environ, PATH=f'{self.home}:/usr/bin:/bin'), text=True)
        zsh('OSTYPE=linux-gnu; source "$1"; ! whence finder_here')
        for name in ('open', 'osascript', 'git'):
            script = self.home / name
            script.write_text('#!/bin/sh\nprintf "%s" "$PWD"\n' if name != 'open'
                              else '#!/bin/sh\nprintf "%s" "$1"\n')
            script.chmod(0o700)
        setup = 'OSTYPE=darwin; source "$1"; '
        self.assertEqual(zsh(setup + 'finder_repo'), str(self.home.resolve()))
        self.assertEqual(zsh(setup + 'finder_cd && pwd -P').strip(), str(self.home.resolve()))
        (self.home / 'git').write_text('#!/bin/sh\nexit 1\n')
        zsh(setup + '! finder_repo')

    @unittest.skipUnless(sys.platform == 'darwin', 'requires macOS defaults')
    def test_native_preferences_round_trip_in_isolated_domains(self):
        # Route every call, including the global keys, to disposable plist paths.
        # Never restart Finder or write the runner's actual preferences.
        def isolated(executable, verb, domain, *args, **kwargs):
            self.assertEqual(executable, 'defaults')
            self.assertIn(verb, ('write', 'export'))
            self.assertIn(domain, domains)
            return subprocess.run(['defaults', verb, str(self.home / domain), *args],
                                  check=True, **kwargs)

        (self.home / 'projects').mkdir()
        domains = desktop.finder_preferences()
        with patch.object(desktop, 'run', side_effect=isolated):
            desktop.finder()
            desktop.finder()
            desktop.check_finder()

    @unittest.skipUnless(sys.platform == 'darwin', 'requires macOS frameworks')
    def test_native_workflow_loads_without_running_or_installing(self):
        tools.install(self.home)
        bundle = self.home / 'Developer Tools.workflow'
        for path in (bundle / 'Contents').iterdir():
            subprocess.run(['plutil', '-lint', path], check=True)
        # Validate the actual workflow in Automator, without touching Finder or Services.
        source = self.home / 'check.m'
        source.write_text("""
#import <Automator/Automator.h>
int main(int argc, const char **argv) {
    @autoreleasepool {
        NSURL *url = [NSURL fileURLWithPath:[NSString stringWithUTF8String:argv[1]]];
        NSError *error = nil;
        AMWorkflow *workflow = [[AMWorkflow alloc] initWithContentsOfURL:url error:&error];
        if (workflow.actions.count != 1) { NSLog(@"%@", error); return 1; }
        return 0;
    }
}
""")
        check = self.home / 'check'
        subprocess.run(['xcrun', 'clang', '-framework', 'Automator', '-framework', 'Foundation',
                        source, '-o', check], check=True)
        subprocess.run([check, bundle], check=True, timeout=30)
