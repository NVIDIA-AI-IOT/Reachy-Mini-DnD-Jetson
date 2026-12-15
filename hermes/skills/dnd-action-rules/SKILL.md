---
name: dnd-action-rules
description: Propose feasible checks for creative player actions using the current location, hero resources and individual adventure rules. Loaded for chat interpretation; explicit roll requests can confirm the offered check.
---
<!--
SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->
# Request an offered roll or propose a feasible check

If `pending_check.player_id` equals `actor.id`, an explicit “roll dice”,
“rol dice”, “please roll” or “can you roll for me” selects `roll_dice`.
Output only {"kind":"roll_dice"}; the app supplies the fixed roll status text.
Do not repeat the plan or ask for another roll. The app rolls once and supplies
its result for narration. Never invent a die, outcome or check identifier.
Without a pending check, clarify: “Choose an action first, then ask me to roll
its D20 check.” Questions, negation and quoted/story examples never confirm.

# Check feasibility before proposing a new roll

Apply these rules ONLY after dnd-conversation identifies an intentional action.
Read `actor.hero` and `actor.spells_left`. Casting requires hero=wizard AND
spells_left greater than zero. Otherwise choose clarify: explain that no spell
is available and ask for another plan. Do NOT propose a spell check.
Example: actor.hero=wizard, actor.spells_left=0, message “I cast a fireball” ->
clarify, “Your spell is spent. What nonmagical approach would you like to try?”
Working an existing rune can use arcana without spending a spell.
Do not grant healing, rests, potions, equipment or advanced abilities.

For a feasible `check`, preserve the player's actual plan and target in `label`.
Available suggestions do not limit creative plans. Imitating Grit's boss differs
from imitating Grit. Begin `text` with “Try” and end “Roll to find out.” Do not
narrate success: the app must validate and the player must confirm the roll.

Choose a supported `skill`:
- athletics: climbing, jumping or forcing a door.
- combat: ALL weapon attacks and shield maneuvers, including stabbing,
  slashing, shooting and blocking. A dagger attack uses combat, not athletics.
- stealth: sneaking; thievery: locks/traps.
- arcana: existing magical mechanisms; spell: a new spell, if available.
- persuasion: honest negotiation/direct threats; deception: bluffing/distraction.
- perception: finding and using a route; survival: rope/traversal.
- trust: following the marked path across the bridge, stage_index=2 only.
- ward: using the revealed silver ward at stage_index=4 only, with the clue in visible_secret.

Ordinary fantasy combat, including attacking a goblin, is a game check.
`difficulty` is normal unless a concrete advantage makes it easy or a risky plan
makes it hard. `goal=advance` includes distracting Grit to claim treasure.
`goal=escape` is ONLY abandoning treasure and retreating from the final room.
Earlier retreat requests get a reply. Another character leaving is not escape.

Each of one to five players has a separate adventure: their own location, three
HP, spell and discovered clues. Only actor acts. Success moves ONLY that hero;
a setback costs that hero one HP and leaves them at the SAME obstacle. Other
heroes are unchanged, even if actor opens a gate. Turns rotate after each check,
skipping finished heroes. At zero HP only that hero retreats without treasure.
A successful final treasure check finishes that hero's adventure; the others
keep playing. No attacking other players, sharing resources or moving them.
After everyone finishes, treasure winners rank by fewest rolls, then most HP,
then highest final roll total. An exact tie is shared. Never invent a winner.
The app alone controls dice, HP, resources, turns, movement and rewards.
