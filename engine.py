# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Authoritative, small D&D-inspired rules; narration never changes game state."""
from __future__ import annotations

import copy
import secrets
import time
import uuid

TITLE = 'The Bell Beneath Blackthorn'
SECRET = 'A spirit is bound inside the bell. A silver ward can free it without waking the curse.'
MONSTER = 'Grit the Goblin'
SCENES = [
    'A locked, trapped gate bears a glowing rune. The stolen silver bell rings inside Blackthorn Keep. How do you enter?',
    'Empty suits of armor march through the courtyard, guarding a locked passage to the bridge. How do you get past?',
    'A silver sigil marks the broken bridge above a deep chasm. How do you cross?',
    'In the rune chamber, sparking runes seal a stone door. How do you open it?',
    'Grit the Goblin guards stolen gold and the silver bell in the treasure room. How do you claim them?',
]
RETRY_SCENES = [
    'The trapped gate is still locked. How else can you get inside?',
    'The armor patrol still blocks the courtyard passage. What do you try next?',
    'You are still on the near side of the broken bridge. How else can you cross?',
    'The sparking runes still seal the stone door. What do you try next?',
    'Grit still guards the gold and silver bell. What is your next plan—claim the treasure or escape?',
]
LOCATIONS = [
    {'id': 'gate', 'name': 'Gate'},
    {'id': 'courtyard', 'name': 'Courtyard'},
    {'id': 'bridge', 'name': 'Bridge'},
    {'id': 'runes', 'name': 'Rune chamber'},
    {'id': 'treasure', 'name': 'Treasure room'},
]
GATE_STAGE, COURTYARD_STAGE, BRIDGE_STAGE, RUNES_STAGE, FINAL_STAGE = range(len(SCENES))
STAGE_DCS = (11, 11, 12, 12, 13)
PLAYER_MAX_HP = 3
MAX_PLAYERS = 5
# Compatibility import only; every player owns their own health.
PARTY_MAX_HP = PLAYER_MAX_HP
MAX_HISTORY_MESSAGES = 200
MAX_HISTORY_EVENTS = 200
HEALTH_RULE = 'Each hero has 3 HP and an independent adventure. A failed check costs only that hero 1 HP and leaves them at the same obstacle. At zero that hero retreats; others continue.'
WINNER_RULE = 'After every hero finishes, rank treasure winners by fewest attempts, then most remaining HP, then highest final roll total. Exact ties share the win. Retreats and escapes cannot win.'
HERO_CLASSES = [
    {'id': 'fighter', 'name': 'Fighter', 'description': 'A brave defender with sword and shield.',
     'ability': 'Martial training: +4 to combat and physical feats.'},
    {'id': 'rogue', 'name': 'Rogue', 'description': 'A quick, quiet expert with nimble fingers.',
     'ability': 'Expertise: +5 to sneaking and lockpicking rolls.'},
    {'id': 'wizard', 'name': 'Wizard', 'description': 'A curious mage who reads ancient runes.',
     'ability': 'One spell per adventure: +7 to its roll, then spent.'},
]
HERO_BY_ID = {hero['id']: hero for hero in HERO_CLASSES}
ACTIONS = {
    'sword': ('Strike with your sword', 'Martial training'),
    'shield': ('Raise your shield', 'Martial training'),
    'pick_lock': ('Pick the lock', 'Expertise'),
    'sneak': ('Sneak past', 'Expertise'),
    'cast_spell': ('Cast a spell', 'Use your one spell'),
    'examine_rune': ('Decipher the rune to open a path', 'Find a magical way through'),
    'follow': ('Find another path', 'Read the terrain'),
    'trust': ('Take the marked bridge path', 'Trust the marked footing'),
    'question': ('Read the bridge sigil', 'Inspect the silver markings'),
    'ward': ('Use the silver ward', 'Free the spirit with the sigil’s clue'),
    'flee': ('Escape safely', 'Escape while you can'),
}
# These are authored action buttons, not interpretations of arbitrary chat.
# The full plan names only the acting hero’s independent obstacle.
SUGGESTIONS = [
    {
        'shield': ('Block the gate trap', "I block the gate's darts with my shield and push through into the keep.", 'combat'),
        'sword': ('Cut the gate chain', "I cut the gate's rusty chain with my sword and force my way inside.", 'combat'),
        'pick_lock': ('Pick the gate lock', "I pick the gate's lock and slip inside without triggering its trap.", 'thievery'),
        'sneak': ('Slip through the gate', "I squeeze between the gate's bars to get inside without setting off the trap.", 'stealth'),
        'cast_spell': ('Cast a gate-opening spell', "I cast a spell to spring the gate's lock and protect myself from its trap as I enter.", 'spell'),
        'examine_rune': ('Disarm the gate rune', "I decipher the gate's glowing rune and disable the trap long enough to get inside.", 'arcana'),
        'follow': ('Find the hidden doorway', "I search for a hidden doorway beside the trapped gate and use it to get inside.", 'survival'),
    },
    {
        'shield': ('Shield past the guards', "I block the armor patrol's halberds with my shield as I cross the courtyard.", 'combat'),
        'sword': ('Strike the marching armor', "I cut a marching suit of armor's straps with my sword to clear a path across the courtyard.", 'combat'),
        'pick_lock': ('Pick the side-passage lock', "I pick the locked side passage to get past the courtyard's armor patrol.", 'thievery'),
        'sneak': ('Sneak past the armor patrol', "I sneak behind the marching armor to cross the courtyard unseen.", 'stealth'),
        'cast_spell': ('Freeze the patrol with magic', "I cast a spell to freeze the nearest armor guards while I cross the courtyard.", 'spell'),
        'examine_rune': ('Turn the armor rune', "I decipher a suit of armor's glowing rune and turn it away while I cross the courtyard.", 'arcana'),
        'follow': ('Time a gap in the patrol', "I watch the armor patrol and cross through a gap to reach the bridge.", 'survival'),
    },
    {
        'trust': ('Take the marked bridge path', "I follow the silver markings and test each foothold to cross the broken bridge.", 'trust'),
        'question': ('Read the bridge sigil', "I inspect the silver sigil for safe footholds and find my way across the broken bridge.", 'perception'),
        'shield': ('Shield the bridge crossing', "I raise my shield against falling rubble as I cross the broken bridge.", 'combat'),
        'sneak': ('Creep along the bridge edge', "I creep along the bridge's narrow edge to cross the chasm on safe footing.", 'stealth'),
        'cast_spell': ('Conjure a bridge with magic', "I cast a spell to create brief shimmering footholds beneath me as I cross the broken bridge.", 'spell'),
        'examine_rune': ('Light the bridge rune', "I decipher the bridge rune to light safe footholds for my crossing.", 'arcana'),
    },
    {
        'shield': ('Shield against the rune sparks', "I block the rune chamber's sparks with my shield and push through the stone door.", 'combat'),
        'sword': ('Pry open the rune door', "I use my sword to pry apart the stone door's rune plates and get through.", 'combat'),
        'pick_lock': ('Pick the rune-door catch', "I pick the hidden catch beneath the rotating runes and slip through the stone door.", 'thievery'),
        'sneak': ('Slip beneath the runes', "I slip beneath the rotating runes and squeeze past the stone door.", 'stealth'),
        'cast_spell': ('Align the runes with magic', "I cast a spell to align the rotating runes long enough to pass through the stone door.", 'spell'),
        'examine_rune': ('Solve the rune-door puzzle', "I decipher and align the rotating runes to pass through the sealed stone door.", 'arcana'),
        'follow': ('Thread between the rune sparks', "I study the rune sparks and slip through the stone door between their bursts.", 'survival'),
    },
    {
        'sword': ('Disarm Grit with your sword', "I strike with my sword to disarm Grit the Goblin and create an opening to secure the treasure.", 'combat'),
        'shield': ('Bash Grit with your shield', "I knock Grit the Goblin off balance with my shield to help secure the treasure.", 'combat'),
        'pick_lock': ('Pick the treasure-chest lock', "I pick the treasure chest's lock while Grit boasts to help secure the gold and bell.", 'thievery'),
        'sneak': ('Sneak behind Grit', "I sneak behind Grit the Goblin to loosen his grip on the gold and silver bell.", 'stealth'),
        'cast_spell': ('Distract Grit with magic', "I cast a dazzling spell to distract Grit and create an opening to secure the gold and bell.", 'spell'),
        'examine_rune': ('Trap Grit with a rune', "I activate a rune to hold Grit briefly in a circle of light and help secure the gold and bell.", 'arcana'),
        'ward': ('Free the spirit with the ward', "I trace the silver ward revealed by the bridge sigil to free the spirit in the bell and secure the treasure.", 'ward'),
        'flee': ('Prepare an escape route', "I find a safe escape route past Grit instead of trying to recover the treasure.", 'survival'),
    },
]
GATE_SUCCESS = {
    'shield': 'blocks the gate’s dart trap with a raised shield and steps safely inside',
    'sword': 'cuts the gate’s rusty chain with a sword and steps inside',
    'pick_lock': 'picks the gate’s lock without setting off the trap',
    'sneak': 'slips between the gate’s bars and opens a safe way inside',
    'cast_spell': 'casts a crackling spell that springs the gate’s lock and stills its trap',
    'examine_rune': 'deciphers the glowing rune and disarms the gate’s magical trap',
    'follow': 'finds a hidden doorway beside the trapped gate and steps inside',
}
GATE_FAILURE = {
    'shield': 'raises a shield, but a dart slips past and forces them back from the locked gate',
    'sword': 'strikes the gate’s chain, but falling stone bruises their arm and the chain holds',
    'pick_lock': 'tries the gate’s lock, but a dart stings their hand and the lock holds',
    'sneak': 'gets caught on the gate’s rusty spikes and pulls back with a scraped arm',
    'cast_spell': 'casts a spell, but the gate’s ward lashes back and the lock holds',
    'examine_rune': 'misreads the rune and takes a magical shock; the gate stays shut',
    'follow': 'finds a hidden doorway, but trips painfully against its sealed stone entrance',
}
COURTYARD_SUCCESS = {
    'shield': 'blocks a patrolling suit’s halberd with a shield and crosses the courtyard',
    'sword': 'cuts a marching suit’s straps with a sword, clearing the courtyard path',
    'pick_lock': 'picks the side passage’s lock and slips past the armor patrol',
    'sneak': 'sneaks through the courtyard behind the marching armor',
    'cast_spell': 'casts a spell that freezes the armor patrol while crossing the courtyard',
    'examine_rune': 'reads the armor’s glowing rune and sends the patrol marching the other way',
    'follow': 'times a gap in the armor patrol and reaches the bridge',
}
COURTYARD_FAILURE = {
    'shield': 'raises a shield, but a halberd clips them and forces them back from the patrol',
    'sword': 'strikes a marching suit of armor, but its metal fist bruises them and the patrol holds its ground',
    'pick_lock': 'works the side-passage lock, but a guard strikes before it opens',
    'sneak': 'tries to creep past the patrol, but a halberd grazes them and forces them back',
    'cast_spell': 'casts a spell, but its backlash burns them while the armor keeps marching',
    'examine_rune': 'misreads the armor’s rune and takes a glancing blow; the patrol still blocks the way',
    'follow': 'steps into a gap in the patrol, but a mailed fist catches them and drives them back',
}
BRIDGE_SUCCESS = {
    'trust': 'follows the silver markings and crosses the broken bridge safely',
    'question': 'reads the silver sigil and finds safe footing across the bridge',
    'shield': 'raises a shield against falling rubble and leads the crossing safely',
    'sneak': 'creeps along the bridge’s narrow edge and finds safe footing',
    'cast_spell': 'casts a spell that lays a shimmering path across the broken bridge',
    'examine_rune': 'reads a bridge rune that lights a safe path across the chasm',
}
BRIDGE_FAILURE = {
    'trust': 'follows the silver markings, but a loose plank bruises their leg and forces them back to the near ledge',
    'question': 'studies the silver sigil, but slips and scrapes their hands before pulling back to the near ledge',
    'shield': 'raises a shield, but falling rubble bruises their arm and forces them back to the near ledge',
    'sneak': 'tries the bridge’s narrow edge, but slips and scrapes their leg before pulling back',
    'cast_spell': 'casts an unstable bridge spell that burns their hands and collapses before anyone can cross',
    'examine_rune': 'misreads the bridge rune and takes a shock; the chasm still blocks the way',
}
RUNES_SUCCESS = {
    'shield': 'blocks the rune chamber’s sparks with a shield and pushes through the stone door',
    'sword': 'pries apart the stone door’s rune plates with a sword and opens the way',
    'pick_lock': 'picks the hidden catch beneath the runes and opens the stone door',
    'sneak': 'slips beneath the rotating runes and opens the stone door from inside',
    'cast_spell': 'casts a spell that aligns the rotating runes and opens the stone door',
    'examine_rune': 'deciphers the rotating runes and opens the sealed stone door',
    'follow': 'times the rune sparks and slips through the stone door',
}
RUNES_FAILURE = {
    'shield': 'raises a shield, but a rune spark burns their hand and forces them back from the sealed door',
    'sword': 'pries at the rune plates, but a spark shocks their hand and the stone door holds',
    'pick_lock': 'works the hidden catch, but the runes sting their fingers and the door stays shut',
    'sneak': 'tries slipping beneath the runes, but a spark burns them and forces them back',
    'cast_spell': 'casts a spell, but the runes flare painfully and the stone door remains sealed',
    'examine_rune': 'misreads a symbol and takes a shock; the stone door stays sealed',
    'follow': 'times the rune sparks, but a sudden burst lashes them and blocks the path',
}
GOBLIN_SUCCESS = {
    'sword': 'disarms Grit the Goblin with a sword strike',
    'shield': 'knocks Grit the Goblin aside with a shield bash',
    'pick_lock': 'picks the treasure chest’s lock while Grit the Goblin boasts',
    'sneak': 'sneaks behind Grit the Goblin and snatches the treasure',
    'cast_spell': 'casts a dazzling spell that sends Grit the Goblin running',
    'examine_rune': 'reads a rune that traps Grit the Goblin in a circle of light',
}
GOBLIN_FAILURE = {
    'sword': 'swings a sword, but Grit the Goblin parries and strikes back',
    'shield': 'raises a shield, but Grit the Goblin lands a glancing blow',
    'pick_lock': 'works the chest’s lock, but Grit the Goblin lands a spear jab',
    'sneak': 'tries sneaking past, but Grit the Goblin spots them and strikes',
    'cast_spell': 'casts a spell, but Grit the Goblin dodges it and strikes back',
    'examine_rune': 'studies the rune, but Grit the Goblin interrupts with a spear jab',
    'ward': 'raises the silver ward, but Grit the Goblin knocks it aside and strikes',
    'flee': 'tries to escape, but Grit the Goblin strikes and blocks the exit',
}


