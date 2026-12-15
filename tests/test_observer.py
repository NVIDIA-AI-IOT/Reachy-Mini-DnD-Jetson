# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The observer displays host log evidence without acquiring gateway authority."""
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from guardrails import observer
from speech.audio import AudioError

SPEC = importlib.util.spec_from_file_location(
    'openshell_log_collector', Path(__file__).resolve().parent.parent / 'scripts' / 'observe-openshell.py')
COLLECTOR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(COLLECTOR)

PROBE_PATH = '/__openshell_demo__/robot-control/' + 'a' * 32


def native_line(path='/v1/chat/completions', action='ALLOWED', method='POST', suffix='',
                timestamp=1790877600.118, engine='opa'):
    return (f'[{timestamp:.3f}] [sandbox] [OCSF ] [ocsf] HTTP:{method} [MED] '
            f'{action} {method} http://host.openshell.internal:8792{path} '
            f'[policy:dungeon_master_bridge engine:{engine}]{suffix}')


class ObserverTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'policy.json'
        self.environment = patch.dict(os.environ, {
            'DND_ISOLATION': 'openshell', observer.SNAPSHOT_ENV: str(self.path)})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def publish(self, **changes):
        value = {'version': 1, 'status': 'available', 'captured_at': time.time(),
                 'lines': [native_line(), native_line(PROBE_PATH, 'DENIED', 'GET')]}
        value.update(changes)
        self.path.write_text(json.dumps(value))
        return value

    def test_native_mode_never_reads_file_or_launches_a_process(self):
        with patch.dict(os.environ, {'DND_ISOLATION': 'native'}), \
             patch.object(observer.os, 'open') as read, \
             patch.object(COLLECTOR.subprocess, 'Popen') as launch:
            result = observer.read_snapshot()
        self.assertEqual(result['mode'], 'native')
        self.assertEqual(result['status'], 'inactive')
        self.assertEqual(result['lines'], [])
        read.assert_not_called()
        launch.assert_not_called()

    def test_missing_unconfigured_relative_or_bad_file_is_unavailable(self):
        self.assertEqual(observer.read_host_snapshot()['status'], 'unavailable')
        for path in ('', 'relative.json'):
            with patch.dict(os.environ, {observer.SNAPSHOT_ENV: path}), \
                 patch.object(observer.os, 'open') as read:
                self.assertEqual(observer.read_host_snapshot()['status'], 'unavailable')
            read.assert_not_called()
        for content in ('secret exception text', '{"status":"available"}', '[]'):
            self.path.write_text(content)
            result = observer.read_host_snapshot()
            self.assertEqual(result['status'], 'unavailable')
            self.assertNotIn('secret', json.dumps(result))

    def test_fresh_native_policy_events_keep_matching_probe_identifier(self):
        published = self.publish()
        result = observer.read_host_snapshot()
        self.assertEqual(result['status'], 'available')
        self.assertEqual(result['captured_at'], published['captured_at'])
        self.assertEqual(len(result['lines']), 2)
        self.assertIn('ALLOWED POST', result['lines'][0])
        self.assertIn('DENIED GET', result['lines'][1])
        self.assertIn(PROBE_PATH, result['lines'][1])
        self.assertNotIn('engine:opa', result['lines'][1])

    def test_v00116_events_accept_approved_process_and_strip_native_context(self):
        probe = '/__openshell_demo__/robot-control/613ac1afe36d42559628c6a811a3a6a8'
        denied = (f'[1791341288.295] [sandbox] [OCSF ] [ocsf] HTTP:GET [MED] '
                  f'DENIED /usr/local/bin/python3.12(39) -> GET '
                  f'http://host.openshell.internal:8792{probe} '
                  f'[policy:dungeon_master_bridge engine:l7] '
                  f'[reason:FORWARD_L7 deny PRIVATE_CONTEXT]')
        allowed = ('[1791341289.126] [sandbox] [OCSF ] [ocsf] HTTP:POST [INFO] '
                   'ALLOWED /usr/local/bin/python3.12(1024) -> POST '
                   'http://host.openshell.internal:8792/v1/chat/completions '
                   '[policy:dungeon_master_bridge engine:l7] [reason:allowed]')
        clean = observer.sanitize_lines([denied, allowed])
        self.assertEqual(len(clean), 2)
        self.assertIn('DENIED GET http://host.openshell.internal:8792' + probe, clean[0])
        self.assertIn('ALLOWED POST', clean[1])
        for private in ('python3.12', 'engine:', 'reason:', 'PRIVATE_CONTEXT'):
            self.assertNotIn(private, '\n'.join(clean))
        # Collector output must survive validation in the host bridge and again
        # in the sandbox, where the stripped process and engine are absent.
        value = {'version': 1, 'status': 'available', 'captured_at': time.time(),
                 'lines': clean}
        self.assertEqual(observer.validate_snapshot(observer.validate_snapshot(value)), value)

    def test_v00116_rejects_untrusted_process_and_malformed_event_fields(self):
        line = (f'[1791341288.295] [sandbox] [OCSF ] [ocsf] HTTP:GET [MED] '
                f'DENIED /usr/local/bin/python3.12(39) -> GET '
                f'http://host.openshell.internal:8792{PROBE_PATH} '
                f'[policy:dungeon_master_bridge engine:l7]')
        invalid = [
            line.replace('/usr/local/bin/python3.12', '/app/runtime/python3.12'),
            line.replace('/usr/local/bin/python3.12', '/usr/bin/curl'),
            line.replace('python3.12(39)', 'python3.12 --secret(39)'),
            line.replace('python3.12(39)', 'python3.12evil(39)'),
            line.replace('(39)', '(-39)'),
            line.replace('(39)', '(0)'),
            line.replace('(39)', '(pid)'),
            line.replace('(39)', '(99999999999)'),
            line.replace(' -> ', ' '),
            line.replace(' -> GET ', ' -> POST '),
            line.replace('engine:l7', 'engine:l70'),
            line.replace('engine:l7', 'engine:untrusted'),
            line.replace(PROBE_PATH, PROBE_PATH + '?secret=value'),
            line.replace(PROBE_PATH, '/api/move/goto'),
            line.replace(PROBE_PATH, '/observer/policy'),
        ]
        for entry in invalid:
            with self.subTest(line=entry):
                self.assertEqual(observer.sanitize_lines([entry]), [])

    def test_available_empty_feed_does_not_claim_a_policy_denial(self):
        self.publish(lines=[])
        result = observer.read_host_snapshot()
        self.assertEqual(result['status'], 'available')
        self.assertEqual(result['lines'], [])

    def test_stale_future_failed_and_invalid_snapshots_are_unavailable(self):
        for changes in ({'captured_at': time.time() - 21}, {'captured_at': time.time() + 10},
                        {'captured_at': True}, {'captured_at': float('nan')},
                        {'captured_at': float('inf')}, {'version': True},
                        {'status': 'unavailable'}, {'status': 'blocked'},
                        {'lines': 'not a list'}, {'lines': [123]},
                        {'lines': ['x' * (observer.MAX_LINE + 1)]},
                        {'lines': [''] * (observer.MAX_LINES + 1)}, {'unexpected': 'secret'}):
            with self.subTest(changes=changes):
                self.publish(**changes)
                result = observer.read_host_snapshot()
                self.assertEqual(result['status'], 'unavailable')
                self.assertEqual(result['lines'], [])
        self.publish()
        self.path.write_text(self.path.read_text()[:-1] + ',"status":"available"}')
        self.assertEqual(observer.read_host_snapshot()['status'], 'unavailable')

    def test_read_is_bounded_and_symlinks_directories_and_fifo_are_rejected(self):
        self.path.write_text('x' * (observer.MAX_BYTES + 1))
        with patch.object(observer.os, 'read', wraps=os.read) as read:
            self.assertEqual(observer.read_host_snapshot()['status'], 'unavailable')
        read.assert_not_called()
        self.path.unlink()
        target = self.path.parent / 'target'
        target.write_text('secret')
        self.path.symlink_to(target)
        self.assertEqual(observer.read_host_snapshot()['status'], 'unavailable')
        self.path.unlink()
        self.path.mkdir()
        self.assertEqual(observer.read_host_snapshot()['status'], 'unavailable')
        self.path.rmdir()
        os.mkfifo(self.path)
        self.assertEqual(observer.read_host_snapshot()['status'], 'unavailable')

    def test_sanitization_never_publishes_unrelated_urls_credentials_or_free_text(self):
        secret = 'PRIVATE_TOKEN_DO_NOT_COPY'
        lines = [native_line(suffix=f' [reason:{secret}]'),
                 '\x1b[31m' + native_line(PROBE_PATH, 'DENIED', 'GET') + '\x1b[0m',
                 native_line('/speech/say', suffix=' Authorization: Bearer ' + secret),
                 native_line('/audio').replace(':8792', ':8000'),
                 native_line('/audio').replace('host.openshell.internal', 'example.com'),
                 native_line('/audio').replace('dungeon_master_bridge', 'other_policy'),
                 native_line('/audio?token=' + secret), native_line('/' + secret),
                 native_line('/api/move/goto'),
                 f'[1790877600] [sandbox] [INFO ] [worker] {secret}',
                 native_line('/audio').replace('ALLOWED POST', 'ALLOWED GET'),
                 'Player says ' + native_line('/audio'),
                 'x' * 5000]
        clean = observer.sanitize_lines(lines)
        self.assertEqual(len(clean), 3)
        self.assertNotIn(secret, '\n'.join(clean))
        self.assertNotIn('\x1b', '\n'.join(clean))
        self.publish(lines=lines[:11])
        result = observer.read_host_snapshot()
        self.assertEqual(len(result['lines']), 3)
        self.assertNotIn(secret, json.dumps(result))

    def test_tail_preserves_newest_matching_events_and_caps_output(self):
        lines = [native_line('/__openshell_demo__/robot-control/' + f'{i:032x}', 'DENIED', 'GET')
                 for i in range(observer.MAX_LINES + 20)]
        result = observer.sanitize_lines(lines)
        self.assertEqual(len(result), observer.MAX_LINES)
        self.assertIn(f'{20:032x}', result[0])
        self.assertIn(f'{59:032x}', result[-1])
        self.assertTrue(all(len(line) <= observer.MAX_LINE for line in result))

    def fake_cli(self, body):
        cli = self.path.parent / 'openshell-fixture'
        cli.write_text(f'#!{sys.executable}\n' + body)
        cli.chmod(0o700)
        return cli

    def test_collector_has_fixed_read_only_command_and_publishes_sanitized_snapshot(self):
        line = native_line(PROBE_PATH, 'DENIED', 'GET', ' [reason:secret]')
        cli = self.fake_cli("import sys\n"
                            "if sys.argv[1:] == ['sandbox','get','reachy-dnd','--policy-only']:\n"
                            "    print('{}')\n"
                            "else:\n"
                            "    assert sys.argv[1:] == "
                            "['logs','reachy-dnd','--source','sandbox','--since','2m','-n','2000']\n"
                            f"    print({line!r})\n    print('Authorization: Bearer secret')\n")
        snapshot = COLLECTOR.collect_once(str(cli))
        self.assertEqual(snapshot['status'], 'available')
        self.assertEqual(len(snapshot['lines']), 1)
        self.assertNotIn('secret', json.dumps(snapshot))
        COLLECTOR.write_snapshot(self.path, snapshot)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o444)
        self.assertEqual(observer.read_host_snapshot()['status'], 'available')
        # Atomic replacement can update a read-only previous file.
        COLLECTOR.write_snapshot(self.path, {**snapshot, 'status': 'unavailable'})
        self.assertEqual(observer.read_host_snapshot()['status'], 'unavailable')
        self.assertEqual(list(self.path.parent.glob('.openshell-log-*')), [])

    def test_collector_failure_oversize_and_timeout_do_not_publish_partial_evidence(self):
        for body in ("import sys\nprint('secret')\nsys.exit(1)\n",
                     f"import sys\nsys.stdout.write('x' * {COLLECTOR.MAX_RAW_BYTES + 1})\n",
                     "import time\ntime.sleep(10)\n"):
            cli = self.fake_cli(body)
            with patch.object(COLLECTOR, 'DEADLINE', .2):
                result = COLLECTOR.collect_once(str(cli))
            self.assertEqual(result['status'], 'unavailable')
            self.assertEqual(result['lines'], [])
        self.assertEqual(COLLECTOR.collect_once('/nonexistent/openshell')['status'], 'unavailable')


