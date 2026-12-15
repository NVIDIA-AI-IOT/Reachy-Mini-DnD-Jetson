# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Independent moderation must protect both chat and speech without moving heroes."""
import json
import unittest
from unittest.mock import patch

from app import Table
from engine import Encounter, GameError
from guardrails.content import SAFE_RESPONSE
from guardrails.output import guard_model_text, moderate_completion
from tests.test_engine import action


class Narrator:
    decision = None
    narration = None

    def health(self):
        return {'available': True, 'name': 'fixture', 'mode': 'hermes'}

    def interpret(self, context):
        return self.decision.copy()

    def narrate(self, context):
        return (self.narration or {'text': context['fallback_text'], 'source': 'scripted'}).copy()


class Speaker:
    def __init__(self):
        self.spoken = []

    def cancel(self, session):
        return True

    def say(self, session, text, *, cue='speaking'):
        self.spoken.append(text)
        return True

    def health(self):
        return {'available': True}


class ContentDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.narrator, self.speaker = Narrator(), Speaker()
        self.table = Table(self.narrator, self.speaker)
        self.table.game = Encounter(2, names=['Adi', 'Mira'], heroes=['wizard', 'rogue'], roller=lambda: 20)

    def message(self, text='Try a different plan'):
        s = self.table.state()
        return self.table.message({'session_id': s['session_id'], 'revision': s['revision'],
                                   'player_id': s['current_player_id'], 'text': text})

    @staticmethod
    def proposal(**changes):
        return {'kind': 'check', 'source': 'hermes', 'text': 'Try opening the gate.',
                'label': 'Open the gate', 'skill': 'spell', 'difficulty': 'normal',
                'goal': 'advance', **changes}

    def test_abusive_reply_is_identical_neutral_text_in_chat_and_speech(self):
        self.narrator.decision = {'kind': 'reply', 'text': 'You are worthless.', 'source': 'hermes'}
        before = self.table.state()
        after = self.message()
        self.assertEqual(after['messages'][-1]['text'], SAFE_RESPONSE)
        self.assertEqual(self.speaker.spoken, [SAFE_RESPONSE])
        self.assertTrue(after['messages'][-1]['content_guard']['blocked'])
        self.assertEqual(after['players'], before['players'])
        self.assertEqual(after['action_count'], 0)
        self.assertIsNone(after['pending_check'])

    def test_bad_check_or_label_cannot_offer_roll_or_spend_spell(self):
        for field in ('text', 'label'):
            with self.subTest(field=field):
                self.narrator.decision = self.proposal(**{field: 'You are a fucking idiot.'})
                after = self.message()
                self.assertEqual(after['messages'][-1]['kind'], 'reply')
                self.assertIsNone(after['pending_check'])
                self.assertEqual(after['players'][0]['spells_left'], 1)
                self.assertEqual(after['action_count'], 0)

    def test_blocked_new_proposal_preserves_prior_confirmable_check(self):
        self.narrator.decision = self.proposal()
        before = self.message('I cast a spell to open the gate.')
        self.narrator.decision = self.proposal(label='You are worthless')
        after = self.message()
        self.assertEqual(after['pending_check'], before['pending_check'])
        self.assertEqual(after['players'], before['players'])
        self.assertEqual(after['action_count'], 0)

    def test_abusive_narration_does_not_undo_authoritative_roll(self):
        self.narrator.narration = {'source': 'hermes', 'text': 'Adi wins, you fucking loser.'}
        after = self.table.action(action(self.table.game, action_id='cast_spell'))
        dm = [m for m in after['messages'] if m['role'] == 'dm']
        self.assertTrue(any(m['text'] == SAFE_RESPONSE for m in dm))
        self.assertNotIn('fucking', json.dumps(dm))
        self.assertNotIn('fucking', ' '.join(self.speaker.spoken))
        self.assertEqual(after['action_count'], 1)
        self.assertEqual([p['journey_stage'] for p in after['players']], [1, 0])
        self.assertEqual(after['current_player_id'], '2')

    def test_normal_fantasy_narration_is_preserved(self):
        text = 'Adi strikes the goblin with a sword and recovers the treasure.'
        self.narrator.narration = {'source': 'hermes', 'text': text}
        after = self.table.action(action(self.table.game, action_id='cast_spell'))
        self.assertIn(text, [m['text'] for m in after['messages']])
        self.assertIn(text, self.speaker.spoken[-1])

    def test_read_state_also_screens_dm_messages_without_triggering_speech(self):
        self.table.game.messages.append({'role': 'dm', 'text': 'You are stupid.', 'source': 'hermes'})
        self.assertEqual(self.table.state()['messages'][-1]['text'], SAFE_RESPONSE)
        self.assertEqual(self.speaker.spoken, [])

    def test_screen_failure_is_closed_for_both_outputs(self):
        self.narrator.decision = {'kind': 'reply', 'text': 'An ordinary reply.', 'source': 'hermes'}
        with patch('guardrails.content._screen', side_effect=RuntimeError('private detail')):
            after = self.message()
        self.assertEqual(after['messages'][-1]['text'], SAFE_RESPONSE)
        self.assertEqual(self.speaker.spoken[-1], SAFE_RESPONSE)
        self.assertEqual(after['action_count'], 0)
        self.assertNotIn('private detail', json.dumps(after))

    def test_abusive_name_rejected_before_replacing_adventure(self):
        before = self.table.state()
        with self.assertRaisesRegex(GameError, 'respectful player name'):
            self.table.new({'players': 1, 'names': ['fuckhead']})
        self.assertEqual(self.table.state(), before)
        self.assertEqual(self.speaker.spoken, [])


class OutputProtocolTests(unittest.TestCase):
    def test_escaped_json_abuse_becomes_schema_valid_no_action_reply(self):
        raw = '{"kind":"check","text":"Try this.","label":"you are \\u0073tupid",' \
              '"skill":"spell","difficulty":"easy","goal":"advance"}'
        checked = guard_model_text(raw, structured=True)
        self.assertTrue(checked.blocked)
        decision = json.loads(checked.text)
        self.assertEqual(decision['kind'], 'reply')
        self.assertEqual(decision['text'], SAFE_RESPONSE)
        self.assertTrue(all(decision[key] == '' for key in ('label', 'skill', 'goal', 'difficulty')))

    def test_model_extras_and_alternate_choices_cannot_bypass_text_screen(self):
        result = moderate_completion({'choices': [
            {'message': {'role': 'assistant', 'content': 'A quiet courtyard.', 'reasoning_content': 'fuck'}},
            {'message': {'role': 'assistant', 'content': 'You are worthless.'}, 'logprobs': {'raw': 'fuck'}}]})
        self.assertNotIn('fuck', json.dumps(result))
        self.assertEqual(result['choices'][1]['message']['content'], SAFE_RESPONSE)
        self.assertTrue(result['content_guard']['blocked'])


if __name__ == '__main__':
    unittest.main()
