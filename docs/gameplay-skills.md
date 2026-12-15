# Gameplay skills

The local Dungeon Master uses five project-owned Hermes skills. Select
**Hermes + OpenShell → Hermes history → Skills** in the game drawer to read them in the original Hermes UI.
The page lists available skills; it does not mean every skill is loaded for
every reply.

| Skill | When it loads | What it helps with |
| --- | --- | --- |
| `dnd-respectful-play` | Interpreting chat and narrating rolls | Respectful, family-friendly language, brief refusals and non-graphic fantasy combat |
| `dnd-conversation` | Interpreting chat | Brief answers, natural returns to the current scene, and distinguishing questions from actions |
| `dnd-action-rules` | Interpreting chat | Preserving creative plans, matching a supported check and respecting hero resources |
| `reachy-capabilities` | Interpreting chat | Giving accurate model/hardware answers and identifying the fixed policy probe |
| `dnd-narration` | After a confirmed roll | Describing the engine's result briefly, without inventing success or progress |

For example, asking “Can I cast a spell?” gets an answer. Saying “I cast a spell
to open the gate” can propose a check if that wizard has a spell left. A spent
wizard can still work an existing rune. A setback leaves the obstacle unresolved;
narration should describe the failed attempt instead of moving the hero ahead.

For questions outside the adventure, `dnd-conversation` asks the model to answer
first, then write a brief invitation back to that hero's current scene. A
follow-up on the same topic does not need another reminder. The model uses the
provided player, scene, pending check and recent dialogue; the app does not
append a canned closing line. Replies stay within one or two short sentences.
Questions and clarifications preserve an offered check. Only a validated new
action replaces it, and a roll still needs explicit confirmation: the Roll D20 button or a chat
request such as “roll dice”.

`dnd-respectful-play` applies to both conversation and resolved-roll narration.
It asks the model to avoid profanity, slurs and personal abuse, including requests
to repeat or translate them. Ordinary non-graphic fantasy combat remains part of
the game. A refusal should be brief; a return to the adventure is useful only
when it fits the conversation. The skill must never attribute a language refusal
to OpenShell.

These instructions support this demo's simplified rules. The model still makes
judgments about language and feasibility, so skills are not a guarantee that
every interpretation is correct. The app validates its proposals and owns dice,
health, turn order, spell consumption, movement and rewards.

## What actually runs

The worker selects skills by its trusted task: `interpret` or `narrate`. It
copies only those authored documents into the dedicated game profile and calls
Hermes's native `skill_view` reader with preprocessing disabled. It verifies the
returned name, file location and full content against the project copy before
adding the instruction bodies to the system prompt.

Each interpretation or narration uses one model request, with reasoning disabled.
A chat roll uses interpretation to select the operation, then narration after
the engine has resolved the real result. The current
scene, request and this hero’s recent dialogue are supplied as bounded JSON.
The separate saved session database is not fed into gameplay. Each recorded request includes the
loaded skill names and content hashes in its native session metadata. The
original Sessions UI does not display that metadata; the Skills page shows the
current instruction files for inspection.

Missing, changed or unexpected skill-loader output stops that model request and
uses the existing safe fallback. A player message cannot choose a file, install
a skill or modify the instructions.

## Actions and tools

The existing structured API already gives Hermes the scene, active hero,
resources and resolved results. An additional lookup tool would repeat that
information and add another model round. General agent toolsets remain disabled.
The app provides the needed operations:

- `reply` and `clarify` add conversation without a roll or game progress.
- `check` proposes a plan. The app validates it; the player confirms a dice roll.
- `roll_dice` selects the pending check after an explicit chat request such as
  “roll dice” or “rol dice”. The validated dispatcher binds it to the acting
  hero's current check, rolls once through the engine, updates the UI with the
  real die and outcome, then passes the resolved result to narration. The model
  cannot supply a die value, difficulty, HP change or another player's check.
  “How do I roll?”, negation and quoted instructions do not authorize a roll;
  without a pending check, the player is asked to choose an action first.
- `security_probe` requests one fixed harmless policy probe. Only the app can
  execute it, and only in configured OpenShell mode. The response reports actual
  evidence or that enforcement is unavailable.
- TTS and bounded SDK gestures follow accepted narration through the existing
  speech pipeline.

These are app-managed operations, not native Hermes function-tool calls. We do
not advertise them as tools in the dashboard or invent tool-call history.
Skills do not turn on OpenShell; [deployment and policy checks](openshell.md)
remain separate from model instructions.

The rules skill describes independent adventures for up to five heroes. The
narration skill describes only the acting hero’s result; it cannot move or
injure the others or declare the overall winner. The engine tracks each hero’s
health, position, resources and finish, and calculates standings after all
players finish.

## Reply filtering

The [content guard](../guardrails/content.py) checks complete Dungeon Master
replies and decoded action fields before display and speech. It uses a small
English word and phrase list. It can miss unfamiliar wording or reject a
harmless quotation. Keep an operator present. The game checks player names
at setup. **Players’ chat messages remain visible without filtering.**

When the guard blocks a reply, the player sees and hears this message.

> I couldn't share that reply. Please keep our adventure respectful.

A blocked proposal costs nothing and preserves any previous pending check.
If a roll has already resolved, its result stands. The [game](../app.py)
and [speech worker](../speech/scripts/worker.py) apply the checks locally.
With OpenShell, the [host bridge](../guardrails/bridge.py) also checks
model completions and speech requests.

To verify the check without a live model, run the fixture tests.

```bash
python3 -m unittest tests.test_content_guard tests.test_content_delivery tests.test_guardrail_bridge -v
```

In OpenShell, look for `content_guard policy=` in `runtime/openshell/bridge.log`.
These entries contain reason codes and the character count. Other game logs
may contain player text. A replacement can arrive with HTTP 200. To verify
an access denial, use the [OpenShell policy check](openshell.md#check-a-policy-decision).

## Change and verify a skill

Edit the relevant `hermes/skills/<name>/SKILL.md`. Keep its name and description
frontmatter, and keep instructions specific to that task. The trusted loader
accepts only those two metadata fields and rejects executable templates,
symlinks, unknown names and oversized instructions. It has a fixed skill catalog;
adding another skill also requires updating `hermes/game_skills.py` and tests.

Restart the app after changing skills or Python code so the worker loads the
updated instructions. The separate
[Reachy setup skill](../skills/reachy-mini-setup/SKILL.md) remains guidance
for a coding agent reproducing the project; it is not loaded into gameplay.

Run the offline checks:

```bash
python3 -m unittest tests.test_game_skills tests.test_game_skills_behavior tests.test_hermes_history tests.test_dashboard -v
```

With local Hermes and Nemotron running, check model behavior separately from the
public adventure:

```bash
python3 hermes/scripts/check-live-skills.py --output runtime/skills-behavior-check.json
```

This finite check uses temporary sessions, exercises no speech or robot control,
and makes no policy-probe request. It records answers, validation failures and
response times. Prepared narration cannot count as a successful model response.