class GameError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def validate_text(value):
    try:
        value.encode('utf-8')
    except UnicodeError:
        raise GameError('Use valid Unicode text.') from None
    if any(ord(char) < 32 and char not in '\n\t' for char in value):
        raise GameError('Text cannot contain control characters.')


def validate_hero(hero):
    if not isinstance(hero, str) or hero not in HERO_BY_ID:
        raise GameError('Choose Fighter, Rogue, or Wizard.')


class Encounter:
    def __init__(self, players: int = 1, names=None, heroes=None, *, roller=None, clock=None):
        if type(players) is not int or not 1 <= players <= MAX_PLAYERS:
            raise GameError('Choose one to five players.')
        if names is None:
            names = []
        if not isinstance(names, list) or len(names) > MAX_PLAYERS or any(not isinstance(n, str) or len(n) > 32 for n in names):
            raise GameError('Player names must be text, up to 32 characters each.')
        for name in names:
            validate_text(name)
        if heroes is None:
            heroes = []
        if not isinstance(heroes, list) or len(heroes) > players:
            raise GameError('Choose at most one hero for each player.')
        for hero in heroes:
            if hero is not None:
                validate_hero(hero)
        self.clock = clock or time.monotonic
        self.roller = roller or (lambda: secrets.randbelow(20) + 1)
        self.session_id = uuid.uuid4().hex
        self.revision = 0
        self.players = []
        for i in range(players):
            player = {'id': str(i + 1), 'name': (names[i].strip() if i < len(names) else '') or f'Player {i+1}',
                      'hero': None, 'hero_name': None,
                      'journey_stage': 0, 'acted_this_stage': False,
                      'hp': PLAYER_MAX_HP, 'max_hp': PLAYER_MAX_HP, 'status': 'active',
                      'secret_revealed': False, 'ward_succeeded': False,
                      'attempts': 0, 'finish_roll_total': None}
            if i < len(heroes) and heroes[i] is not None:
                self._assign_hero(player, heroes[i])
            self.players.append(player)
        self.status = 'active' if all(p['hero'] for p in self.players) else 'setup'
        self.current_player_id = self.players[0]['id'] if self.status == 'active' else None
        self._last_player_id = self.players[0]['id']
        self.round_participants = [self.current_player_id] if self.current_player_id else []
        self.round_acted = []
        self.scene = SCENES[0]
        self.busy = False
        self.started_at = None
        self.finished_at = None
        self.last_roll = None
        self.resolved = []
        self.ending = None
        self.treasure_recovered = False
        self.messages = [
            {'role': 'dm', 'name': 'Dungeon Master', 'text': self._turn_prompt(SCENES[0]), 'source': 'scripted'},
        ]
        self.narration_fallback_count = 0
        self.events = [{'type': 'adventure_started', 'text': 'Heroes begin independent journeys through Blackthorn Keep.'}]
        self.pending = None
        self.pending_check = None
        self.pending_message = None
        self.busy_phase = None

    def _view_player(self):
        """Compatibility fields describe the current hero, or the last actor."""
        ident = self.current_player_id or self._last_player_id
        return next(p for p in self.players if p['id'] == ident)

    @property
    def turn(self):
        return self._view_player()['journey_stage']

    @turn.setter
    def turn(self, value):
        self._view_player()['journey_stage'] = value

    @property
    def hp(self):
        return self._view_player()['hp']

    @hp.setter
    def hp(self, value):
        self._view_player()['hp'] = value

    @property
    def max_hp(self):
        return self._view_player()['max_hp']

    @property
    def secret_revealed(self):
        return self._view_player()['secret_revealed']

    @secret_revealed.setter
    def secret_revealed(self, value):
        self._view_player()['secret_revealed'] = bool(value)

    @property
    def ward_succeeded(self):
        return self._view_player()['ward_succeeded']

    @ward_succeeded.setter
    def ward_succeeded(self, value):
        self._view_player()['ward_succeeded'] = bool(value)

    @property
    def final_successes(self):
        return int(self._view_player()['status'] == 'victory')

    def _standings(self):
        # Clock time and seat order never decide a winner. Every hero gets to
        # finish; only completed treasure runs are eligible for a winning rank.
        victorious = sorted((p for p in self.players if p['status'] == 'victory'),
            key=lambda p: (p['attempts'], -p['hp'], -p['finish_roll_total']))
        rank_by_id, previous, rank = {}, None, None
        for index, player in enumerate(victorious, 1):
            score = (player['attempts'], -player['hp'], -player['finish_roll_total'])
            if score != previous:
                rank = index
            rank_by_id[player['id']] = rank
            previous = score
        ordered = victorious + [p for p in self.players if p['status'] != 'victory']
        return [dict(rank=rank_by_id.get(p['id']), **{key: p[key] for key in
            ('name', 'status', 'attempts', 'hp', 'journey_stage', 'finish_roll_total')},
            player_id=p['id']) for p in ordered]

    def _complete_if_finished(self):
        self.treasure_recovered = any(p['status'] == 'victory' for p in self.players)
        if any(p['status'] == 'active' for p in self.players):
            return
        self.status = 'complete'
        self.ending = ('victory' if self.treasure_recovered else
                       'escape' if any(p['status'] == 'escape' for p in self.players) else 'retreat')

    def _turn_prompt(self, scene, *, handoff=False):
        player = self._player(self.current_player_id) if self.current_player_id else None
        if player is None:
            return scene
        if handoff:
            return f'{player["name"]}, it’s your turn. {scene}'
        return f'{player["name"]}: {scene}'

    def _require_turn(self, player):
        if player['id'] != self.current_player_id:
            current = self._player(self.current_player_id)
            raise GameError(f'It is {current["name"]}’s turn. Each hero takes one check in order.', 409)
        if player['status'] != 'active':
            raise GameError('This hero has finished their adventure.', 409)
        if player['id'] in self.round_acted:
            raise GameError('This check has already been resolved.', 409)

    def _waiting_player_ids(self):
        if self.status != 'active' or self.hp <= 0:
            return []
        return [ident for ident in self.round_participants if ident not in self.round_acted]

    def _advance_player(self):
        previous = next(i for i, p in enumerate(self.players) if p['id'] == self.current_player_id)
        for offset in range(1, len(self.players) + 1):
            player = self.players[(previous + offset) % len(self.players)]
            if player['status'] == 'active':
                self.current_player_id = player['id']
                self._enter_round()
                self.scene = self._remaining_scene()
                return
        self.current_player_id = None
        self.round_participants = []
        self.round_acted = []
        self._complete_if_finished()

    def _enter_round(self):
        self.round_participants = [self.current_player_id]
        self.round_acted = []
        for player in self.players:
            player['acted_this_stage'] = False

    def _final_required(self):
        return 1

    def _suggestion(self, action_id, player=None):
        return SUGGESTIONS[(player or self._view_player())['journey_stage']][action_id]

    def _remaining_scene(self):
        player = self._view_player()
        stage = min(player['journey_stage'], FINAL_STAGE)
        last = next((r for r in reversed(self.resolved) if r['player_id'] == player['id']), None)
        return RETRY_SCENES[stage] if last and last['stage'] == stage and not last['success'] else SCENES[stage]

    @staticmethod
    def _assign_hero(player, hero_id):
        hero = HERO_BY_ID[hero_id]
        player.update(hero=hero_id, hero_name=hero['name'])
        player.pop('spells_left', None)
        if hero_id == 'wizard':
            player['spells_left'] = 1

    def select_lead(self, body):
        """Legacy endpoint: the current hero is a no-op; turn skipping is denied."""
        self._validate_revision(body)
        if self.status != 'active' or self.busy:
            raise GameError('Wait until the current hero is ready.', 409)
        player = self._player(body.get('player_id')) if body.get('player_id') is not None else None
        if player is None or not player['hero']:
            raise GameError('Choose a hero in this game.')
        if player['id'] != self.current_player_id:
            raise GameError('Turns rotate automatically after each check; skipping a turn is not allowed.', 409)
        return self.public()

    def _validate_revision(self, body):
        if not isinstance(body, dict):
            raise GameError('Send an action object.')
        if body.get('session_id') != self.session_id or type(body.get('revision')) is not int or body['revision'] != self.revision:
            raise GameError('The adventure changed. Your screen has been refreshed; choose again.', 409)

    def _player(self, player_id=None):
        if player_id is None:
            return next((p for p in self.players if p['id'] == self.current_player_id), None)
        return next((p for p in self.players if p['id'] == player_id), None)

    def select_hero(self, body):
        self._validate_revision(body)
        if self.status != 'setup' or self.busy or self.turn:
            raise GameError('Heroes are chosen before the adventure. Start a New Adventure to change class.', 409)
        player = self._player(body.get('player_id')) if body.get('player_id') is not None else None
        if player is None:
            raise GameError('Choose a player in this party.')
        hero_id = body.get('hero_id')
        validate_hero(hero_id)
        self._assign_hero(player, hero_id)
        self.revision += 1
        if all(p['hero'] for p in self.players):
            self.status = 'active'
            self.current_player_id = self.players[0]['id']
            self._enter_round()
            # Replace the preview so selecting heroes produces one named opening.
            self.messages[0]['text'] = self._turn_prompt(SCENES[0])
        return self.public()

    def choices(self, player_id=None):
        if self.status != 'active':
            return []
        player = self._player(player_id)
        if player is None or not player['hero'] or player['hp'] <= 0 or player['status'] != 'active' or player['id'] in self.round_acted:
            return []
        stage = player['journey_stage']
        hero = player['hero']
        class_actions = {'fighter': ['shield', 'sword'], 'rogue': ['pick_lock', 'sneak'],
                         'wizard': ['cast_spell', 'examine_rune']}[hero]
        if stage in (GATE_STAGE, COURTYARD_STAGE, RUNES_STAGE):
            ids = class_actions + ['follow']
        elif stage == BRIDGE_STAGE:
            bridge_action = {'fighter': 'shield', 'rogue': 'sneak',
                             'wizard': 'cast_spell' if player.get('spells_left', 0) else 'examine_rune'}[hero]
            ids = ['trust', 'question', bridge_action]
        else:
            if hero == 'fighter':
                class_actions = ['sword', 'shield']
            elif hero == 'rogue':
                class_actions = ['sneak', 'pick_lock']
            ids = class_actions + ['ward' if player['secret_revealed'] else 'flee']
        ids = [ident for ident in ids if ident != 'cast_spell' or player.get('spells_left', 0) > 0]
        return [{'id': ident, 'label': self._suggestion(ident, player)[0],
                 'prompt': self._suggestion(ident, player)[1],
                 'description': f'{ACTIONS[ident][1]} · d20 +{self.bonus(ident, player["id"])} vs DC {STAGE_DCS[stage]}'}
                for ident in ids]

    def bonus(self, action_id, player_id=None):
        player = self._player(player_id)
        stage = player['journey_stage'] if player else self.turn
        if action_id == 'trust' and stage == BRIDGE_STAGE:
            return 4
        if action_id == 'ward' and stage == FINAL_STAGE and player['secret_revealed']:
            return 5
        if player:
            if player['hero'] == 'fighter' and action_id in ('sword', 'shield'):
                return 4
            if player['hero'] == 'rogue' and action_id in ('sneak', 'pick_lock'):
                return 5
            if player['hero'] == 'wizard' and action_id == 'cast_spell' and player.get('spells_left', 0):
                return 7
        return 2

    def trim_history(self):
        """Expire old display history only after Table captures this turn for speech."""
        del self.messages[:-MAX_HISTORY_MESSAGES]
        del self.events[:-MAX_HISTORY_EVENTS]

    def public(self):
        standings = self._standings()
        results_final = self.status == 'complete' and not self.busy
        elapsed = 0 if self.started_at is None else (self.finished_at if self.finished_at is not None else self.clock()) - self.started_at
        return copy.deepcopy({
            'session_id': self.session_id, 'revision': self.revision, 'title': TITLE,
            'players': self.players, 'hero_classes': HERO_CLASSES, 'turn': self.turn, 'max_turns': len(SCENES), 'hp': self.hp,
            'max_hp': self.max_hp, 'health_scope': 'individual', 'health_rule': HEALTH_RULE,
            'turn_mode': 'individual', 'max_actions': (len(SCENES) + PLAYER_MAX_HP - 1) * len(self.players),
            'max_actions_per_player': len(SCENES) + PLAYER_MAX_HP - 1, 'status': self.status, 'scene': self.scene,
            'current_player_id': self.current_player_id, 'action_count': len(self.resolved),
            'standings': standings, 'results_final': results_final, 'winner_rule': WINNER_RULE,
            'winner_ids': [row['player_id'] for row in standings if row['rank'] == 1] if results_final else [],
            'choices': self.choices(self.current_player_id), 'choices_by_player': {p['id']: self.choices(p['id']) for p in self.players},
            'messages': self.messages, 'events': self.events,
            'narration_fallback_count': self.narration_fallback_count,
            'journey': {'stage': min(self.turn, FINAL_STAGE), 'locations': LOCATIONS, 'resolved': self.resolved,
                        'ending': self.ending, 'treasure_recovered': self.treasure_recovered,
                        'round': {'acted_player_ids': self.round_acted, 'waiting_player_ids': self._waiting_player_ids(),
                                  'participant_ids': self.round_participants},
                        'finale': {'successes': self.final_successes, 'required_successes': self._final_required(),
                                   'acted': len(self.round_acted), 'total': len(self.round_participants)}
                                  if self.turn >= FINAL_STAGE else None},
            'last_roll': self.last_roll, 'elapsed_seconds': round(max(0, elapsed), 1),
            'timer_started': self.started_at is not None, 'busy': self.busy,
            'busy_phase': self.busy_phase, 'pending_check': self.pending_check,
        })

    def _conversation_actor(self, body):
        self._validate_revision(body)
        if self.busy:
            raise GameError('The Dungeon Master is finishing a reply.', 409)
        if self.status != 'active':
            raise GameError('Choose your heroes or start a New Adventure first.', 409)
        player = self._player(body.get('player_id')) if body.get('player_id') is not None else None
        if player is None or not player['hero']:
            raise GameError('Choose a hero in this party.')
        self._require_turn(player)
        return player

    def prefill_context(self):
        """Snapshot the current hero's visible context without taking a turn."""
        if self.status != 'active' or self.busy:
            return None
        return self._message_context(self._player(self.current_player_id), '')

    def _message_context(self, player, text):
        """Shared context for prompt preparation and an actual player message."""
        history = [{key: message[key] for key in ('role', 'name', 'text')}
                   for message in self.messages if message.get('player_id') == player['id']][-8:]
        # Recent conversational memory is supplied afresh to the local 4K model.
        while history and sum(len(message['text'].encode('utf-8')) for message in history) > 1600:
            history.pop(0)
        actor = {key: player[key] for key in ('id', 'name', 'hero', 'hp', 'max_hp', 'journey_stage', 'status', 'attempts')}
        if player['hero'] == 'wizard':
            actor['spells_left'] = player['spells_left']
        return {
            'scene': self.scene, 'location': LOCATIONS[self.turn]['name'],
            'stage_index': self.turn, 'actor': actor,
            'party': [{**{key: member[key] for key in ('name', 'hero', 'journey_stage', 'hp', 'status')},
                       'location': LOCATIONS[min(member['journey_stage'], FINAL_STAGE)]['name']}
                      for member in self.players],
            'waiting_players': [self._player(ident)['name'] for ident in self._waiting_player_ids()],
            'round_rule': 'Each hero plays an independent copy of five obstacles. Success moves only the actor; failure costs only their HP. Rotate to the next unfinished hero after each check; questions do not use a turn. Progress, clues and resources never transfer between heroes.',
            'winner_rule': WINNER_RULE,
            'hp': self.hp, 'max_hp': self.max_hp, 'health_scope': 'individual', 'health_rule': HEALTH_RULE,
            'finale_summary': ('A successful treasure check earns the treasure. Failure keeps Grit guarding it; this hero can retry on their next turn while their HP remains. A successful escape check leaves the treasure behind.'
                               if self.turn == FINAL_STAGE else None),
            'message': text, 'history': history,
            'visible_secret': SECRET if self.secret_revealed else None,
            'available_actions': [{'id': choice['id'], 'label': choice['label']} for choice in self.choices(player['id'])],
            'pending_check': copy.deepcopy(self.pending_check),
            'goal': 'Reach the treasure through five locations; recover the gold and silver bell.',
        }

    def begin_message(self, body):
        player = self._conversation_actor(body)
        text = body.get('text')
        if not isinstance(text, str) or not text.strip() or len(text) > 280:
            raise GameError('Write a question or action, up to 280 characters.')
        validate_text(text)
        text = text.strip()
        context = self._message_context(player, text)
        self.messages.append({'role': 'player', 'name': player['name'], 'text': text, 'player_id': player['id']})
        # Questions and clarifications keep the offered roll. Only a validated
        # replacement check supersedes it; busy blocks confirmation meanwhile.
        self.pending_message = {'player_id': player['id'], 'text': text}
        self.busy = True
        self.busy_phase = 'interpreting'
        self.revision += 1
        return context

    def offer_suggestion(self, body):
        """Offer a known authored plan, without treating arbitrary chat as an action."""
        player = self._conversation_actor(body)
        action_id = body.get('action_id')
        option = next((choice for choice in self.choices(player['id']) if choice['id'] == action_id), None)
        if option is None:
            raise GameError('Choose one of this hero’s current action suggestions.')
        _, prompt, skill = self._suggestion(action_id)
        text = f'{player["name"]}: {option["label"]}. Roll D20.'
        decision = {'label': prompt, 'skill': skill, 'goal': 'escape' if action_id == 'flee' else 'advance',
                    'difficulty': 'normal', 'text': text}
        check = self._make_check(decision, player, player_action=prompt)
        check.update(source='scripted', suggested_action_id=action_id)
        self.messages.append({'role': 'player', 'name': player['name'], 'text': prompt, 'player_id': player['id']})
        self.messages.append({'role': 'dm', 'name': 'Dungeon Master', 'text': text,
                              'source': 'scripted', 'kind': 'check', 'latency_ms': 0, 'player_id': player['id']})
        self.pending_check = check
        self.revision += 1
        return self.public()

    def _make_check(self, decision, player, *, player_action=None):
        skills = {'athletics', 'combat', 'stealth', 'thievery', 'arcana', 'spell',
                  'persuasion', 'deception', 'perception', 'survival', 'trust', 'ward'}
        skill, difficulty, goal = (decision.get(key) for key in ('skill', 'difficulty', 'goal'))
        label = decision.get('label')
        if (not isinstance(skill, str) or skill not in skills or difficulty not in ('easy', 'normal', 'hard')
                or goal not in ('advance', 'escape') or not isinstance(label, str)
                or not label.strip() or len(label) > 160):
            raise GameError('I need a clearer plan before asking for a roll. What do you want to try?')
        validate_text(label)
        if skill == 'spell' and (player['hero'] != 'wizard' or player.get('spells_left', 0) <= 0):
            raise GameError('You have no spell available. What would you like to try using your other abilities?')
        if skill == 'ward' and not (self.turn == FINAL_STAGE and self.secret_revealed):
            raise GameError('Your hero has not learned how to use a silver ward here. What else would you like to try?')
        if skill == 'trust' and self.turn != BRIDGE_STAGE:
            raise GameError('Describe how you want to cross the obstacle in front of you.')
        if goal == 'escape' and self.turn != FINAL_STAGE:
            raise GameError('The treasure is deeper in the keep. Do you want to find a way past this obstacle?')
        bonus = 2
        if player['hero'] == 'fighter' and skill in ('athletics', 'combat'):
            bonus = 4
        elif player['hero'] == 'rogue' and skill in ('stealth', 'thievery'):
            bonus = 5
        elif skill == 'spell':
            bonus = 7
        elif skill == 'trust':
            bonus = 4
        elif skill == 'ward':
            bonus = 5
        return {'id': uuid.uuid4().hex, 'player_id': player['id'], 'label': label.strip(),
                'skill': skill, 'goal': goal, 'bonus': bonus,
                'dc': STAGE_DCS[self.turn] + {'easy': -2, 'normal': 0, 'hard': 2}[difficulty],
                'reason': decision['text'], 'player_action': self.pending_message['text'] if player_action is None else player_action}

    def finish_message(self, decision):
        if self.pending_message is None:
            return
        player = self._player(self.pending_message['player_id'])
        try:
            if not isinstance(decision, dict):
                raise ValueError('Invalid DM reply')
            kind, text, source = (decision.get(key) for key in ('kind', 'text', 'source'))
            if (kind not in ('reply', 'clarify', 'check') or source not in ('hermes', 'scripted')
                    or not isinstance(text, str) or not text.strip() or len(text) > 900):
                raise ValueError('Invalid DM reply')
            validate_text(text)
            if kind == 'check':
                if source != 'hermes':
                    raise ValueError('A fallback cannot propose a check')
                self.pending_check = self._make_check(decision, player)
        except GameError as exc:
            decision = {'text': str(exc), 'source': 'scripted', 'kind': 'clarify'}
        except (ValueError, TypeError, KeyError):
            decision = {'text': 'I did not catch that. What would you like to try?',
                        'source': 'scripted', 'kind': 'clarify', 'error': 'The Dungeon Master returned an invalid decision.'}
        self.messages.append({'role': 'dm', 'name': 'Dungeon Master', 'text': decision['text'],
                              'source': decision['source'], 'kind': decision.get('kind'), 'player_id': player['id'],
                              'latency_ms': decision.get('latency_ms', 0)})
        if decision.get('error'):
            self.events.append({'type': 'conversation_fallback', 'text': str(decision['error'])[:200]})
        self.pending_message = None
        self.busy = False
        self.busy_phase = None
        self.revision += 1

    def begin_roll(self, body):
        player = self._conversation_actor(body)
        plan = self.pending_check
        if plan is None or body.get('check_id') != plan['id']:
            raise GameError('That check has changed. Describe your action again.', 409)
        if plan['player_id'] != player['id']:
            raise GameError('Select the hero who proposed this action.', 409)
        request = {key: body[key] for key in ('session_id', 'revision', 'player_id')}
        request['text'] = plan['player_action']
        context = self.begin_action(request, plan=plan)
        self.pending_check = None
        return context

    def begin_tool_roll(self, decision, request):
        """Execute the agent's one scoped tool against the exact pending check.

        The model never supplies a die value, difficulty, bonus or replacement
        plan. This runs under Table's game lock and reuses button-roll rules.
        """
        self._validate_revision(request)
        if (not self.busy or self.busy_phase != 'interpreting'
                or self.pending_message is None or self.pending is not None):
            raise GameError('That roll request is no longer current.', 409)
        required = {'kind', 'text', 'source', 'check_id'}
        allowed = required | {'latency_ms'}
        if (not isinstance(decision, dict) or not required <= set(decision) or set(decision) - allowed
                or decision.get('text') != 'Rolling the pending D20 check.'
                or decision.get('kind') != 'roll_dice' or decision.get('source') != 'hermes'):
            raise GameError('That dice tool request was invalid. Nothing was rolled.')
        plan = self.pending_check
        if plan is None:
            raise GameError('Choose an action first, then ask me to roll its D20 check.')
        if (request.get('check_id') != plan['id'] or decision.get('check_id') != plan['id']
                or request.get('player_id') != plan['player_id']
                or self.pending_message['player_id'] != plan['player_id']):
            raise GameError('That check has changed. Nothing was rolled.', 409)
        previous_phase = self.busy_phase
        self.busy = False
        try:
            context = self.begin_roll(request)
        except Exception:
            self.busy = True
            self.busy_phase = previous_phase
            raise
        self.pending_message = None
        self.last_roll.update(tool='roll_dice', check_id=plan['id'])
        self.messages[-1]['tool'] = {'name': 'roll_dice', 'check_id': plan['id'], 'source': 'hermes'}
        self.events.append({'type': 'game_tool_executed', 'tool': 'roll_dice',
                            'check_id': plan['id'], 'player_id': plan['player_id'],
                            'text': 'Hermes rolled the pending D20 check.'})
        return context

    def _action_prose(self, plan, action_id, player, success):
        """One actor’s result in their independent adventure."""
        authored = plan.get('suggested_action_id') if plan else action_id
        maps = [(GATE_SUCCESS, GATE_FAILURE), (COURTYARD_SUCCESS, COURTYARD_FAILURE),
                (BRIDGE_SUCCESS, BRIDGE_FAILURE), (RUNES_SUCCESS, RUNES_FAILURE),
                (GOBLIN_SUCCESS, GOBLIN_FAILURE)]
        if authored:
            if self.turn == FINAL_STAGE and authored == 'flee':
                prose = ('finds a safe escape route past Grit' if success else
                         'tries to escape, but Grit strikes and blocks the exit')
            elif self.turn == FINAL_STAGE and authored == 'ward' and success:
                prose = 'traces the silver ward and frees the spirit from the bell'
            else:
                prose = maps[self.turn][0 if success else 1][authored]
            return f'{player["name"]} {prose}.'
        # Preserve a short custom plan in the spoken fallback without repeating
        # a long label; exact action and skill remain in the narration context.
        def custom_result(prose):
            label = ' '.join(plan['label'].split()).rstrip('.!?')
            specific = f'{player["name"]} tries “{label}” and {prose}.'
            if len(specific.split()) <= 22:
                return specific
            return f'{player["name"]} {prose}.'

        if self.turn < FINAL_STAGE:
            routes = ([
                'finds a safe way through the gate',
                'gets past the armor patrol',
                'finds safe footing across the broken bridge',
                'opens the stone door and steps through',
            ] if success else [
                'takes a dart wound and falls back from the still-locked gate',
                'takes a glancing blow and falls back from the armor patrol',
                'scrapes their arm and pulls back to the near ledge',
                'burns their hand on the runes; the stone door stays sealed',
            ])
            return custom_result(routes[self.turn])
        if plan['goal'] == 'escape':
            prose = 'finds a safe escape route past Grit' if success else 'tries to escape, but Grit strikes and blocks the exit'
        else:
            prose = ('outwits Grit and claims the gold and silver bell' if success else
                     'takes a hit as Grit protects the treasure')
        return custom_result(prose)

    def _resolve_hero_outcome(self, player, stage, success, goal, skill, fallback):
        """Apply only this hero's movement or ending after health is updated."""
        if player['hp'] == 0:
            player['status'] = 'retreat'
            transition = f'{player["name"]} retreats empty-handed.'
            fallback = f'{player["name"]} takes a final hit and must turn back.'
        elif not success:
            location = LOCATIONS[stage]['name'].lower()
            transition = f'{player["name"]} takes a hit and remains at the {location}; their obstacle is unresolved.'
        else:
            player['journey_stage'] += 1
            if stage == FINAL_STAGE:
                player['status'] = 'escape' if goal == 'escape' else 'victory'
                player['finish_roll_total'] = self.last_roll['total']
                player['ward_succeeded'] = player['status'] == 'victory' and skill == 'ward'
                if player['status'] == 'victory':
                    transition = (f'{player["name"]} recovers the treasure and frees the spirit from the bell!'
                                  if player['ward_succeeded'] else f'{player["name"]} recovers the gold and silver bell!')
                else:
                    transition = f'{player["name"]} escapes safely, leaving the treasure behind.'
            else:
                destination = LOCATIONS[player['journey_stage']]['name'].lower()
                transition = f'{player["name"]} reaches the {destination}.'
        self._complete_if_finished()
        return transition, fallback

    def begin_action(self, body, *, plan=None):
        self._validate_revision(body)
        if self.busy:
            raise GameError('The Dungeon Master is finishing this turn.', 409)
        if self.status == 'setup':
            raise GameError('Choose a hero for every player first.', 409)
        if self.status == 'complete':
            raise GameError('This adventure has ended. Start a New Adventure.', 409)
        player = self._player(body.get('player_id')) if body.get('player_id') is not None else None
        if player is None:
            raise GameError('Choose a player in this party.')
        self._require_turn(player)
        action_id = 'custom' if plan else body.get('action_id')
        option = {'label': plan['label']} if plan else next((c for c in self.choices(player['id']) if c['id'] == action_id), None)
        if option is None:
            raise GameError('Choose one of this hero’s current approaches.')
        text = body.get('text', '')
        if not isinstance(text, str) or len(text) > 280:
            raise GameError('Keep your action to 280 characters.')
        validate_text(text)
        text = text.strip() or option['label']
        now = self.clock()
        if self.started_at is None:
            self.started_at = now
        if plan and plan['skill'] == 'spell' and (player['hero'] != 'wizard' or player.get('spells_left', 0) <= 0):
            raise GameError('This hero has no spell left.', 409)
        roll = self.roller()
        bonus, dc = (plan['bonus'], plan['dc']) if plan else (self.bonus(action_id, player['id']), STAGE_DCS[self.turn])
        if action_id == 'cast_spell' or (plan and plan['skill'] == 'spell'):
            player['spells_left'] -= 1
        success = roll + bonus >= dc
        self.last_roll = {'id': uuid.uuid4().hex, 'player_id': player['id'], 'player_name': player['name'], 'd20': roll, 'bonus': bonus, 'total': roll + bonus, 'dc': dc, 'success': success}
        if not plan:
            self.messages.append({'role': 'player', 'name': player['name'], 'text': text, 'player_id': player['id']})
        if plan:
            self.last_roll.update(skill=plan['skill'], label=plan['label'])
        dice_text = f'{player["name"]}: d20 {roll} + {bonus} = {roll + bonus} vs DC {dc} — {"success" if success else "setback"}.'
        self.messages.append({'role': 'system', 'name': 'Dice', 'text': dice_text})
        self.events.append({'type': 'dice_resolved', 'text': dice_text})
        player['attempts'] += 1
        self._last_player_id = player['id']
        if not success:
            self.hp = max(0, self.hp - 1)
            self.events.append({'type': 'hero_damaged', 'player_id': player['id'], 'text': f'{player["name"]} loses 1 HP. {self.hp}/{self.max_hp} remain.'})
        stage_index = self.turn
        previous_scene = self.scene
        fallback = self._action_prose(plan, action_id, player, success)
        authored = plan.get('suggested_action_id') if plan else action_id
        goal = plan['goal'] if plan else ('escape' if action_id == 'flee' else 'advance')
        skill = plan['skill'] if plan else SUGGESTIONS[stage_index][action_id][2]
        discovery = None
        if self.hp > 0 and stage_index == BRIDGE_STAGE and (skill == 'trust' or (authored == 'question' and success)):
            if not self.secret_revealed:
                self.events.append({'type': 'clue_revealed', 'player_id': player['id'], 'text': SECRET})
                discovery = SECRET
            self.secret_revealed = True
        self.resolved.append({'stage': stage_index, 'success': success, 'action_id': authored or action_id,
                              'player_id': player['id'], 'hero': player['hero'], 'hp_lost': 0 if success else 1,
                              'goal': goal, 'crossed': success and self.hp > 0 and stage_index < FINAL_STAGE})
        self.round_acted.append(player['id'])
        player['acted_this_stage'] = True
        location_advanced = success and self.hp > 0
        waiting = []
        transition, fallback = self._resolve_hero_outcome(
            player, stage_index, success, goal, skill, fallback)
        if discovery:
            # Keep the earned clue in the same brief result as the check. Long
            # multi-sentence source prose makes small models omit the clue.
            result = 'crosses the bridge' if success else 'is bruised and stays at the bridge'
            fallback = (f'{player["name"]} {result}, learning a silver ward can free '
                        'the spirit bound in the bell.')
        actor_ending = None if player['status'] == 'active' else player['status']
        outcome = (actor_ending.capitalize() + ': ' if actor_ending else '') + transition + ' ' + fallback
        self.pending_check = None
        self.revision += 1
        self.busy = True
        self.busy_phase = 'narrating'
        self.scene = outcome if actor_ending else self._remaining_scene()
        self.events.append({'type': 'world_updated', 'player_id': player['id'], 'text': outcome})
        actor = {key: player[key] for key in ('id', 'name', 'hero', 'hp', 'max_hp', 'journey_stage', 'status', 'attempts')}
        if player['hero'] == 'wizard':
            actor['spells_left'] = player['spells_left']
        context = {
            'stage': previous_scene, 'stage_index': stage_index, 'next_scene': self.scene,
            'player_action': text, 'approach': option['label'],
            'roll': {key: self.last_roll[key] for key in ('d20', 'bonus', 'total', 'dc', 'success')},
            'actor': actor, 'hp': self.hp, 'max_hp': self.max_hp, 'health_scope': 'individual', 'health_rule': HEALTH_RULE,
            'turn': self.turn, 'status': 'complete' if actor_ending else 'active',
            'table_status': self.status, 'player_status': player['status'],
            'ending': actor_ending, 'treasure_recovered': player['status'] == 'victory',
            'outcome': outcome, 'discovery': discovery,
            'fallback_text': fallback, 'visible_secret': SECRET if self.secret_revealed else None,
            'transition_text': transition, 'location_advanced': location_advanced,
            'final_round_pending': False,
            'waiting_players': [self._player(ident)['name'] for ident in waiting],
            'finale_summary': (f'{self.final_successes}/{self._final_required()} treasure successes; '
                               'A failed attempt leaves this hero’s treasure guarded; retry on their next turn while their HP remains.'
                               if stage_index == FINAL_STAGE else None),
        }
        if plan:
            context.update(custom_action=plan['label'], custom_skill=plan['skill'])
        if stage_index == FINAL_STAGE:
            context['monster'] = MONSTER
        self.pending = context
        return copy.deepcopy(context)

    def finish_action(self, narration):
        if self.pending is None:
            return
        context = self.pending
        actor_id = self.current_player_id
        self.messages.append({'role': 'dm', 'name': 'Dungeon Master', 'text': narration['text'],
                              'source': narration['source'], 'latency_ms': narration.get('latency_ms', 0),
                              'player_id': actor_id})
        if narration.get('error'):
            self.narration_fallback_count += 1
            self.events.append({'type': 'narration_fallback', 'text': narration['error']})
        # Hermes may already say the authored ending verbatim. Keep one copy in
        # the shared message stream so both chat and speech avoid repeating it.
        def narration_key(text):
            return ' '.join(text.split()).casefold().rstrip('.!…')

        if (context['ending']
                and narration_key(narration['text']) != narration_key(context['transition_text'])):
            self.messages.append({'role': 'dm', 'name': 'Dungeon Master',
                                  'text': context['transition_text'], 'source': 'scripted', 'kind': 'transition',
                                  'player_id': actor_id})
        self._advance_player()
        if self.status != 'complete':
            self.messages.append({'role': 'dm', 'name': 'Dungeon Master', 'text': self._turn_prompt(self.scene, handoff=True),
                                  'source': 'scripted', 'player_id': self.current_player_id})
        else:
            self.finished_at = self.clock()
            winners = [row for row in self._standings() if row['rank'] == 1]
            if winners:
                names = ', '.join(row['name'] for row in winners)
                summary = (f'Congratulations! {names} '
                           f'{"share the win" if len(winners) > 1 else "wins"} — treasure recovered! '
                           'What a wonderful adventure!')
            else:
                summary = 'Adventure complete. No hero recovered the treasure.'
            self.scene = summary
            self.messages.append({'role': 'dm', 'name': 'Dungeon Master', 'text': summary,
                                  'source': 'scripted', 'kind': 'results'})
            self.events.append({'type': 'adventure_ended', 'text': summary})
        self.pending = None
        self.busy = False
        self.busy_phase = None
        self.revision += 1
