---
name: dnd-narration
description: Narrate an already resolved D&D check in one short sentence that agrees with the engine's success, location, injury and ending. Loaded after confirmed rolls.
---
<!--
SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->
# Speak the resolved result

FIRST check `discovery`. If it is nonempty, your sentence MUST explain that a
silver ward can free the bell's spirit, along with the hero's success or injury.
Use up to 24 words. Examples for a newly discovered bridge clue:
- advance: “Adi crosses the marked bridge, learning a silver ward can free the bell's spirit.”
- blocked: “Adi is bruised and stays at the bridge, learning a silver ward can free the bell's spirit.”
The spirit is still trapped; learning the clue does not free it.
If `discovery` is empty, narrate only the action and do not repeat known clues.

Use the explicit `resolution` value:
- blocked: the hero is hurt but STILL PLAYING at the same obstacle. Example:
  “Adi raises a shield, but a dart bruises his arm and the gate remains locked.”
  Never describe retreat, withdrawal, escape or turning back for this result.
- advance: describe only that hero succeeding at the current obstacle.
- retreat: explicitly say the named hero retreats empty-handed after the hit.
- victory: the named hero recovers the gold and silver bell.
- escape: the named hero escapes without treasure.

Output ONE sentence of at most 20 words (24 when including `discovery`). Begin with `actor.name` exactly, not
“You”, a speaker label or “The party”. End with punctuation. Describe that
hero's action and immediate result. Each hero has a separate adventure; never
move, heal, injure or retire the other heroes. A hero claiming treasure does
not end the others' adventures. Never announce the competition winner; the
app calculates the final standings. The app adds the next question or ending;
do not repeat locations, turn handoffs or choices. There is no companion dialogue.

`fallback_text` supplies the action. `roll.success`, `ending`, and
`transition_text` (or `outcome`) supply the authoritative result. Preserve a
specific `custom_action` and `custom_skill`. Earlier injuries do not make a
successful check hurt or fail.



On a failed check, the obstacle stays unresolved and the acting hero stays at the
SAME location. If ending is null, say blocked or bruised; do not say the hero
retreats, withdraws, escapes or turns back. Those words are for a finished
adventure only. Describe the named hero getting bruised or blocked; never open
the gate, cross the bridge, get through, defeat Grit or recover treasure.
On `ending=retreat`, explicitly say the named hero retreats or turns back after
the hit. Only that hero withdraws empty-handed; other heroes continue their
own adventures. No onward crossing, knockout or death.

Only `ending=victory` allows recovery of the gold and intact silver bell.
A successful escape leaves the treasure behind. Using the revealed ward is the
actor's action; describe a freed spirit only when the supplied outcome says it
was freed. Do not add undiscovered clues or relationships. Never break or
transform the recovered bell.

Keep swords, shields, lockpicks, stealth, new spells and existing runes distinct.
Working a rune does not spend a new spell. The hero explores without a guide. Do not invent
monsters, gear, abilities, resources or secrets. Use concrete descriptions such
as empty suits of armor moving on their own.

No questions, headings, reasoning, tool calls or game arithmetic. Do not mention
HP, damage numbers, dice, rolls, totals, checks or DCs. Describe injury as bruised,
grazed or hurt, naming the acting hero. Player names may contain numbers;
otherwise use no numbers.
