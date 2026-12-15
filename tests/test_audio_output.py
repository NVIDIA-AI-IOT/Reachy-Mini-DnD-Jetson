# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Host speaker choice with fixture mixers and isolated persistence; no audio."""
import hashlib
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from speech import output


REACHY = 'alsa_output.usb-Pollen_Robotics_Reachy_Mini_Audio_100025-00.analog-stereo'
SPEAKER = 'alsa_output.usb-Acme_Desk_Speaker_1234-00.analog-stereo'
SECOND = 'desk-usb-dac'


def identity(name):
    return 'usb:' + hashlib.sha256(name.encode()).hexdigest()


def sink(name, label, bus=None, **properties):
    if bus is not None:
        properties['device.bus'] = bus
    return {'name': name, 'description': label, 'properties': properties}


class OutputTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'runtime/audio-output.json'
        path_patch = patch.object(output, 'SELECTION_PATH', self.path)
        path_patch.start()
        self.addCleanup(path_patch.stop)
        self.devices = [sink(REACHY, 'Reachy Mini Audio', 'usb'),
                        sink(SPEAKER, 'Desk speaker', 'usb'), sink(SECOND, 'Second USB DAC', 'usb')]
        mixer_patch = patch.object(output.subprocess, 'run', side_effect=self.mixer)
        self.run = mixer_patch.start()
        self.addCleanup(mixer_patch.stop)

    def mixer(self, command, **kwargs):
        self.assertEqual(command, ['pactl', '--format=json', 'list', 'sinks'])
        self.assertTrue(kwargs['check'])
        self.assertEqual(kwargs['timeout'], 2)
        self.assertEqual(kwargs['env']['LC_ALL'], 'C')
        self.assertNotIn('shell', kwargs)
        return subprocess.CompletedProcess(command, 0, json.dumps(self.devices), '')

    def test_fresh_selection_is_reachy_without_querying_devices_or_writing(self):
        self.assertEqual(output.selection_id(), 'reachy')
        self.assertEqual(output.selected_output(), {'id': 'reachy', 'kind': 'reachy'})
        self.run.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_inventory_has_only_usb_devices_and_reachy_without_exposing_sink_names(self):
        self.devices.extend([
            sink('alsa_output.pci-0000_00_1f.3.analog-stereo', 'Default built-in audio', 'pci'),
            sink('alsa_output.usb-dock.hdmi-stereo', 'USB HDMI audio', 'usb'),
            sink('bluez_output.00_11_22', 'Bluetooth speaker', 'usb'),
            sink('tunnel.remote-default', 'Remote speaker', 'usb'),
            sink('remote-output', 'Network output', 'usb', **{'device.api': 'raop'}),
            sink('alsa_output.usb-echo', 'Virtual echo output', 'usb', **{'node.virtual': 'true'}),
            sink('internal-usb', 'Built-in microphone speaker', 'usb', **{'device.form_factor': 'internal'}),
            sink('renamed-reachy', 'Reachy Mini Audio', 'usb'),
        ])
        state = output.list_outputs()
        self.assertEqual(state, {'selected': 'reachy', 'outputs': [
            {'id': 'reachy', 'label': 'Reachy Mini'},
            {'id': identity(SPEAKER), 'label': 'Desk speaker'},
            {'id': identity(SECOND), 'label': 'Second USB DAC'}]})
        self.assertNotIn(SPEAKER, json.dumps(state))
        self.assertNotIn(SECOND, json.dumps(state))
        self.assertFalse(self.path.exists())

    def test_large_inventory_is_bounded_with_selected_device_visible(self):
        self.devices = [sink(f'usb-device-{index:02}', '🔊' * 95 + f'{index:02}', 'usb') for index in range(70)]
        last = self.devices[-1]['name']
        state = output.select_output(identity(last))
        self.assertEqual(len(state['outputs']), output.MAX_USB_OUTPUTS + 1)
        self.assertIn(identity(last), {item['id'] for item in state['outputs']})
        self.assertIn('Showing 32', state['error'])
        self.assertLess(len(json.dumps(state).encode()), 65536)
        self.assertEqual(output.selected_output()['sink'], last)

    def test_usb_name_fallback_and_bus_property_both_work_without_default_sink_lookup(self):
        self.devices = [sink(SPEAKER, 'Name-only speaker'), sink(SECOND, 'Bus-only speaker', 'usb')]
        state = output.list_outputs()
        self.assertEqual({item['id'] for item in state['outputs']}, {'reachy', identity(SPEAKER), identity(SECOND)})
        self.run.assert_called_once()

    def test_display_labels_strip_controls_and_format_characters_and_are_bounded(self):
        self.devices = [sink(SPEAKER, 'Desk\x00\n\u202eSpeaker ' + 'a' * 150, 'usb')]
        label = output.list_outputs()['outputs'][1]['label']
        self.assertEqual(len(label), 100)
        self.assertTrue(label.startswith('Desk Speaker '))
        self.assertNotIn('\x00', label)
        self.assertNotIn('\u202e', label)

    def test_malformed_sink_entries_do_not_become_choices(self):
        self.devices = [None, [], 4, {'name': None}, sink(SPEAKER + '\nextra', 'Invalid name', 'usb'),
                        sink(SECOND, 'Valid speaker', 'usb', **{'device.api': [], 'node.virtual': {}})]
        self.assertEqual(output.list_outputs()['outputs'], [
            {'id': 'reachy', 'label': 'Reachy Mini'}, {'id': identity(SECOND), 'label': 'Valid speaker'}])

    def test_selection_is_private_atomic_and_resolves_exact_current_sink(self):
        choice = identity(SPEAKER)
        result = output.select_output(choice)
        self.assertEqual(result['selected'], choice)
        self.assertEqual(output.selected_output(), {'id': choice, 'kind': 'usb', 'sink': SPEAKER})
        self.assertEqual(json.loads(self.path.read_text()), {'version': 1, 'selected': choice})
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(list(self.path.parent.glob('.audio-output-*.tmp')), [])
        # The worker is another process: it reads the persisted ID, with no
        # mixer access needed until it actually starts a new spoken reply.
        script = ('from pathlib import Path; import sys; from speech import output; '
                  'output.SELECTION_PATH=Path(sys.argv[1]); print(output.selection_id())')
        # Use Popen directly: subprocess.run is our discovery fixture above.
        process = subprocess.Popen([sys.executable, '-c', script, str(self.path)],
                                   cwd=output.ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        stdout, stderr = process.communicate(timeout=5)
        self.assertEqual(process.returncode, 0, stderr)
        self.assertEqual(stdout.strip(), choice)

    def test_unplugged_selection_is_retained_and_never_falls_back(self):
        choice = identity(SPEAKER)
        output.select_output(choice)
        before = self.path.read_bytes()
        self.devices = [sink(REACHY, 'Reachy Mini Audio', 'usb'), sink(SECOND, 'Other USB speaker', 'usb')]
        state = output.list_outputs()
        self.assertEqual(state['selected'], choice)
        self.assertIn('unavailable', state['error'])
        self.assertNotIn(choice, {item['id'] for item in state['outputs']})
        with self.assertRaises(output.OutputError) as error:
            output.selected_output()
        self.assertEqual(error.exception.status, 503)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(output.selection_id(), choice)
        self.devices.append(sink(SPEAKER, 'Reconnected with changed display name', 'usb'))
        self.assertEqual(output.selected_output()['sink'], SPEAKER)

    def test_raw_sink_urls_paths_and_malformed_ids_are_rejected_before_discovery_or_write(self):
        for invalid in (SPEAKER, '/dev/snd/pcmC1D0p', 'http://other/speaker', 'usb:' + 'a' * 63,
                        'usb:' + 'g' * 64, None, True, {}, 'reachy\n', 'default'):
            with self.subTest(invalid=invalid), self.assertRaises(output.OutputError) as caught:
                output.select_output(invalid)
            self.assertEqual(caught.exception.status, 400)
        self.run.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_well_formed_unknown_id_does_not_change_the_saved_choice(self):
        output.select_output(identity(SPEAKER))
        before = self.path.read_bytes()
        with self.assertRaises(output.OutputError) as caught:
            output.select_output(identity('not-connected'))
        self.assertEqual(caught.exception.status, 503)
        self.assertEqual(self.path.read_bytes(), before)

    def test_discovery_failure_still_offers_reachy_and_allows_selecting_it(self):
        output.select_output(identity(SPEAKER))
        self.run.side_effect = subprocess.TimeoutExpired('pactl secret args', 2)
        state = output.list_outputs()
        self.assertEqual(state['selected'], identity(SPEAKER))
        self.assertEqual(state['outputs'], [{'id': 'reachy', 'label': 'Reachy Mini'}])
        self.assertIn('could not be listed', state['error'])
        self.assertNotIn('secret args', state['error'])
        with self.assertRaises(output.OutputError):
            output.selected_output()
        result = output.select_output('reachy')
        self.assertEqual(result['selected'], 'reachy')
        self.assertIn('error', result)
        self.run.reset_mock()
        self.assertEqual(output.selected_output(), {'id': 'reachy', 'kind': 'reachy'})
        self.run.assert_not_called()

    def test_malformed_or_oversized_inventory_becomes_a_controlled_error(self):
        for raw in ('null', '{}', 'invalid-json', ' ' * (1024 * 1024 + 1)):
            with self.subTest(raw=raw[:20]):
                self.run.side_effect = None
                self.run.return_value = subprocess.CompletedProcess([], 0, raw, '')
                state = output.list_outputs()
                self.assertEqual(state['selected'], 'reachy')
                self.assertEqual(state['outputs'], [{'id': 'reachy', 'label': 'Reachy Mini'}])
                self.assertIn('error', state)

    def test_corrupt_saved_selection_fails_closed_and_can_be_repaired(self):
        self.path.parent.mkdir()
        for contents in ('{}', 'null', '{broken', json.dumps({'version': True, 'selected': 'reachy'}),
                         json.dumps({'version': 1, 'selected': SPEAKER}), ' ' * 4097):
            with self.subTest(contents=contents[:40]):
                self.path.write_text(contents)
                self.assertIsNone(output.list_outputs()['selected'])
                with self.assertRaises(output.OutputError):
                    output.selected_output()
                with self.assertRaises(output.OutputError):
                    output.selection_id()
        output.select_output('reachy')
        self.assertEqual(output.selection_id(), 'reachy')

    def test_failed_replace_preserves_previous_selection_and_removes_temporary_file(self):
        output.select_output(identity(SPEAKER))
        before = self.path.read_bytes()
        with patch.object(output.os, 'replace', side_effect=OSError('private storage details')):
            with self.assertRaises(output.OutputError) as caught:
                output.select_output('reachy')
        self.assertNotIn('private storage details', str(caught.exception))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.glob('.audio-output-*.tmp')), [])

    def test_concurrent_selection_writes_are_atomic_for_an_independent_reader(self):
        choices = ['reachy', identity(SPEAKER)]
        output.select_output('reachy')
        barrier = threading.Barrier(3)
        done = threading.Event()
        errors = []
        def writer(choice):
            try:
                barrier.wait(timeout=2)
                for _ in range(12):
                    output.select_output(choice)
            except BaseException as exc:
                errors.append(exc)
        def reader():
            try:
                barrier.wait(timeout=2)
                while not done.is_set():
                    value = json.loads(self.path.read_text())
                    if value != {'version': 1, 'selected': value.get('selected')} or value['selected'] not in choices:
                        raise AssertionError('Reader saw invalid or partial selection')
                    time.sleep(.001)
            except BaseException as exc:
                errors.append(exc)
        threads = [threading.Thread(target=writer, args=(choice,)) for choice in choices]
        watcher = threading.Thread(target=reader)
        for thread in [*threads, watcher]:
            thread.start()
        try:
            for thread in threads:
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive(), 'Selection writer did not finish')
        finally:
            done.set()
            watcher.join(timeout=2)
        self.assertFalse(watcher.is_alive())
        self.assertEqual(errors, [])
        self.assertIn(output.selection_id(), choices)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)


if __name__ == '__main__':
    unittest.main()
