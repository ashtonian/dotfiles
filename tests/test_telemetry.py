"""bin/otel-agent and bin/host-metrics, against stand-ins for the collector and macOS's tools."""
import json
import os
import plistlib
import re
import shlex
import stat
import subprocess
import sys
import time
import unittest

import tomllib

from tests.support import FEATURES, LAUNCHCTL_STUB, ROOT, Fixture


class OtelAgent(Fixture):
    SCRIPT = ROOT / 'bin/otel-agent'
    CONFIG = FEATURES / 'agents.otel-agent/home/.config/otel-agent/config.yaml'
    VERSION = re.search(r'OTELCOL_VERSION=(\S+)', (ROOT / 'bin/otel-agent').read_text())[1]
    PLATFORM = 'darwin_arm64' if os.uname().machine == 'arm64' else 'darwin_amd64'
    TOKEN = 'a' * 48

    def setUp(self):
        super().setUp()
        self.home = self.path / 'home'
        self.home.mkdir()
        self.enrolled = self.home / '.local/share/otel-agent'
        self.state = self.home / '.local/state/otel-agent'
        self.libexec = self.home / '.local/libexec/otelcol'
        self.config = self.home / '.config/otel-agent/config.yaml'
        self.curl_audit = self.path / 'curl-audit'
        self.env.update(HOME=str(self.home), OTEL_TEST_CURL=str(self.curl_audit))
        for name in ('OTEL_AGENT_HOME', 'OTEL_AGENT_STATE', 'OTEL_AGENT_LIBEXEC', 'OTEL_AGENT_CONFIG',
                     'OTEL_AGENT_HOST', 'OTEL_AGENT_KUBE_CONTEXT', 'XDG_STATE_HOME'):
            self.env.pop(name, None)
        # dotfiles apply loads the collector's LaunchAgent once this Mac is enrolled.
        self.engine_calls = self.stub_engine(loads=['com.ashtonian.otel-agent'])
        self.target = f'gui/{os.getuid()}/com.ashtonian.otel-agent'
        # Downloads fail unless a test serves an archive; every call is recorded.
        # The collector's health check answers while self.healthy exists.
        self.healthy = self.path / 'collector-healthy'
        self.env['OTEL_TEST_HEALTHY'] = str(self.healthy)
        self.cli('curl', 'printf "%s\\n" "$*" >> "$OTEL_TEST_CURL"\n'
                 'out=; url=; while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; url=$1; shift; done\n'
                 'case $url in http://127.0.0.1:13134/) [ -e "$OTEL_TEST_HEALTHY" ]; exit ;; esac\n'
                 '[ -n "${OTEL_TEST_ARCHIVE:-}" ] && [ -n "$out" ] && cp "$OTEL_TEST_ARCHIVE" "$out" && exit 0\n'
                 'exit 7')
        # launchd starts the job again on kickstart: $OTEL_TEST_RESTART stands in for it.
        self.cli('launchctl', LAUNCHCTL_STUB +
                 '\nif [ "$1" = kickstart ] && [ -n "${OTEL_TEST_RESTART:-}" ]; then eval "$OTEL_TEST_RESTART"; fi')

    def run_agent(self, *args, input=None):
        return subprocess.run(['/bin/zsh', '-f', str(self.SCRIPT), *args],
                              cwd=self.path, env=self.env, input=input,
                              capture_output=True, text=True, timeout=30, check=False)

    def calls(self, suffix=''):
        if suffix == '.curl':
            return self.curl_audit.read_text().splitlines() if self.curl_audit.exists() else []
        return self.launchctl_calls()

    def restart_starts(self, serving):
        """What a kickstart leads to: launchd runs serve again, and the
        collector it starts answers its health check, or exits and does not."""
        serve = f'/bin/zsh -f {shlex.quote(str(self.SCRIPT))} serve >/dev/null'
        health = f'touch {shlex.quote(str(self.healthy))}' if serving else f'rm -f {shlex.quote(str(self.healthy))}'
        self.env['OTEL_TEST_RESTART'] = f'{serve}; {health}'

    def install_collector(self, directory=None):
        """A stand-in collector that prints what serve handed it."""
        collector = self.libexec / (directory or f'{self.VERSION}_{self.PLATFORM}') / 'otelcol-contrib'
        collector.parent.mkdir(parents=True)
        collector.write_text('#!/bin/sh\nprintf "%s\\n" "args=$*" "gateway=$OTEL_AGENT_GATEWAY" '
                             '"token=$OTEL_AGENT_TOKEN" "host=$OTEL_AGENT_HOST" "queue=$OTEL_AGENT_QUEUE"\n')
        collector.chmod(0o755)
        return collector

    def enroll(self, host='workstation'):
        self.enrolled.mkdir(parents=True)
        (self.enrolled / 'endpoint').write_text('https://gateway.example\n')
        (self.enrolled / 'token').write_text(self.TOKEN + '\n')
        if host:
            (self.enrolled / 'host').write_text(host + '\n')
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text('receivers: {}\n')

    def test_serve_runs_pinned_collector_with_enrolled_gateway_host_and_queue(self):
        self.install_collector()
        self.enroll('notebook')
        p = self.run_agent('serve')
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = dict(line.split('=', 1) for line in p.stdout.splitlines())
        self.assertEqual(lines['args'], f'--config={self.config}')
        self.assertEqual(lines['gateway'], 'https://gateway.example')
        self.assertEqual(lines['token'], self.TOKEN)
        self.assertEqual(lines['host'], 'notebook')
        self.assertEqual(lines['queue'], str(self.state / 'queue'))
        self.assertEqual(stat.S_IMODE((self.state / 'queue').stat().st_mode), 0o700)
        self.assertTrue((self.state / 'serving').read_text().strip())

    def test_serve_adds_each_conf_d_fragment_after_the_config_by_name(self):
        self.install_collector()
        self.enroll()
        fragments = self.config.parent / 'conf.d'
        fragments.mkdir()
        for name in ('b.yaml', 'a.yaml', 'notes.txt'):
            (fragments / name).write_text('receivers: {}\n')
        p = self.run_agent('serve')
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = dict(line.split('=', 1) for line in p.stdout.splitlines())
        self.assertEqual(lines['args'], f'--config={self.config} --config={fragments}/a.yaml --config={fragments}/b.yaml')

    def test_host_environment_overrides_the_enrolled_name(self):
        self.install_collector()
        self.enroll('notebook')
        self.env['OTEL_AGENT_HOST'] = 'desktop'
        p = self.run_agent('serve')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('host=desktop', p.stdout)

    def test_serve_refuses_until_the_mac_is_enrolled_with_a_host(self):
        self.install_collector()
        p = self.run_agent('serve')
        self.assertEqual(p.returncode, 78)
        self.assertIn('otel-agent enroll', p.stderr)
        # Enrolled before host names existed: the token is the old shared one.
        self.enroll(host=None)
        p = self.run_agent('serve')
        self.assertEqual(p.returncode, 78)
        self.assertIn('no host name configured', p.stderr)
        self.env['OTEL_AGENT_HOST'] = 'Example-Mac-desktop'
        p = self.run_agent('serve')
        self.assertEqual(p.returncode, 78)
        self.assertIn('not a short lowercase name', p.stderr)

    def test_serve_installs_a_release_the_pin_moved_to_and_verifies_it(self):
        # A pull moved the pin; the old release is still installed.
        old = self.install_collector('0.163.1')
        self.enroll()
        archive = self.path / 'otelcol.tar.gz'
        archive.write_bytes(b'not the pinned archive')
        self.env['OTEL_TEST_ARCHIVE'] = str(archive)
        p = self.run_agent('serve')
        self.assertEqual(p.returncode, 65)
        self.assertIn('checksum mismatch', p.stderr)
        [download] = self.calls('.curl')
        self.assertTrue(download.endswith(
            f'/releases/download/v{self.VERSION}/otelcol-contrib_{self.VERSION}_{self.PLATFORM}.tar.gz'), download)
        self.assertTrue(old.exists(), 'nothing is removed until the new release is in place')
        self.assertFalse((self.libexec / f'{self.VERSION}_{self.PLATFORM}').exists())

    def test_a_failed_download_is_reported(self):
        self.enroll()
        p = self.run_agent('serve')
        self.assertEqual(p.returncode, 69)
        self.assertIn('downloading https://github.com/', p.stderr)

    def test_a_download_that_never_answers_ends_within_its_limit(self):
        """The real curl, with the limits the script gives it, against a
        server that accepts the connection and never answers."""
        import socket
        silent = socket.socket()
        self.addCleanup(silent.close)
        silent.bind(('127.0.0.1', 0))
        silent.listen()
        self.cli('curl', 'args=()\nfor arg in "$@"; do\n'
                 f'  case $arg in https://*) arg=http://127.0.0.1:{silent.getsockname()[1]}/release ;; esac\n'
                 '  args+=("$arg")\ndone\nexec /usr/bin/curl "${args[@]}"')
        self.env.update(OTEL_AGENT_CONNECT_TIMEOUT='1', OTEL_AGENT_DOWNLOAD_TIMEOUT='1')
        p = self.run_agent('install')
        self.assertEqual(p.returncode, 69, p.stderr)
        self.assertIn('downloading https://github.com/', p.stderr)
        self.assertFalse(self.libexec.exists(), 'nothing was installed')

    def test_limits_that_are_not_whole_seconds_are_refused(self):
        for name, value in (('OTEL_AGENT_CONNECT_TIMEOUT', '0'), ('OTEL_AGENT_DOWNLOAD_TIMEOUT', 'soon'),
                            ('OTEL_AGENT_HEALTH_TIMEOUT', '-1'), ('OTEL_AGENT_HEALTH_TIMEOUT', '1.5')):
            with self.subTest(name=name, value=value):
                p = subprocess.run(['/bin/zsh', '-f', str(self.SCRIPT), 'check'], cwd=self.path,
                                   env=dict(self.env, **{name: value}), capture_output=True, text=True, timeout=30,
                                   check=False)
                self.assertEqual(p.returncode, 78)
                self.assertIn(f"otel-agent: {name} is '{value}', not a whole number of seconds", p.stderr)

    def test_an_architecture_without_a_pinned_release_is_refused(self):
        self.cli('uname', 'echo ppc')
        p = self.run_agent('install')
        self.assertEqual(p.returncode, 69)
        self.assertIn('no otelcol-contrib release is pinned for ppc', p.stderr)
        self.assertEqual(self.calls('.curl'), [])

    def test_install_keeps_only_the_pinned_release(self):
        self.install_collector()
        self.install_collector(f'0.163.1_{self.PLATFORM}')
        other = 'darwin_amd64' if self.PLATFORM == 'darwin_arm64' else 'darwin_arm64'
        self.install_collector(f'{self.VERSION}_{other}')
        p = self.run_agent('install')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(sorted(d.name for d in self.libexec.iterdir()), [f'{self.VERSION}_{self.PLATFORM}'])
        self.assertIn('otel-agent enroll HOST', p.stdout)
        self.assertEqual(self.engine_calls(), [], 'the LaunchAgent waits for enrollment')
        self.assertNotIn('kickstart', ' '.join(self.calls()))

    def test_install_removes_only_the_releases_it_made(self):
        """OTEL_AGENT_LIBEXEC can name a directory that holds other things."""
        shared = self.path / 'shared libexec'
        self.env['OTEL_AGENT_LIBEXEC'] = str(shared)
        self.libexec = shared
        self.install_collector()
        self.install_collector(f'0.163.1_{self.PLATFORM}')
        strays = ('another-tool', '0.163.1', f'0.163.1_{self.PLATFORM}.bak', 'v0.163.1_darwin_arm64', '1.2.3_linux_amd64')
        for name in strays:
            (shared / name).mkdir()
            (shared / name / 'data').write_text('not a collector release\n')
        (shared / 'notes.txt').write_text('a file\n')
        p = self.run_agent('install')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(sorted(entry.name for entry in shared.iterdir()),
                         sorted([f'{self.VERSION}_{self.PLATFORM}', 'notes.txt', *strays]))
        for name in strays:
            self.assertEqual((shared / name / 'data').read_text(), 'not a collector release\n')

    def test_configure_stores_gateway_host_and_token_privately_and_starts_the_agent(self):
        self.install_collector()
        self.config.parent.mkdir(parents=True)
        self.config.write_text('')
        p = self.run_agent('configure', 'https://gateway.example/', 'desktop', input=self.TOKEN + '\n')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((self.enrolled / 'endpoint').read_text(), 'https://gateway.example\n')
        self.assertEqual((self.enrolled / 'token').read_text(), self.TOKEN + '\n')
        self.assertEqual((self.enrolled / 'host').read_text(), 'desktop\n')
        self.assertEqual(stat.S_IMODE(self.enrolled.stat().st_mode), 0o700)
        for name in ('endpoint', 'token', 'host'):
            self.assertEqual(stat.S_IMODE((self.enrolled / name).stat().st_mode), 0o600)
        self.assertNotIn(self.TOKEN, p.stdout + p.stderr)
        self.assertEqual(self.engine_calls(), [f'apply --repo {ROOT}'], 'apply installs and loads the agent')
        self.assertTrue((self.launchd / 'com.ashtonian.otel-agent').exists())

    def test_configure_restarts_a_loaded_collector_on_the_new_token(self):
        self.install_collector()
        self.enroll()
        self.loaded('com.ashtonian.otel-agent')
        p = self.run_agent('configure', 'https://gateway.example', 'desktop', input=self.TOKEN + '\n')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f'kickstart -k {self.target}', self.calls())
        self.assertEqual(self.engine_calls(), [])

    def test_configure_reports_a_collector_its_feature_does_not_install(self):
        self.install_collector()
        self.config.parent.mkdir(parents=True)
        self.config.write_text('')
        self.engine_calls = self.stub_engine()
        p = self.run_agent('configure', 'https://gateway.example', 'desktop', input=self.TOKEN + '\n')
        self.assertEqual(p.returncode, 78, p.stderr)
        self.assertIn('enable the agents.otel-agent feature', p.stderr)

    def test_the_launchagent_waits_for_enrollment_and_restarts_while_enrolled(self):
        feature = tomllib.loads((FEATURES / 'agents.otel-agent/feature.toml').read_text())
        [agent] = feature['provides']['launch_agent']
        self.assertEqual(agent['when_exists'][-1], '~/.local/share/otel-agent/host',
                         'configure writes the host file last')
        template = (FEATURES / 'agents.otel-agent' / agent['plist']).read_text()
        self.assertIn('<key>$HOME/.local/share/otel-agent/host</key>', template)

    def test_configure_rejects_plain_http_short_tokens_and_hostnames(self):
        self.install_collector()
        for args, token, status in ((('http://gateway.example', 'desktop'), self.TOKEN, 64),
                                    (('https://gateway.example', 'desktop'), 'short', 65),
                                    (('https://gateway.example', 'Example-Mac-desktop'), self.TOKEN, 64),
                                    (('https://gateway.example',), self.TOKEN, 64)):
            with self.subTest(args=args):
                p = self.run_agent('configure', *args, input=token + '\n')
                self.assertEqual(p.returncode, status, p.stderr)
        self.assertFalse(self.enrolled.exists())

    def test_enroll_reads_this_hosts_token_and_gateway_from_the_cluster(self):
        self.install_collector()
        self.config.parent.mkdir(parents=True)
        self.config.write_text('')
        audit = self.path / 'kubectl-audit'
        self.env['OTEL_TEST_KUBECTL'] = str(audit)
        self.cli('kubectl', 'printf "%s\\n" "$*" >> "$OTEL_TEST_KUBECTL"\ncase "$*" in\n'
                 '  *render-domains*) printf home.example | base64 ;;\n'
                 f'  *otel-gateway-token-notebook*) printf {self.TOKEN} | base64 ;;\n'
                 '  *) exit 1 ;;\nesac')
        p = self.run_agent('enroll', 'notebook', '--context', 'admin@cluster')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((self.enrolled / 'endpoint').read_text(), 'https://otel.home.example\n')
        self.assertEqual((self.enrolled / 'token').read_text(), self.TOKEN + '\n')
        self.assertEqual((self.enrolled / 'host').read_text(), 'notebook\n')
        self.assertNotIn(self.TOKEN, p.stdout + p.stderr)
        calls = audit.read_text().splitlines()
        self.assertTrue(all(call.startswith('--context=admin@cluster ') for call in calls), calls)
        self.assertTrue(any('-n monitoring get secret otel-gateway-token-notebook' in call for call in calls), calls)

    def test_enroll_without_a_secret_for_the_host_stores_nothing(self):
        self.cli('kubectl', 'case "$*" in *render-domains*) printf home.example | base64 ;; '
                 '*) echo "secrets not found" >&2; exit 1 ;; esac')
        p = self.run_agent('enroll', 'laptop')
        self.assertEqual(p.returncode, 69)
        self.assertIn('otel-gateway-token-laptop', p.stderr)
        self.assertFalse(self.enrolled.exists())

    def test_enroll_without_kubectl_explains_piping_the_token_in(self):
        self.env['PATH'] = f'{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin'
        p = self.run_agent('enroll', 'desktop')
        self.assertEqual(p.returncode, 69)
        self.assertIn('otel-agent configure URL desktop on the destination Mac', p.stderr)
        self.assertFalse((self.enrolled / 'token').exists())

    def test_converge_skips_a_mac_that_never_enrolled(self):
        p = self.run_agent('converge')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout + p.stderr, '')
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.calls('.curl'), [])

    def test_converge_restarts_the_collector_only_when_what_it_runs_from_changed(self):
        self.install_collector()
        self.enroll()
        self.assertEqual(self.run_agent('serve').returncode, 0)
        self.loaded('com.ashtonian.otel-agent', running=True)
        self.healthy.touch()
        self.restart_starts(serving=True)
        p = self.run_agent('converge')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual([call for call in self.calls() if not call.startswith('print ')], [])
        # A pull changes the config the running collector started from.
        self.config.write_text('receivers: {otlp: {}}\n')
        p = self.run_agent('converge')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f'kickstart -k {self.target}', self.calls())
        self.assertIn('restarted the collector', p.stdout)
        # A feature adds a pipeline, then goes.
        self.assertEqual(self.run_agent('serve').returncode, 0)
        fragment = self.config.parent / 'conf.d/host-metrics.yaml'
        fragment.parent.mkdir()
        fragment.write_text('receivers: {}\n')
        restarts = lambda: self.calls().count(f'kickstart -k {self.target}')
        self.assertEqual(self.run_agent('converge').returncode, 0)
        self.assertEqual(restarts(), 2)
        self.assertEqual(self.run_agent('serve').returncode, 0)
        fragment.unlink()
        self.assertEqual(self.run_agent('converge').returncode, 0)
        self.assertEqual(restarts(), 3)

    def test_converge_restarts_a_collector_that_is_not_serving(self):
        """serve stamps what it starts from before the collector runs, so the
        stamp also matches a collector that exits on its configuration."""
        self.install_collector()
        self.enroll()
        self.assertEqual(self.run_agent('serve').returncode, 0)
        self.loaded('com.ashtonian.otel-agent', running=True)
        self.restart_starts(serving=True)
        p = self.run_agent('converge')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.calls().count(f'kickstart -k {self.target}'), 1, 'the stamp matched, and nothing answered')
        self.assertIn('restarted the collector', p.stdout)
        p = self.run_agent('converge')
        self.assertEqual((p.returncode, p.stdout), (0, ''), p.stderr)
        self.assertEqual(self.calls().count(f'kickstart -k {self.target}'), 1, 'serving now: left alone')

    def test_converge_fails_when_the_restarted_collector_does_not_serve(self):
        self.install_collector()
        self.enroll()
        self.assertEqual(self.run_agent('serve').returncode, 0)
        self.loaded('com.ashtonian.otel-agent', running=True)
        self.env['OTEL_AGENT_HEALTH_TIMEOUT'] = '0'
        for name, serving in (('the collector exits on its configuration', False), ('serve never starts it', None)):
            with self.subTest(name):
                if serving is None:
                    self.env.pop('OTEL_TEST_RESTART', None)
                else:
                    self.restart_starts(serving=serving)
                p = self.run_agent('converge')
                self.assertEqual(p.returncode, 70, p.stdout + p.stderr)
                self.assertIn(f'restarted the collector on otelcol-contrib {self.VERSION}, and after 0s it does not '
                              'answer at http://127.0.0.1:13134/', p.stderr)
                self.assertNotIn('restarted the collector', p.stdout)

    def test_converge_reports_a_collector_apply_did_not_load(self):
        self.install_collector()
        self.enroll()
        p = self.run_agent('converge')
        self.assertEqual(p.returncode, 78)
        self.assertIn('dotfiles apply loads it while the agents.otel-agent feature is on', p.stderr)

    def test_converge_reports_a_mac_enrolled_without_a_host(self):
        self.install_collector()
        self.enroll(host=None)
        p = self.run_agent('converge')
        self.assertEqual(p.returncode, 78)
        self.assertIn('otel-agent enroll HOST', p.stderr)
        self.assertEqual(self.calls(), [])

    def test_status_shows_host_queue_and_counters(self):
        self.install_collector()
        self.enroll('notebook')
        (self.state / 'queue').mkdir(parents=True)
        (self.state / 'queue/exporter_otlp_http_logs_logs').write_bytes(b'\0' * (3 << 20))
        self.loaded('com.ashtonian.otel-agent', running=True)
        metrics = self.path / 'metrics.txt'
        metrics.write_text(
            'otelcol_exporter_queue_size{data_type="logs",exporter="otlp_http/logs"} 1.572864e+06\n'
            'otelcol_exporter_queue_capacity{data_type="logs",exporter="otlp_http/logs"} 8.05306368e+08\n'
            'otelcol_exporter_queue_capacity{data_type="metrics",exporter="otlp_http/metrics"} 2.147483648e+09\n'
            'otelcol_exporter_queue_size{data_type="metrics",exporter="otlp_http/metrics"} 0\n'
            'otelcol_exporter_queue_capacity{data_type="metrics",exporter="otlp_http/host"} 3.3554432e+08\n'
            'otelcol_exporter_queue_size{data_type="metrics",exporter="otlp_http/host"} 1.048576e+06\n'
            'otelcol_exporter_sent_log_records{exporter="otlp_http/logs"} 12\n')
        (self.config.parent / 'conf.d').mkdir()
        (self.config.parent / 'conf.d/host-metrics.yaml').write_text('receivers: {}\n')
        self.cli('curl', f'case "$*" in *8889*) cat {metrics} ;; esac')
        p = self.run_agent('status')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('service:   running', p.stdout)
        self.assertIn('host:      notebook', p.stdout)
        self.assertIn(f'queue:     3 MiB on disk in {self.state}/queue', p.stdout)
        self.assertIn('health:    ok', p.stdout)
        self.assertIn('fragments: host-metrics.yaml', p.stdout)
        self.assertRegex(p.stdout, r'queue otlp_http/logs +1\.5 of 768 MiB')
        self.assertRegex(p.stdout, r'queue otlp_http/metrics +0\.0 of 2048 MiB')
        self.assertRegex(p.stdout, r'queue otlp_http/host +1\.0 of 320 MiB')
        self.assertRegex(p.stdout, r'otelcol_exporter_sent_log_records +12')

    def test_unknown_command_is_a_usage_error(self):
        self.assertEqual(self.run_agent('bogus').returncode, 64)

    def test_collector_config_deletes_identity_and_content_keys(self):
        text = self.CONFIG.read_text()
        # Every delete pattern, with `*alias` resolved to its `&anchor` value.
        anchors = dict(re.findall(r"&(\w+) '([^']+)'", text))
        patterns = [re.compile(literal or anchors[ref])
                    for ref, literal in re.findall(r"pattern: (?:[&*](\w+) ?)?(?:'([^']+)')?", text)]
        deleted = lambda key: any(p.search(key) for p in patterns)
        for key in ('user.email', 'user.id', 'user.account_id', 'user.account_uuid',
                    'organization.id', 'prompt', 'prompt_text', 'response', 'tool_input',
                    'tool_parameters', 'arguments', 'output', 'error', 'error.message',
                    'auth.error', 'body', 'diff'):
            self.assertTrue(deleted(key), key)
        for key in ('tool_name', 'tool_result_size_bytes', 'duration_ms', 'event.name',
                    'session.id', 'mcp_server', 'model', 'service.name', 'error_type'):
            self.assertFalse(deleted(key), key)

    def test_collector_config_queue_files_have_room_above_every_queue(self):
        # A queue file holds about 1.3 times its queue's bytes. The queue limit
        # must bind before the file's, or a full file also refuses the writes
        # that acknowledge delivered batches.
        text = self.CONFIG.read_text()
        queues = [int(size) for size in re.findall(r'^\s+queue_size: (\d+)', text, re.MULTILINE)]
        self.assertEqual(len(queues), 3, 'one queue per signal, and one for hardware metrics')
        self.assertEqual(len(re.findall(r'^\s+storage: file_storage/queue$', text, re.MULTILINE)), 3)
        self.assertEqual(len(re.findall(r'^\s+sizer: bytes$', text, re.MULTILINE)), 3)
        max_size = int(re.search(r'^\s+max_size: (\d+)', text, re.MULTILINE)[1])
        self.assertGreaterEqual(max_size, 1.4 * max(queues))
        self.assertRegex(text, r'(?m)^\s+on_rebound: true$')

    def test_collector_config_batches_where_requests_leave_each_queue(self):
        # Without batching an exporter sends every request a client made on
        # its own. A `batch` processor ahead of the queue is the component the
        # collector is removing, and holds accepted data in memory.
        text = self.CONFIG.read_text()
        fragment = HostMetrics.FRAGMENT.read_text()
        pipelines = re.findall(r'^\s+processors: \[(.*)\]$', text + fragment, re.MULTILINE)
        self.assertEqual(len(pipelines), 3, 'logs, metrics and hardware metrics')
        for processors in pipelines:
            self.assertNotIn('batch', processors.split(', '))
        self.assertNotRegex(text, r'(?m)^  batch:')
        batch = re.search(r'^(\s+)batch: &batch\n((?:\1  .*\n)+)', text, re.MULTILINE)
        settings = dict(re.findall(r'(\w+): (\S+)', batch[2]))
        self.assertEqual(settings, {'enabled': 'true', 'sizer': 'items', 'min_size': '8192',
                                    'flush_timeout': '5s'})
        self.assertEqual(len(re.findall(r'^\s+batch: \*batch$', text, re.MULTILINE)), 2)