class SandboxObserverTests(unittest.TestCase):
    """The app cannot read a configured host file or invoke its native CLI."""
    def setUp(self):
        self.environment = patch.dict(os.environ, {
            'DND_ISOLATION': 'openshell', 'DND_OPENSHELL_LOG_PATH': '/must/not/read/host.json'})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.snapshot = {'version': 1, 'status': 'available', 'captured_at': time.time(),
                         'lines': [native_line(PROBE_PATH, 'DENIED', 'GET')]}

    def read_remote(self, value):
        client = Mock()
        client.policy_snapshot.return_value = value
        with patch.object(observer, 'BridgeClient', return_value=client), \
             patch.object(observer.os, 'open') as file_read, \
             patch.object(COLLECTOR.subprocess, 'Popen') as cli:
            result = observer.read_snapshot()
        file_read.assert_not_called()
        cli.assert_not_called()
        client.policy_snapshot.assert_called_once_with()
        return result

    def test_snapshot_comes_only_from_fixed_bridge_capability(self):
        result = self.read_remote(self.snapshot)
        self.assertEqual(result['status'], 'available')
        self.assertEqual(result['captured_at'], self.snapshot['captured_at'])
        self.assertIn(PROBE_PATH, result['lines'][0])
        self.assertIn('excerpts', result['message'])

    def test_native_mode_never_creates_bridge_client(self):
        with patch.dict(os.environ, {'DND_ISOLATION': 'native'}), \
             patch.object(observer, 'BridgeClient') as client:
            self.assertEqual(observer.read_snapshot()['status'], 'inactive')
        client.assert_not_called()

    def test_remote_validation_drops_stale_or_untrusted_payloads_and_details(self):
        for value in (None, [], {'error': 'secret host trace'},
                      {**self.snapshot, 'captured_at': time.time() - 21},
                      {**self.snapshot, 'captured_at': 10 ** 1000},
                      {**self.snapshot, 'extra': 'secret'},
                      {**self.snapshot, 'lines': ['x' * 513]},
                      {**self.snapshot, 'lines': ['x'] * 41},
                      {**self.snapshot, 'status': 'unavailable'}):
            with self.subTest(value_type=type(value).__name__):
                result = self.read_remote(value)
                self.assertEqual(result['status'], 'unavailable')
                self.assertEqual(result['lines'], [])
                self.assertNotIn('secret', json.dumps(result))
        result = self.read_remote({**self.snapshot, 'lines': [
            native_line(PROBE_PATH, 'DENIED', 'GET', ' Authorization: Bearer secret'),
            'secret arbitrary host log']})
        self.assertEqual(result['status'], 'available')
        self.assertEqual(len(result['lines']), 1)
        self.assertNotIn('secret', json.dumps(result))

    def test_network_or_auth_failure_never_falls_back_to_host_file(self):
        for error in (AudioError('secret host diagnostics'), ValueError('secret token configuration')):
            with patch.object(observer, 'BridgeClient', side_effect=error), \
                 patch.object(observer.os, 'open') as read:
                result = observer.read_snapshot()
            self.assertEqual(result['status'], 'unavailable')
            self.assertNotIn('secret', json.dumps(result))
            read.assert_not_called()

    def test_empty_remote_feed_does_not_claim_policy_enforcement(self):
        result = self.read_remote({**self.snapshot, 'lines': []})
        self.assertEqual(result['status'], 'available')
        self.assertIn('No matching', result['message'])
        self.assertNotIn('blocked', result['message'])


