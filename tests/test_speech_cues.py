# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fixed presentation cues survive the trusted speech path and cancel with games."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from guardrails.bridge import Bridge, BridgeError
from guardrails.client import RemoteSpeech
from speech.scripts import worker
from tests.test_speech_reliability import fake_speech, pending


class LocalBridgeClient:
    def __init__(self, bridge):
        self.bridge = bridge
        self.calls = []

    def request(self, path, body=None, **kwargs):
        self.calls.append((path, body))
        return self.bridge.dispatch('GET' if body is None else 'POST', path, body)


class SpeechCueTests(unittest.TestCase):
    def test_welcome_normal_and_victory_cross_each_boundary_in_order(self):
        with fake_speech() as (native, _), patch.object(worker, 'event'):
            bridge = Bridge('fixture-token-longer-than-thirty-two-characters', speech=native)
            remote = RemoteSpeech(LocalBridgeClient(bridge))
            self.assertTrue(remote.cancel('adventure'))
            for cue, text in [('welcome', 'Welcome, adventurers.'),
                              ('speaking', 'A gate stands before you.'),
                              ('victory', 'Mira wins!')]:
                self.assertTrue(remote.say('adventure', text, cue=cue))
            commands = worker.Commands()
            for command in pending(native):
                commands.accept(command)
            jobs = [commands.jobs.get_nowait() for _ in range(3)]
            self.assertEqual([(job[2], job[3]) for job in jobs], [
                ('Welcome, adventurers.', 'welcome'),
                ('A gate stands before you.', 'speaking'),
                ('Mira wins!', 'victory')])
            self.assertTrue(all(job[:2] == (commands.generation, 'adventure') for job in jobs))

    def test_reset_discards_pending_celebration_and_rejects_late_old_cues(self):
        with fake_speech() as (native, _), patch.object(worker, 'event'):
            remote = RemoteSpeech(LocalBridgeClient(Bridge(
                'fixture-token-longer-than-thirty-two-characters', speech=native)))
            remote.cancel('old')
            remote.say('old', 'Old winner.', cue='victory')
            remote.cancel('new')
            self.assertFalse(remote.say('old', 'Late old winner.', cue='victory'))
            self.assertTrue(remote.say('new', 'Welcome again.', cue='welcome'))
            commands = worker.Commands()
            for command in pending(native):
                commands.accept(command)
            generation, session, text, cue = commands.jobs.get_nowait()
            self.assertEqual((session, text, cue), ('new', 'Welcome again.', 'welcome'))
            commands.accept({'cmd': 'say', 'session_id': 'new', 'text': 'Winner.', 'cue': 'victory'})
            commands.accept({'cmd': 'cancel', 'session_id': 'next'})
            self.assertNotEqual(generation, commands.generation)
            self.assertTrue(commands.jobs.empty())

    def test_invalid_cues_never_queue_or_cancel_an_adventure(self):
        with fake_speech() as (native, _), patch.object(worker, 'event'):
            bridge = Bridge('fixture-token-longer-than-thirty-two-characters', speech=native)
            client = LocalBridgeClient(bridge)
            remote = RemoteSpeech(client)
            remote.cancel('current')
            pending(native)
            calls = len(client.calls)
            commands = worker.Commands()
            commands.accept({'cmd': 'cancel', 'session_id': 'current'})
            generation = commands.generation
            for cue in (None, [], {}, True, '', 'success1', '../../motor', 'custom_pose'):
                with self.subTest(cue=cue):
                    self.assertFalse(remote.say('current', 'Hello.', cue=cue))
                    self.assertFalse(native.say('current', 'Hello.', cue=cue))
                    with self.assertRaises(BridgeError) as raised:
                        bridge.dispatch('POST', '/speech/say',
                                        {'session_id': 'current', 'text': 'Hello.', 'cue': cue})
                    self.assertEqual(raised.exception.status, 400)
                    with self.assertRaises(ValueError):
                        commands.accept({'cmd': 'say', 'session_id': 'current', 'text': 'Hello.', 'cue': cue})
            self.assertEqual(len(client.calls), calls)
            self.assertEqual(pending(native), [])
            self.assertEqual((commands.session, commands.generation), ('current', generation))
            self.assertTrue(commands.jobs.empty())

    def test_playback_cue_resets_after_victory_and_cancelled_jobs_do_not_move(self):
        motion = Mock()
        connection = SimpleNamespace(mode='wireless')
        with patch.object(worker, 'selected_output', return_value={'kind': 'reachy'}), \
                patch('speech.wireless.play_wireless') as play, patch.object(worker, 'event'):
            worker.play_reply([], 24000, None, lambda: False, 'game', motion,
                              connection=connection, cue='victory')
            worker.play_reply([], 24000, None, lambda: False, 'game', motion,
                              connection=connection)
            worker.play_reply([], 24000, None, lambda: True, 'old', motion,
                              connection=connection, cue='victory')
            self.assertEqual([call.args[0] for call in motion.set_cue.call_args_list],
                             ['victory', 'speaking'])
            self.assertEqual(play.call_count, 2)
            with self.assertRaises(ValueError):
                worker.play_reply([], 24000, None, lambda: False, 'game', motion,
                                  connection=connection, cue='raw_pose')
            self.assertEqual(play.call_count, 2)