@unittest.skipUnless(sys.platform == 'darwin', 'host-metrics reads macOS registries through plutil')
class HostMetrics(Fixture):
    """bin/host-metrics against stand-ins for the exporters and the macOS tools
    it reads: notifyutil, ioreg, diskutil, smartctl and lsof."""

    SCRIPT = ROOT / 'bin/host-metrics'
    FRAGMENT = FEATURES / 'macos.host-metrics/home/.config/otel-agent/conf.d/host-metrics.yaml'
    # smartctl's JSON for one Mac's three drives, serial numbers replaced.
    DRIVES = ROOT / 'tests/fixtures/smartctl'

    def setUp(self):
        super().setUp()
        self.home = self.path / 'home'
        self.home.mkdir()
        self.state = self.home / '.local/state/host-metrics'
        self.textfile = self.state / 'textfile'
        self.fake = self.path / 'fake'
        self.fake.mkdir()
        self.env.update(HOME=str(self.home), FAKE=str(self.fake), HOST_METRICS_NODE_EXPORTER_PORT='9100',
                        HOST_METRICS_MACMON_PORT='9101', HOST_METRICS_SMART_INTERVAL='300',
                        HOST_METRICS_SMARTCTL_TIMEOUT='60', HOST_METRICS_SMARTCTL_KILL_AFTER='5')
        self.env.pop('HOST_METRICS_STATE', None)
        for name in ('node_exporter', 'macmon'):
            self.cli(name, 'printf "%s\\n" "$0" "$@"')
        self.cli('sysctl', 'echo "${FAKE_ARM64:-1}"')
        self.cli('lsof', 'cat "$FAKE/lsof" 2>/dev/null; exit 0')
        self.cli('notifyutil', 'echo "com.apple.system.thermalpressurelevel ${FAKE_THERMAL:-0}"')
        self.cli('ioreg', 'cat "$FAKE/battery.plist" 2>/dev/null; exit 0')
        self.cli('diskutil', 'case "$1" in list) cat "$FAKE/disks.plist" ;; info) cat "$FAKE/info-$3.plist" ;; esac')
        self.cli('smartctl', 'printf "%s\\n" "$*" >> "$FAKE/smartctl-calls"\n'
                 'for last; do :; done; disk=${last#/dev/}\n'
                 '[ ! -f "$FAKE/hang-$disk" ] || sleep 30\n'
                 # A read that ignores TERM, as one inside a system call does: the
                 # same process, so its ID tells whether it was ended.
                 '[ ! -f "$FAKE/deaf-$disk" ] || { echo $$ > "$FAKE/deaf-$disk.pid"; trap "" TERM; exec sleep 300; }\n'
                 'cat "$FAKE/smart-$disk.json"; exit "$(cat "$FAKE/smart-$disk.exit")"')
        self.disks()

    def run_metrics(self, *args):
        return subprocess.run(['/bin/bash', str(self.SCRIPT), *args], cwd=self.path, env=self.env,
                              capture_output=True, text=True, timeout=30, check=False)

    def disks(self, *disks):
        """diskutil's physical disks: each (name, bytes, smartctl's output, exit status),
        the output a dict for JSON or a string as it is."""
        (self.fake / 'disks.plist').write_bytes(plistlib.dumps({'WholeDisks': [d[0] for d in disks]}))
        for name, size, report, status in disks:
            (self.fake / f'info-{name}.plist').write_bytes(plistlib.dumps({'TotalSize': size}))
            (self.fake / f'smart-{name}.json').write_text(report if isinstance(report, str) else json.dumps(report))
            (self.fake / f'smart-{name}.exit').write_text(str(status))

    def drive(self, name):
        report = json.loads((self.DRIVES / f'{name}.json').read_text())
        return report, report['smartctl']['exit_status']

    def expected_samples(self, device, report, size):
        """What smartctl_exporter 0.15.0 would export for this NVMe drive (smartctl.go),
        computed from its JSON here, values smartctl did not report left out."""
        health = report['nvme_smart_health_information_log']
        d = f'device="{device}"'
        info = ','.join([d, 'interface="nvme"', 'protocol="NVMe"', 'model_family="unknown"',
                         f'model_name="{report["model_name"]}"', f'serial_number="{report["serial_number"]}"',
                         'ata_additional_product_id="unknown"', f'firmware_version="{report["firmware_version"]}"',
                         'ata_version=""', 'sata_version=""', 'form_factor=""', 'scsi_vendor=""', 'scsi_product=""',
                         'scsi_revision=""', 'scsi_version=""'])
        samples = [f'smartctl_device{{{info}}} 1',
                   f'smartctl_device_smartctl_exit_status{{{d}}} {report["smartctl"]["exit_status"]}',
                   f'smartctl_device_capacity_bytes{{{d}}} {report.get("nvme_total_capacity", size)}']
        if 'nvme_total_capacity' in report:
            samples.append(f'smartctl_device_nvme_capacity_bytes{{{d}}} {report["nvme_total_capacity"]}')
        samples.append(f'smartctl_device_power_on_seconds{{{d}}} {report["power_on_time"]["hours"] * 3600}')
        samples += [f'smartctl_device_temperature{{{d},temperature_type="{kind}"}} {value}'
                    for kind, value in report['temperature'].items()]
        samples += [f'smartctl_device_power_cycle_count{{{d}}} {report["power_cycle_count"]}',
                    f'smartctl_device_smart_status{{{d}}} 1']
        for field in ('percentage_used', 'available_spare', 'available_spare_threshold', 'critical_warning',
                      'media_errors', 'num_err_log_entries'):
            samples.append(f'smartctl_device_{field}{{{d}}} {health[field]}')
        samples += [f'smartctl_device_bytes_read{{{d}}} {health["data_units_read"] * 512000}',
                    f'smartctl_device_bytes_written{{{d}}} {health["data_units_written"] * 512000}']
        return samples

    def samples(self, lines, device):
        return [line for line in lines if f'device="{device}"' in line]

    def textfile_lines(self, name):
        return (self.textfile / name).read_text().splitlines()

    def test_node_exporter_publishes_its_loopback_address_and_serves_the_textfiles(self):
        p = self.run_metrics('node-exporter')
        self.assertEqual(p.returncode, 0, p.stderr)
        args = p.stdout.splitlines()
        self.assertEqual(args[0], str(self.bin / 'node_exporter'))
        self.assertIn('--web.listen-address=127.0.0.1:9100', args)
        self.assertIn(f'--collector.textfile.directory={self.textfile}', args)
        self.assertIn('--collector.filesystem.mount-points-include=^/$', args, 'no external volume is read')
        self.assertIn('--no-collector.thermal', args)
        self.assertEqual((self.state / 'targets/node-exporter.json').read_text(), '[{"targets": ["127.0.0.1:9100"]}]\n')
        self.assertTrue(self.textfile.is_dir())

    def test_a_port_another_process_holds_stops_the_exporter_and_withdraws_its_target(self):
        (self.state / 'targets').mkdir(parents=True)
        (self.state / 'targets/node-exporter.json').write_text('[{"targets": ["127.0.0.1:9100"]}]\n')
        (self.fake / 'lsof').write_text('p4242\ncsomething\n')
        p = self.run_metrics('node-exporter')
        self.assertEqual(p.returncode, 75)
        self.assertIn('port 9100 is taken by something', p.stderr)
        self.assertEqual(p.stdout, '', 'node_exporter did not start')
        self.assertFalse((self.state / 'targets/node-exporter.json').exists(), 'the collector does not scrape it')

    def test_ports_come_from_the_generated_settings_and_must_be_valid(self):
        del self.env['HOST_METRICS_NODE_EXPORTER_PORT']
        generated = self.home / '.config/dotfiles/generated/env.sh'
        generated.parent.mkdir(parents=True)
        generated.write_text("export HOST_METRICS_NODE_EXPORTER_PORT='9200'\n")
        p = self.run_metrics('node-exporter')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('--web.listen-address=127.0.0.1:9200', p.stdout.splitlines())
        self.env['HOST_METRICS_NODE_EXPORTER_PORT'] = '80'
        p = self.run_metrics('node-exporter')
        self.assertEqual(p.returncode, 78)
        self.assertIn("HOST_METRICS_NODE_EXPORTER_PORT='80': want a whole number from 1024 to 65535", p.stderr)

    def test_macmon_samples_once_a_minute_on_loopback_and_only_on_apple_silicon(self):
        p = self.run_metrics('macmon')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.splitlines()[1:], ['serve', '--host', '127.0.0.1', '--port', '9101', '--interval', '60000'])
        self.assertEqual((self.state / 'targets/macmon.json').read_text(), '[{"targets": ["127.0.0.1:9101"]}]\n')
        self.env['FAKE_ARM64'] = '0'
        p = self.run_metrics('macmon')
        self.assertEqual(p.returncode, 78)
        self.assertIn('Intel Mac', p.stderr)

    def test_collect_writes_thermal_pressure_and_no_battery_on_a_desktop(self):
        self.env['FAKE_THERMAL'] = '2'
        (self.fake / 'battery.plist').write_bytes(plistlib.dumps([{'BatteryInstalled': False}]))
        (self.textfile).mkdir(parents=True)
        (self.textfile / 'battery.prom').write_text('macos_battery_cycle_count 1\n')  # from before
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('macos_thermal_pressure_level 2', self.textfile_lines('thermal.prom'))
        self.assertFalse((self.textfile / 'battery.prom').exists())
        self.assertEqual([f.name for f in self.textfile.iterdir() if not f.name.endswith('.prom')], [], 'no scratch left')

    def test_an_unreadable_thermal_pressure_removes_the_old_reading_and_fails_the_run(self):
        self.textfile.mkdir(parents=True)
        (self.textfile / 'thermal.prom').write_text('macos_thermal_pressure_level 0\n')
        self.env['FAKE_THERMAL'] = 'unknown'
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 1)
        self.assertIn('unexpected thermal pressure reading', p.stderr)
        self.assertFalse((self.textfile / 'thermal.prom').exists())

    def test_collect_reads_a_laptop_battery_where_either_macos_layout_keeps_it(self):
        capacities = {'DesignCapacity': 6075, 'NominalChargeCapacity': 5136, 'AppleRawMaxCapacity': 4986}
        expected = ['macos_battery_cycle_count 402', 'macos_battery_design_cycle_count 1000',
                    'macos_battery_design_capacity_ampere_hours 6.075',
                    'macos_battery_nominal_capacity_ampere_hours 5.136',
                    'macos_battery_max_capacity_ampere_hours 4.986']
        for layout in ({'BatteryData': capacities}, capacities):  # macOS 27, then earlier releases
            entry = {'BatteryInstalled': True, 'CycleCount': 402, 'DesignCycleCount9C': 1000, **layout}
            (self.fake / 'battery.plist').write_bytes(plistlib.dumps([entry]))
            p = self.run_metrics('collect')
            self.assertEqual(p.returncode, 0, p.stderr)
            samples = [line for line in self.textfile_lines('battery.prom') if not line.startswith('#')]
            self.assertEqual(samples, expected)

    def test_smart_reports_each_drive_as_smartctl_exporter_would_apples_included(self):
        apple, apple_status = self.drive('apple-ssd-ap0512z')
        samsung, samsung_status = self.drive('samsung-ssd-9100-pro-2tb')
        wd, wd_status = self.drive('wd-black-sn7100-2tb')
        self.assertEqual(apple_status, 4, "Apple's SSD has no error-information log page")
        self.disks(('disk0', 500277792768, apple, apple_status),
                   ('disk4', 2000398934016, samsung, samsung_status),
                   ('disk6', 2000398934016, wd, wd_status))
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stderr, '', 'exit bit 2 alone is no failure')
        lines = self.textfile_lines('smart.prom')
        for device, report in (('disk0', apple), ('disk4', samsung), ('disk6', wd)):
            self.assertEqual(sorted(self.samples(lines, device)), sorted(self.expected_samples(device, report, 500277792768)),
                             device)
        self.assertIn('smartctl_devices{} 3', lines)
        self.assertIn('smartctl_version{json_format_version="1.0",smartctl_version="7.5",svn_revision="5714",'
                      'build_info="(local build)"} 1', lines)
        families = [line.split()[2] for line in lines if line.startswith('# TYPE')]
        self.assertEqual(len(families), len(set(families)), 'one HELP and TYPE per family')
        self.assertEqual(families[:4], ['smartctl_version', 'smartctl_devices', 'smartctl_device',
                                        'smartctl_device_smartctl_exit_status'])
        self.assertIn('# TYPE smartctl_device_bytes_written counter', lines)
        self.assertIn('# TYPE smartctl_device_available_spare gauge', lines, 'a level that can fall')
        self.assertEqual(self.fake.joinpath('smartctl-calls').read_text().splitlines()[0],
                         '--json --info --health --attributes --capabilities --tolerance=verypermissive '
                         '--nocheck=standby --format=brief --log=error /dev/disk0', "smartctl_exporter's arguments")

    def test_a_disk_that_does_not_answer_shows_its_exit_status_and_the_others_keep_their_data(self):
        apple, status = self.drive('apple-ssd-ap0512z')
        standby = {'json_format_version': [1, 0],
                   'smartctl': {'version': [7, 5], 'messages': [
                       {'string': 'Device is in STANDBY mode, exit(2)', 'severity': 'information'}], 'exit_status': 2},
                   'device': {'name': '/dev/disk3', 'type': 'nvme', 'protocol': 'NVMe'}}
        odd = dict(apple, model_name='Example "Pro" \\ 2TB')
        self.disks(('disk0', 500277792768, apple, status),
                   ('disk3', 1, standby, 2),
                   ('disk5', 1, '{"json_format_version": [1, 0], "smartctl": {', 0),  # cut short
                   ('disk7', 1, odd, 0))
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = self.textfile_lines('smart.prom')
        self.assertEqual(self.samples(lines, 'disk3'), ['smartctl_device_smartctl_exit_status{device="disk3"} 2'])
        self.assertEqual(self.samples(lines, 'disk5'), ['smartctl_device_smartctl_exit_status{device="disk5"} 2'],
                         'output that is not JSON counts as not answering')
        self.assertEqual(sorted(self.samples(lines, 'disk0')), sorted(self.expected_samples('disk0', apple, 500277792768)))
        self.assertIn('model_name="Example \\"Pro\\" \\\\ 2TB"', self.samples(lines, 'disk7')[0], 'escaped')
        self.assertIn('smartctl_devices{} 4', lines)
        self.assertIn('smartctl read nothing from disk3 (exit 2)', p.stderr)
        self.assertIn('smartctl left no JSON for disk5 (exit 0)', p.stderr)

    def test_a_smartctl_read_past_its_timeout_is_ended_and_reported_as_not_answering(self):
        apple, status = self.drive('apple-ssd-ap0512z')
        self.disks(('disk0', 500277792768, apple, status), ('disk4', 1, apple, status))
        (self.fake / 'hang-disk4').touch()
        self.env['HOST_METRICS_SMARTCTL_TIMEOUT'] = '1'
        started = time.monotonic()
        p = self.run_metrics('collect')
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = self.textfile_lines('smart.prom')
        self.assertEqual(self.samples(lines, 'disk4'), ['smartctl_device_smartctl_exit_status{device="disk4"} 2'])
        self.assertIn('smartctl_device_percentage_used{device="disk0"} 7', lines)
        self.assertIn('smartctl did not finish reading disk4 within 1s', p.stderr)

    def dotfiles_state(self, agents=(), attention=(), completed=None, failed=None):
        """What dotfiles apply and sync.sh left under the state directory."""
        state = self.home / '.local/state/dotfiles'
        state.mkdir(parents=True, exist_ok=True)
        applied = {'version': 1, 'agents': {label: {'path': f'/Library/{label}.plist'} for label in agents}}
        (state / 'applied.json').write_text(json.dumps(applied))
        if attention:
            (state / 'attention').write_text(''.join(item + '\n' for item in attention))
        if completed is not None:
            (state / 'sync-completed').write_text(f'{completed}\n')
        if failed is not None:
            (state / 'sync-failed').write_text(f'{failed}\nfetching origin failed\n')
        return state

    def dotfiles_samples(self):
        return [line for line in self.textfile_lines('dotfiles.prom') if not line.startswith('#')]

    def test_collect_reports_how_the_unattended_work_last_ended(self):
        self.dotfiles_state(agents=('com.dotfiles.sync', 'com.example.refused', 'com.example.unloaded'),
                            attention=('agents.claude.bash: missing; run `dotfiles apply --sudo`', 'a second item'),
                            completed=1767225600, failed=1767240000)
        self.loaded('com.dotfiles.sync', running=True)
        self.loaded('com.example.refused')
        # A job refused at its start, as one whose program macOS will not run is.
        (self.launchd / 'com.example.refused.status').write_text('77\n')
        # Loaded, and no agent of apply's: a label only its owner bounds.
        self.loaded('com.other.vendor')
        (self.launchd / 'com.other.vendor.status').write_text('1\n')
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.dotfiles_samples(), [
            'dotfiles_sync_last_completed_timestamp_seconds 1767225600',
            'dotfiles_sync_last_failed_timestamp_seconds 1767240000',
            'dotfiles_attention_items 2',
            'dotfiles_launch_agent_last_exit_status{label="com.dotfiles.sync"} 0',
            'dotfiles_launch_agent_last_exit_status{label="com.example.refused"} 77',
        ])
        lines = self.textfile_lines('dotfiles.prom')
        for name in ('dotfiles_sync_last_completed_timestamp_seconds', 'dotfiles_sync_last_failed_timestamp_seconds',
                     'dotfiles_attention_items', 'dotfiles_launch_agent_last_exit_status'):
            self.assertEqual(sum(line.startswith(f'# TYPE {name} gauge') for line in lines), 1, name)
            self.assertEqual(sum(line.startswith(f'# HELP {name} ') for line in lines), 1, name)

    def test_a_machine_before_its_first_apply_and_sync_reports_zeros(self):
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.dotfiles_samples(), ['dotfiles_sync_last_completed_timestamp_seconds 0',
                                                   'dotfiles_sync_last_failed_timestamp_seconds 0',
                                                   'dotfiles_attention_items 0'])

    def test_an_apply_state_that_cannot_be_read_fails_collect_and_keeps_the_rest(self):
        state = self.dotfiles_state(agents=('com.dotfiles.sync',), completed=1767225600)
        (state / 'applied.json').write_text('{"agents": ')
        self.loaded('com.dotfiles.sync')
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn(f'reading the installed LaunchAgents from {state}/applied.json failed', p.stderr)
        self.assertEqual(self.dotfiles_samples(), ['dotfiles_sync_last_completed_timestamp_seconds 1767225600',
                                                   'dotfiles_sync_last_failed_timestamp_seconds 0',
                                                   'dotfiles_attention_items 0'])
        self.assertTrue((self.textfile / 'thermal.prom').exists(), 'the other collectors still wrote')

    def test_a_label_that_could_not_be_a_label_value_is_left_out(self):
        self.dotfiles_state(agents=('com.example.fine', 'com.example."quoted"\nlabel'))
        self.loaded('com.example.fine')
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.dotfiles_samples()[3:], ['dotfiles_launch_agent_last_exit_status{label="com.example.fine"} 0'])

    def test_a_smartctl_read_that_ignores_term_is_killed(self):
        apple, status = self.drive('apple-ssd-ap0512z')
        self.disks(('disk0', 500277792768, apple, status), ('disk4', 1, apple, status))
        (self.fake / 'deaf-disk4').touch()
        self.env.update(HOST_METRICS_SMARTCTL_TIMEOUT='1', HOST_METRICS_SMARTCTL_KILL_AFTER='1')
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 0, p.stderr)
        reader = int((self.fake / 'deaf-disk4.pid').read_text())
        with self.assertRaises(ProcessLookupError, msg='the read was left running'):
            os.kill(reader, 0)
        lines = self.textfile_lines('smart.prom')
        self.assertEqual(self.samples(lines, 'disk4'), ['smartctl_device_smartctl_exit_status{device="disk4"} 2'])
        self.assertIn('smartctl_device_percentage_used{device="disk0"} 7', lines, 'the other disk is still read')
        self.assertIn('smartctl did not finish reading disk4 within 1s', p.stderr)
        self.assertFalse((self.state / 'smartctl.disk4.pid').exists(), 'KILL ended it: nothing is left to track')

    def test_a_disk_whose_earlier_read_could_not_be_ended_gets_no_second_one(self):
        """A read stuck in the kernel outlives KILL. collect records it, and
        starts no other for that disk while it lives."""
        apple, status = self.drive('apple-ssd-ap0512z')
        self.disks(('disk0', 500277792768, apple, status), ('disk4', 1, apple, status))
        (self.fake / 'hang-disk4').touch()
        stuck = subprocess.Popen([str(self.bin / 'smartctl'), '/dev/disk4'], env=self.env,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(stuck.wait)
        self.addCleanup(stuck.kill)
        self.state.mkdir(parents=True, exist_ok=True)
        record = self.state / 'smartctl.disk4.pid'
        record.write_text(f'{stuck.pid}\n')
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f'an earlier smartctl (pid {stuck.pid}) is still reading disk4 and cannot be ended', p.stderr)
        # The stuck read is a call of its own, with the device alone.
        calls = (self.fake / 'smartctl-calls').read_text()
        self.assertIn('--log=error /dev/disk0', calls)
        self.assertNotIn('--log=error /dev/disk4', calls)
        self.assertEqual(self.samples(self.textfile_lines('smart.prom'), 'disk4'),
                         ['smartctl_device_smartctl_exit_status{device="disk4"} 2'])
        # The read returns at last: the next reading of the disk is a normal one.
        stuck.kill()
        stuck.wait()
        (self.fake / 'hang-disk4').unlink()
        (self.textfile / 'smart.prom').unlink()
        p = self.run_metrics('collect')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse(record.exists())
        self.assertIn('smartctl_device_percentage_used{device="disk4"} 7', self.textfile_lines('smart.prom'))

    def test_smart_waits_for_its_interval(self):
        apple, status = self.drive('apple-ssd-ap0512z')
        self.disks(('disk0', 1, apple, status))
        calls = lambda: (self.fake / 'smartctl-calls').read_text().splitlines()
        self.assertEqual(self.run_metrics('collect').returncode, 0)
        self.assertEqual(len(calls()), 1)
        self.assertEqual(self.run_metrics('collect').returncode, 0)
        self.assertEqual(len(calls()), 1, 'not again within the interval')
        earlier = time.time() - 290  # within the margin for a late run
        os.utime(self.textfile / 'smart.prom', (earlier, earlier))
        self.assertEqual(self.run_metrics('collect').returncode, 0)
        self.assertEqual(len(calls()), 2)

    def publish(self, name, port):
        (self.state / 'targets').mkdir(parents=True, exist_ok=True)
        (self.state / f'targets/{name}.json').write_text(f'[{{"targets": ["127.0.0.1:{port}"]}}]\n')

    def check(self):
        p = self.run_metrics('check')
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def test_check_wants_the_target_directory_and_exporters_where_their_settings_say(self):
        targets = self.state / 'targets'
        self.assertEqual(self.check(), {'state': 'drift', 'detail': f'no target directory {targets}'})
        p = self.run_metrics('converge')
        self.assertEqual(p.returncode, 0, p.stderr)
        ok = {'state': 'ok', 'detail': 'the target directory exists and each exporter listens where its setting says'}
        self.assertEqual(self.check(), ok, 'nothing running yet: launchd starts each exporter on its setting')
        self.publish('node-exporter', 9100)
        self.publish('macmon', 9101)
        self.assertEqual(self.check(), ok)
        self.env['HOST_METRICS_MACMON_PORT'] = '9301'
        self.assertEqual(self.check(), {'state': 'drift', 'detail': 'macmon listens on 127.0.0.1:9101, its setting says 127.0.0.1:9301'})

    def test_converge_restarts_a_moved_exporter_and_forgets_one_not_running(self):
        self.publish('node-exporter', 9100)
        self.publish('macmon', 9101)
        self.env.update(HOST_METRICS_NODE_EXPORTER_PORT='9200', HOST_METRICS_MACMON_PORT='9201')
        # launchd restarts the job, whose entry point publishes the new address.
        self.loaded('com.ashtonian.node-exporter', running=True)
        self.cli('launchctl', LAUNCHCTL_STUB.replace(
            'kickstart) [ -f "$dir/${3##*/}" ] || exit 113 ;;',
            'kickstart) [ -f "$dir/${3##*/}" ] || exit 113; '
            f'printf \'[{{"targets": ["127.0.0.1:9200"]}}]\\n\' > {self.state}/targets/node-exporter.json ;;'))
        p = self.run_metrics('converge')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f'kickstart -k gui/{os.getuid()}/com.ashtonian.node-exporter', self.launchctl_calls())
        self.assertFalse((self.state / 'targets/macmon.json').exists(), 'macmon is not loaded, so not running')
        self.assertEqual(self.check()['state'], 'ok', self.check())

    def test_status_shows_the_jobs_targets_and_textfile_ages(self):
        self.loaded('com.ashtonian.node-exporter', running=True)
        self.publish('node-exporter', 9100)
        self.textfile.mkdir(parents=True)
        (self.textfile / 'thermal.prom').write_text('macos_thermal_pressure_level 0\n')
        self.cli('curl', 'printf "# HELP x\\nx 1\\ny 2\\n"')
        p = self.run_metrics('status')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertRegex(p.stdout, r'com\.ashtonian\.node-exporter +running')
        self.assertRegex(p.stdout, r'com\.ashtonian\.macmon +not loaded')
        self.assertRegex(p.stdout, r'node-exporter +127\.0\.0\.1:9100, 2 samples')
        self.assertRegex(p.stdout, r'macmon +no target published')
        self.assertRegex(p.stdout, r'thermal\.prom +\d+s old')
        self.assertRegex(p.stdout, r'smart\.prom +absent')

    def test_the_collector_scrapes_where_the_entry_points_publish(self):
        fragment = self.FRAGMENT.read_text()
        for name in ('node-exporter', 'macmon'):
            self.assertIn(f'"${{env:HOME}}/.local/state/host-metrics/targets/{name}.json"', fragment)
        self.assertRegex(fragment, r'(?m)^      exporters: \[otlp_http/host\]$')
        self.assertRegex(OtelAgent.CONFIG.read_text(), r'(?m)^  otlp_http/host:$', 'config.yaml defines its exporter')

    def test_unknown_command_is_a_usage_error(self):
        self.assertEqual(self.run_metrics('bogus').returncode, 64)