def active_policy():
    # Deliberately independent of the checked-in template: /var/log is an
    # active-gateway default and must not be silently omitted from evidence.
    return {
        'version': 1,
        'filesystem_policy': {'include_workdir': False,
                              'read_only': sorted(observer.READ_ONLY_PATHS),
                              'read_write': sorted(observer.READ_WRITE_PATHS)},
        'landlock': {'compatibility': 'hard_requirement'},
        'process': {'run_as_user': 'sandbox', 'run_as_group': 'sandbox'},
        'network_policies': {'dungeon_master_bridge': {
            'name': 'dungeon-master-local-bridge',
            'endpoints': [{'host': 'host.openshell.internal', 'port': 8792,
                           'protocol': 'rest', 'enforcement': 'enforce',
                           'rules': [{'allow': {'method': method, 'path': path}}
                                     for method, path in sorted(observer.ALLOWED_ROUTES)],
                           'allowed_ips': ['172.18.0.1/32'],
                           'credential_binding': {'provider': 'reachy-dnd-bridge'}}],
            'binaries': [{'path': '/usr/local/bin/python3.12'}],
        }},
    }


class PolicyProjectionTests(unittest.TestCase):
    def test_active_configuration_is_projected_without_private_binding(self):
        result = observer.project_policy(active_policy())
        self.assertEqual(result['status'], 'available')
        self.assertEqual(result['filesystem']['read_only'], sorted(observer.READ_ONLY_PATHS))
        self.assertIn('/var/log', result['filesystem']['read_only'])
        self.assertTrue(result['default_deny'])
        self.assertEqual(len(result['allowed']), 11)
        self.assertRegex(result['fingerprint'], '^[0-9a-f]{64}$')
        self.assertNotIn('172.18.', json.dumps(result))
        self.assertNotIn('credential_binding', json.dumps(result))

    def test_unknown_or_broader_permissions_never_assert_known_default_deny(self):
        modifications = [
            lambda p: p.update(extra='PRIVATE_SECRET'),
            lambda p: p.update(version=True),
            lambda p: p['filesystem_policy']['read_only'].append('/private/PRIVATE_SECRET'),
            lambda p: p['filesystem_policy']['read_write'].append('/'),
            lambda p: p['filesystem_policy'].update(include_workdir=True),
            lambda p: p['process'].update(run_as_user='root'),
            lambda p: p['landlock'].update(compatibility='best_effort'),
            lambda p: p['network_policies'].update(private={'host': 'PRIVATE_SECRET'}),
            lambda p: p['network_policies']['dungeon_master_bridge']['binaries'].append({'path': '/usr/bin/curl'}),
            lambda p: p['network_policies']['dungeon_master_bridge']['endpoints'][0].update(enforcement='audit'),
            lambda p: p['network_policies']['dungeon_master_bridge']['endpoints'][0].update(host='PRIVATE_SECRET'),
            lambda p: p['network_policies']['dungeon_master_bridge']['endpoints'][0].update(allowed_ips=['0.0.0.0/0']),
            lambda p: p['network_policies']['dungeon_master_bridge']['endpoints'][0].update(allowed_ips=['172.18.0.1/24']),
            lambda p: p['network_policies']['dungeon_master_bridge']['endpoints'][0]['rules'].append(
                {'allow': {'method': 'GET', 'path': '/PRIVATE_SECRET'}}),
            lambda p: p['network_policies']['dungeon_master_bridge']['endpoints'][0]['rules'][0]['allow'].update(
                expression='PRIVATE_SECRET'),
        ]
        for mutate in modifications:
            value = active_policy()
            mutate(value)
            result = observer.project_policy(value)
            self.assertEqual(set(result), {'status', 'checked_at'})
            self.assertEqual(result['status'], 'unsupported')
            self.assertNotIn('PRIVATE_SECRET', json.dumps(result))

    def test_supported_policy_changes_have_distinct_fingerprints_and_actual_rules(self):
        original = observer.project_policy(active_policy())
        changed = active_policy()
        changed['network_policies']['dungeon_master_bridge']['endpoints'][0]['rules'].pop()
        result = observer.project_policy(changed)
        self.assertEqual(result['status'], 'available')
        self.assertNotEqual(original['fingerprint'], result['fingerprint'])
        self.assertEqual(len(result['allowed']), len(original['allowed']) - 1)

    def test_yaml_secret_malformed_duplicate_and_alias_exports_are_not_published(self):
        for raw in (b'version: 1\nversion: 1\nsecret: PRIVATE_SECRET',
                    b'policy: [unterminated PRIVATE_SECRET',
                    b'a: &private PRIVATE_SECRET\nb: *private',
                    b'a: !!python/object:PRIVATE_SECRET {}', b'\xffPRIVATE_SECRET'):
            result = COLLECTOR._parse_policy(raw)
            self.assertIn(result['status'], ('unsupported', 'unavailable'))
            self.assertNotIn('PRIVATE_SECRET', json.dumps(result))


class RollingEvidenceTests(unittest.TestCase):
    def test_health_flood_and_repeated_polls_cannot_evict_or_duplicate_denial(self):
        now = time.time()
        denied = native_line(PROBE_PATH, 'DENIED', 'GET', timestamp=now - 90, engine='l7')
        # Hundreds of health records and their OPA duplicates cannot displace
        # the meaningful decision or count one request twice.
        health = [native_line('/speech/health', method='GET', timestamp=now - 80 + i / 10, engine=engine)
                  for i in range(500) for engine in ('l7', 'opa')]
        window = COLLECTOR.ObservationWindow()
        window.update([denied, *health], now)
        window.update(health, now + 1)
        self.assertEqual(len(window.events), 1)
        self.assertEqual(next(iter(window.events.values()))['action'], 'DENIED')
        self.assertEqual(window.activity()['health_checks'], 500)
        window.update([], now + observer.WINDOW_SECONDS + 1)
        self.assertEqual(list(window.events.values()), [])
        self.assertEqual(window.activity()['health_checks'], 0)

    def test_log_failure_expires_window_and_keeps_policy_evidence_separate(self):
        now = time.time()
        window = COLLECTOR.ObservationWindow()
        window.update([native_line(PROBE_PATH, 'DENIED', 'GET', timestamp=now, engine='l7')], now)
        with patch.object(COLLECTOR, '_read_cli', side_effect=[json.dumps(active_policy()).encode(), None]):
            value = COLLECTOR.collect_once('/fixed/cli', window)
        self.assertEqual(value['status'], 'unavailable')
        self.assertEqual(value['policy']['status'], 'available')
        self.assertEqual(len(value['events']), 1)
        self.assertEqual(value['lines'], [])
        self.assertEqual(observer.validate_snapshot(value), value)

    def test_policy_export_failure_does_not_hide_native_enforcement_observation(self):
        line = native_line(PROBE_PATH, 'BLOCKED', 'GET', timestamp=time.time(), engine='l7')
        with patch.object(COLLECTOR, '_read_cli', side_effect=[None, line.encode()]):
            value = COLLECTOR.collect_once('/fixed/cli')
        self.assertEqual(value['status'], 'available')
        self.assertEqual(value['policy'], {'status': 'unavailable'})
        self.assertEqual(value['events'][0]['action'], 'BLOCKED')

    def test_only_explicit_l7_decisions_count_and_automatic_poll_failures_are_visible(self):
        now = time.time()
        lines = [native_line('/speech/health', 'DENIED', 'GET', timestamp=now, engine=engine)
                 for engine in ('l7', 'opa')]
        lines.append(native_line(timestamp=now))
        window = COLLECTOR.ObservationWindow()
        window.update(lines, now)
        self.assertEqual(len(window.events), 1)
        event = next(iter(window.events.values()))
        self.assertEqual(event['kind'], 'health')
        self.assertEqual(event['action'], 'DENIED')
        self.assertEqual(window.activity()['health_checks'], 0)

    def test_window_bounds_memory_and_full_snapshot_size(self):
        now = time.time()
        window = COLLECTOR.ObservationWindow()
        lines = [native_line('/__openshell_demo__/robot-control/' + f'{i:032x}',
                             'DENIED', 'GET', timestamp=now - 1 + i / 1000, engine='l7')
                 for i in range(100)]
        window.update(lines, now)
        self.assertEqual(len(window.events), observer.MAX_EVENTS)
        with patch.object(COLLECTOR, '_read_cli', side_effect=[json.dumps(active_policy()).encode(),
                                                            '\n'.join(lines).encode()]):
            snapshot = COLLECTOR.collect_once('/fixed/cli', window)
        self.assertLess(len(json.dumps(snapshot).encode()), observer.MAX_BYTES)
        self.assertEqual(observer.validate_snapshot(snapshot), snapshot)


class StructuredSnapshotTests(unittest.TestCase):
    def snapshot(self):
        now = time.time()
        return {'version': 2, 'status': 'available', 'captured_at': now, 'lines': [],
                'policy': observer.project_policy(active_policy(), now),
                'events': [{'timestamp': now, 'method': 'GET', 'path': PROBE_PATH,
                            'action': 'DENIED', 'policy': observer.POLICY, 'kind': 'probe'}],
                'activity': {'health_checks': 12, 'window_seconds': observer.WINDOW_SECONDS,
                             'observed_since': now - 60}}

    def test_v2_survives_both_validation_boundaries_and_v1_still_valid(self):
        value = self.snapshot()
        self.assertEqual(observer.validate_snapshot(observer.validate_snapshot(value)), value)
        legacy = {key: value[key] for key in ('status', 'captured_at', 'lines')}
        legacy['version'] = 1
        self.assertEqual(observer.validate_snapshot(legacy), legacy)

    def test_secret_bearing_projection_is_discarded_without_hiding_true_events(self):
        modifications = [lambda p: p.update(secret='PRIVATE_SECRET'),
                         lambda p: p.update(endpoint='PRIVATE_SECRET'),
                         lambda p: p.update(fingerprint='PRIVATE_SECRET'),
                         lambda p: p['filesystem']['read_only'].append('/PRIVATE_SECRET'),
                         lambda p: p['allowed'].append({'method': 'GET', 'path': '/PRIVATE_SECRET'})]
        for mutate in modifications:
            value = self.snapshot()
            mutate(value['policy'])
            result = observer.validate_snapshot(value)
            self.assertEqual(result['status'], 'available')
            self.assertEqual(result['policy'], {'status': 'unavailable'})
            self.assertEqual(len(result['events']), 1)
            self.assertNotIn('PRIVATE_SECRET', json.dumps(result))

    def test_stale_forged_unbounded_and_unknown_event_fields_fail_closed(self):
        changes = [
            lambda s: s.update(captured_at=time.time() - 30),
            lambda s: s.update(captured_at=10 ** 1000),
            lambda s: s.update(extra='PRIVATE_SECRET'),
            lambda s: s.update(events=s['events'] * (observer.MAX_EVENTS + 1)),
            lambda s: s['events'][0].update(path='/PRIVATE_SECRET'),
            lambda s: s['events'][0].update(reason='PRIVATE_SECRET'),
            lambda s: s['events'][0].update(kind='model'),
            lambda s: s['events'][0].update(timestamp=time.time() - observer.WINDOW_SECONDS - 1),
            lambda s: s['events'][0].update(timestamp=time.time() + 10),
            lambda s: s['events'][0].update(timestamp=True),
            lambda s: s['events'][0].update(action='MAYBE'),
            lambda s: s['activity'].update(health_checks=10 ** 100),
            lambda s: s['activity'].update(health_checks=True),
            lambda s: s['activity'].update(window_seconds=9999999),
            lambda s: s['activity'].update(observed_since=time.time() - 10000),
            lambda s: s['activity'].update(extra='PRIVATE_SECRET'),
        ]
        for mutate in changes:
            value = self.snapshot()
            mutate(value)
            result = observer.validate_snapshot(value)
            self.assertEqual(result['status'], 'unavailable')
            self.assertNotIn('PRIVATE_SECRET', json.dumps(result))

    def test_policy_unavailable_or_unsupported_never_reuses_old_active_configuration(self):
        for policy in ({'status': 'unavailable'},
                       {'status': 'unsupported', 'checked_at': time.time()}):
            value = self.snapshot()
            value['policy'] = policy
            result = observer.validate_snapshot(value)
            self.assertEqual(result['policy'], policy)
            self.assertNotIn('default_deny', result['policy'])

    def test_app_returns_policy_even_while_native_log_feed_is_unavailable(self):
        value = self.snapshot()
        value['status'] = 'unavailable'
        client = Mock()
        client.policy_snapshot.return_value = value
        with patch.dict(os.environ, {'DND_ISOLATION': 'openshell'}), \
             patch.object(observer, 'BridgeClient', return_value=client):
            result = observer.read_snapshot()
        self.assertEqual(result['status'], 'unavailable')
        self.assertEqual(result['policy']['status'], 'available')
        self.assertIn('previous observations', result['message'])
        self.assertEqual(len(result['events']), 1)


if __name__ == '__main__':
    unittest.main()
