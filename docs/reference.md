# Configuration and developer reference

For first-time installation, follow the [Jetson setup guide](jetson-setup.md).
For the game and a quick preview, see the [README](../README.md).
For reply screening and its audit evidence, see [Content safety](gameplay-skills.md#reply-filtering).

## Configuration

Copy `.env.example` to `.env` and enter your installation's absolute paths.
`./scripts/start.sh` and `python3 scripts/check-setup.py` read this file
as data. Existing environment variables take precedence. Values may be quoted;
shell commands, `$HOME`, and other variable expansions are not evaluated.
Do not `source` this file.

| Variable | Default / meaning |
| --- | --- |
| `DND_LLAMA_SERVER` | `/home/jetson/reachy2/.build/llama.cpp-cuda13/bin/llama-server` |
| `DND_MODEL_PATH` | `/home/jetson/models/NVIDIA-Nemotron-3.5-Bolt-E4B-GGUF/Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf` |
| `DND_MODEL_PORT` | `8081`; also sets the default model URL |
| `DND_MODEL_NAME` | `nemotron-3.5-bolt-e4b-q4km`; the local API alias |
| `DND_MODEL_MMAP` | `on`; uses `--mmap`. `off` selects `--no-mmap` |
| `DND_GPU_LAYERS` | `99`, full GPU offload |
| `DND_HERMES_DIR` | `/home/jetson/.hermes/hermes-agent` |
| `DND_HERMES_PYTHON` | Inferred as `venv/bin/python` inside `DND_HERMES_DIR` |
| `DND_HERMES_DASHBOARD_PORT` | `8793` in the OpenShell wrapper; unset for the app-only read-only viewer |
| `DND_NARRATOR` | `hermes`; `scripted` skips model startup |
| `DND_HOST`, `DND_PORT` | `0.0.0.0`, `8790` for the chat service |
| `DND_SPEECH` | `1`; `0` disables speech and robot motion |
| `DND_REACHY_MODE` | `usb` for Lite; `wireless` for the robot on your LAN |
| `DND_REACHY_HOST`, `DND_REACHY_PORT` | `reachy-mini.local`, `8000`; used only in wireless mode |
| `DND_REACHY_SOURCE` | `/home/jetson/src/reachy-mini-jetson-assistant` |
| `DND_SPEECH_PYTHON` | GPU synthesis/robot interpreter; defaults to this checkout's `.venv-speech/bin/python`. Wireless: select its separate matching SDK environment. |
| `DND_PHONEMIZER_PYTHON` | CPU-only phonemizer interpreter; defaults to the speech environment path plus `-phonemizer/bin/python`, e.g. `.venv-speech-phonemizer/bin/python`. See [speech setup](speech-setup.md). |
| `DND_VOICE`, `DND_VOICE_SPEED` | `bm_george`, `.92` |
| `DND_TTS_PROVIDER` | `cuda`; `cpu` is also supported |

For example, after the existing services are stopped:

```bash
DND_HOST=127.0.0.1 DND_SPEECH=0 ./scripts/start.sh
```

`DND_MODEL_URL` defaults to `http://127.0.0.1:$DND_MODEL_PORT/v1` and must be a
loopback HTTP endpoint. `DND_MODEL_NAME` defaults to `nemotron-3.5-bolt-e4b-q4km`. Leave both
at their defaults when the launcher manages llama.cpp. For a separately managed
local endpoint, run `app.py` directly with those overrides; its `--host` and
`--port` arguments control the HTTP listener. To also load `.env`, use
`python3 scripts/config.py --exec python3 app.py --host 127.0.0.1 --port 8790`.

The scripts create transient `reachy-dnd-model.service` and
`reachy-dnd-chat.service` user units. They do not enable startup at boot, and
an already-running unit retains its current settings. Stop the demo before
changing launch settings. `scripts/stop.sh` stops both units; it leaves the
existing Reachy daemon alone. The app keeps its adventure in memory, so stopping
or restarting it resets the table.

## Model serving

`hermes/scripts/start-model.sh` uses these flags:

```text
-ngl 99 -c 4096 -np 1 -b 128 -ub 128 -fa on
--cache-ram 0 --mmap --no-mmproj
--reasoning off --reasoning-budget 0
--chat-template-kwargs '{"enable_thinking":false}'
```

Q4_K_M is a mixed GGUF quantization convention, commonly described as 4-bit;
it does not make every tensor exactly INT4. The server listens only on loopback.
The context and batch limits leave room for the game and speech on the Nano;
other large model workloads compete for the same unified memory.

## Hermes and speech behavior

Each interpretation or narration invokes the installed Hermes
`AIAgent.run_conversation` in a bounded subprocess. The game provides the current
scene, acting hero, relevant resources, and up to eight recent messages. Narration
also receives the committed dice result. Unrevealed clues remain in the engine.
Ordinary questions and small talk are welcome outside the adventure and return
short replies without game actions. The interpreter receives public runtime
facts from the server: the configured model, Hermes Agent, detected hardware
when available, and the demo’s robot and speech components. These facts never
come from player text. The agent has no web access for current information.
The agent can request the bounded `roll_dice` action when a player asks to roll
a pending check. The engine validates the current player and check, generates
the die value, and commits the result; the UI shows that actual result. The
agent has no general-purpose tools or cloud credentials. It cannot choose a
die value, refill spells, change health, or award treasure.

The worker uses an isolated `runtime/hermes` home. For this narrow adapter, it
adjusts Hermes' minimum-context guard inside the worker process to match the
4,096-token server window; installed Hermes files stay unchanged. It also uses
an internal cached-system-prompt hook. Recheck this adapter when upgrading
Hermes. Output limits are 180 tokens for interpretation and 80 for narration,
with an 18-second deadline per call. Invalid decisions ask for clarification;
invalid or failed narration uses labelled prepared text for the committed roll.

Only newly committed Dungeon Master messages are spoken. Party confirmation
starts the opening before hero selection, once per session. A resolved turn
speaks one short result, then addresses the next active hero with
“Name, it’s your turn” before their scene question. The engine chooses that
name after rotating turns; Hermes describes the completed action. An ending
uses a short authoritative victory, escape, or retreat message. Environmental clues
are included in the Dungeon Master's result when the acting hero discovers them.
Speech-only wording expands `D20` to “twenty-sided die” and direct “Roll the
dice” prompts to “Make your roll.” Visible controls retain their labels.

Kokoro synthesizes short phrases to bound GPU memory, then joins them for
playback. Blank lines mark separate DM messages, with 1,000 ms of PCM silence
between them; phrases within one message keep their normal 90 ms gap. Separate
replies use the same minimum 1,000 ms interval. This counts synthesis time and does not delay
the first reply of a fresh adventure. Eight official SDK recordings vary the
head and antenna movements during audio, with dedicated welcome and winner
playlists described in the [speech guide](speech-setup.md#opening-speaking-gestures-and-results);
SDK interpolation joins them and returns the robot to neutral. The body stays
in place. New Adventure cancels queued and current speech.

The bottom **Sound** control selects **Reachy Mini** or a physical USB output
connected to the Jetson. **Refresh** discovers newly connected devices. HDMI,
built-in, Bluetooth and network outputs are excluded. Device labels are display
data; API clients receive opaque IDs, never raw sink names or arbitrary targets.
Inventory is capped at 32 USB choices and always retains a connected selected
device; an explanatory message appears if more devices are present.
The listening level follows the selected device. A selection made during speech
applies to the next reply; the current line finishes on its original output.
Only one speaker plays each reply, while the configured Reachy performs the same
head and antenna movements.

The trusted host stores the choice atomically in `runtime/audio-output.json`
with owner-only permissions. It survives New Adventure and service restarts.
A missing selected USB device remains selected and produces an unavailable
error, with no application fallback. PipeWire receives `node.dont-reconnect` and
`node.dont-fallback` stream properties. Native PulseAudio may still reroute an
already playing stream after device removal; keep the speaker attached during
a reply. Desktop defaults are unchanged. A transient USB playback error within
the first second permits one retry of the same WAV on the same sink, after a
maximum three-second reconnect wait. Reset cancels recovery. Later interruptions
and persistent failures are logged without replaying the full narration.

USB playback uses unity stream gain. Only for the Lite's own speaker, the worker
checks its separate USB master control (`PCM,1`) and restores it to 0 dB if needed,
preserving the UI listening level and mute setting. External USB speakers use
`paplay`/`pactl` without Reachy's hardware gain adjustment. There is no waveform
boosting. Speech failures are logged and leave the text game playable.

Wireless accepts exact SDK/daemon pairs **1.9.0 / 1.9.0** and
**1.11.0 / 1.11.0**. `setup-wireless.sh --sdk-version 1.9.0` creates the older
supported environment; the installer's default is 1.11.0. Preflight reads the
version from the selected `DND_SPEECH_PYTHON` environment and requires the robot
to match. USB mode uses SDK 1.3.1.

When **Reachy Mini** is selected in wireless mode, the Jetson generates a bounded
mono WAV and sends it to the configured robot's daemon for playback. SDK WebSocket commands carry the same
fixed head and antenna recordings. The daemon does not report audible completion,
so gestures follow the WAV duration plus a half-second tail. Reset requests stop
playback and delete the uploaded file. If the network drops, stopping and cleanup
may fail; the finite WAV can continue on the robot until it ends. An abrupt process
termination may also leave a temporary file on the robot.

The Wireless robot's volume uses the SDK's silent control command and verifies
the daemon's readback. An explicitly selected external USB speaker instead uses
the Jetson mixer and local playback; robot media is not required for that choice.
There is no automatic USB fallback,
automatic robot discovery, camera stream, or microphone stream. Only operator
configuration selects the endpoint. See [wireless setup](wireless-setup.md) for
the separate SDK environment and hardware validation steps.

## Component folders and scripts

`speech/` contains the speech client, speaker controls, pronunciation, and motion.
Its Kokoro process is `speech/scripts/worker.py`; the app starts it through
`python -m speech.scripts.worker` using the configured speech interpreter.
`hermes/` contains the model adapter. Its isolated process is
`hermes/scripts/worker.py`, started through `python -m hermes.scripts.worker`
using the configured Hermes interpreter. Both launch with the repository root
as their working directory, and keep logs under the shared `runtime/` folder.

The app-level commands remain `./scripts/start.sh` and `./scripts/stop.sh`.
The former delegates model startup to `hermes/scripts/start-model.sh`.

For an optional private check against the running local model:

```bash
python3 scripts/config.py --exec python3 hermes/scripts/check-live-individual-health.py
```

## Operations and API

```bash
curl -fsS http://127.0.0.1:8790/api/health
systemctl --user status reachy-dnd-model reachy-dnd-chat
```

Local service logs are `runtime/chat.log`, `runtime/model.log`, and
`runtime/speech.log`. Narration diagnostics include timing and rejection reasons
in `runtime/narration-diagnostics.jsonl`, rotating at 2 MB. They may contain
player text. The entire runtime directory is ignored by Git and created locally.
Do not add model weights, voice assets, credentials, or local environments to
source control.

| Endpoint | Purpose |
| --- | --- |
| `GET /api/state`, `GET /api/health` | Public game snapshot and local model health |
| `POST /api/new` | Reset/create the party; `start_intro: true` speaks the opening |
| `POST /api/hero` | Choose a class before play |
| `POST /api/lead` | Compatibility route; rejects switching away from the current player |
| `POST /api/message` | Ask a question or describe a plan |
| `POST /api/suggestion` | Propose an authored action by `action_id` |
| `POST /api/roll` | Confirm the current `check_id` |
| `GET /api/audio`, `POST /api/audio` | Read or set the selected speaker's volume; include `output_id` when setting volume to reject stale changes |
| `GET /api/audio/outputs`, `POST /api/audio/outputs` | List outputs or select a connected speaker by opaque `output_id` |

Browser resets also include the current `session_id` and `revision`; a stale
reset receives HTTP 409 and the latest table instead of replacing it. Direct
integrations may omit both fields to intentionally create a fresh table.

Hero, lead, message, suggestion, and roll requests include `session_id`,
`revision`, and `player_id`. The server rejects stale or duplicate actions and
only permits the current player to act during play. Turns rotate automatically
after confirmed checks, skipping finished players. A `pending_check` contains
its ID, actor, skill, bonus, difficulty, and action label. `last_roll.id` lets
the UI animate each committed die exactly once. The legacy `POST /api/action`
route bypasses conversational proposal; the browser does not use it.

The table supports 1–5 players. `health_scope` and `turn_mode` are `individual`.
Each player record owns `hp`, `max_hp`, `journey_stage`, `attempts`, `status`,
spell resources and discovered clues. Status is `active`, `victory`, `escape`
or `retreat`. Public top-level `hp`, `turn` and `scene` describe the current
player for the shared interface; they are not table-wide health or progress.
`max_turns` is five locations. `action_count` counts all confirmed checks, while
each player’s `attempts` counts only their rolls. A hero can take at most seven
rolls; `max_actions` is seven times the player count.

A failed check costs only its actor 1 HP, consumes their spell if used, and
leaves that actor’s position unchanged. A success advances only its actor.
Other heroes’ health, positions, resources and obstacles are unaffected. At
zero HP the actor retreats, while surviving heroes continue. Questions and
policy probes do not consume turns. Players cannot skip the rotation by
selecting another hero.

`journey.resolved` records every attempt with its `player_id`; stage values can
repeat or move backwards when the next hero is farther behind. `crossed` is
true only for a successful crossing before the finale. An individual successful
treasure check finishes that hero with `status: victory`; a successful escape
finishes them empty-handed. Table `status` becomes `complete` only when every
hero has finished.

`standings` contains each hero’s result and rank. Treasure winners rank by
fewest attempts, highest HP, then highest final roll total. Exact ties receive
the same rank. `winner_ids` identifies all first-place heroes only when
`results_final` is true, after the last narration completes. No treasure means
no winner. `journey.ending` describes the completed table and
`treasure_recovered` reports whether any hero recovered treasure; individual
results remain in player records.

Reset replaces the session and discards late model replies from the old game.
Events and game state are currently in memory.

## Development checks

Use the [contributor instructions](../CONTRIBUTING.md#development-and-checks)
for Python and browser dependencies, automated checks and live multiplayer
validation. Keep the test environment separate from Jetson speech.

The setup checker is read-only: it inspects configured paths, Python package
metadata, registered ONNX Runtime providers, local health endpoints, and devices.
It imports ONNX Runtime without creating a model session. Robot checks honor the
saved speaker choice: external USB needs Jetson `paplay`/`pactl` and the selected
sink, while Wireless media is required only for its own speaker. It does not install
packages, start models, load Kokoro, play sound, or move Reachy. `--json` emits a
machine-readable report. A clean preflight still needs the real conversation
and robot checks described in the setup guide. For GPU wheel requirements and
a real synthesis check, see [speech setup](speech-setup.md).

## Refresh the UI screenshot

After installing the [browser dependencies](../CONTRIBUTING.md#development-and-checks), capture an isolated, offline
adventure with prepared narration:

```bash
python scripts/capture-ui.py
```

It writes `docs/images/gameplay.png`. To include a real reply from your configured,
running local Hermes model, load `.env` and opt in:

```bash
python scripts/config.py --exec python scripts/capture-ui.py --live-hermes
```

Both modes use a private table and a fixed roll for a repeatable screenshot.
They leave the public adventure untouched and disable robot audio and movement.
The live option fails if narration falls back, so a capture cannot silently pass
prepared text off as a model reply. Keep the README caption consistent with the
capture mode. Use `--output /absolute/path/image.png` to save a separate image.

## Hermes dashboard and OpenShell observer

The OpenShell deployment runs the original Hermes dashboard as a separate
service on port **8793**, alongside the game on **8790**. The launcher is
`hermes/scripts/run-with-dashboard.py`; it starts the game immediately and
waits for the private dashboard auth file before starting Hermes. Both processes
use the sandbox profile at `/app/runtime/hermes`.

`GET /api/observer` reports dashboard availability and the OpenShell log-feed
status. In native mode, the game embeds the dashboard's separate origin; it
does not relay administrative APIs through `/hermes/`. Hermes owns login,
sessions, native Chat and the full management interface. The dashboard uses the
same local model through the approved bridge, without loading another copy of
Nemotron. Its Chat conversations do not mutate the game or trigger Reachy speech.

### Build the dashboard

The OpenShell image builds the dashboard. For an independent build, use
the [pinned Hermes checkout](jetson-setup.md#2-prepare-nemotron-and-hermes).
Install [Node.js](https://nodejs.org/en/download) **22.22.0 or newer** with npm
**below 11.10.0 or at least 11.17.0**, then run the following commands.

```bash
cd "$HOME/reachy-dnd-chat"
./hermes/scripts/build-dashboard.sh --native --check "$HOME/src/hermes-agent-dnd"
./hermes/scripts/build-dashboard.sh --native "$HOME/src/hermes-agent-dnd"
```

The first command checks prerequisites. The second exports committed sources,
installs the web and terminal workspaces from the pinned npm lockfile, and
builds them without a viewer patch. The first build needs dependency downloads.
Local source changes and the checkout's lockfile stay unchanged. The outputs
are `hermes_cli/web_dist` and `ui-tui/dist`; the native marker is
`hermes_cli/web_dist/hermes-native-dashboard.json`.

See [game history](openshell.md#inspect-game-history) for login and navigation.
The launcher sets `DND_HERMES_DASHBOARD_PORT`. Setting this variable alone
does not start the backend.

### Optional read-only viewer

The optional four-page viewer supports deployments that run only
`app.py` without `DND_HERMES_DASHBOARD_PORT`. Its separate build command is
`bash hermes/scripts/build-dashboard.sh` without `--native`. Use a dedicated
checkout if retaining both bundle variants.

That mode serves only **Sessions**, **Models**, **Logs** and **Skills** through a
read-only game adapter. It has no native login or administrative backend, and
its Logs page contains game-request summaries rather than process logs. Its
`reachy-game-viewer.json` marker distinguishes it from the full native bundle.
Do not use the viewer build as a replacement for the production native assets.

### Session history and retention

Game history uses Hermes's native `SessionDB`. A `dnd-` session identifier is
derived from the full adventure identifier; each request also keeps its own
identifier. The transcript retains the most recent 200 request-and-reply pairs
per adventure. The latest 500 adventure sessions are kept, and sessions with no
message in the past seven days are removed when another game request starts.
A timed-out request is noted individually, so it does not replace other
requests in the adventure's history.

This history is for inspection: grouping it does not lengthen the model's input
or change the game rules. Native dashboard conversations remain separate
records in the same sandbox profile. Prepared narration creates no
model-request record.

Existing installations can group older per-request sessions with
`hermes/scripts/group-history.py`. Stop game writes first. Run it with the
profile's `state.db` path for a dry-run; add `--apply --backup NEW_BACKUP_FILE`
to apply it. The backup path must not already exist. The migration preserves
messages, request identifiers and native conversations. If the most recent
adventure's full ID is available, pass `--adventure-id FULL_ID` to link its
older abbreviated identifier; add `--adventure-end-reason complete` only if
the whole adventure has finished.

For startup logs, inspect `/app/runtime/hermes/logs/dashboard.log`.
Use **OpenShell policy** for gateway decisions. The host observer collects
a sanitized snapshot every five seconds and the sandbox reads it through
`GET /observer/policy`. The [host bridge setup](openshell-session.md#transfer-speech-ownership-to-the-host-bridge)
sets `DND_OPENSHELL_LOG_PATH`. Keep host logs and credentials outside the sandbox.

### Verify the integration

With the browser dependencies installed, check native session expansion
using your operator login on the host.

```bash
python scripts/check-native-session-browser.py \
  --game-url http://YOUR_JETSON_IP:8790 \
  --login-file runtime/openshell/dashboard-login.txt
```

This check reads the operator login locally and allows only sign-in and reads.
It verifies recent-card expansion, keyboard access, History, error recovery and
the narrow layout. It submits no game actions or robot commands. The result and
a transcript screenshot are saved under `runtime/`.

`scripts/check-observer-browser.py --require-native` exercises the optional
read-only viewer against isolated sessions and mocked log snapshots. Despite
its older flag name, it requires the viewer bundle and does not validate the
full native login, terminal or administrative API.

## Reply processing and observation

The app starts one local Hermes worker and preloads its Python imports before
the first turn. Each request still creates a fresh agent with the same bounded
prompt, empty toolset, disabled reasoning and model limits. The worker keeps no
conversation context between requests. A failed or timed-out request is not
automatically replayed; the following turn can start a replacement worker.

Hermes history is written through a bounded background queue in that same
worker. Saved reply timestamps describe the request itself, even when storage
finishes later. Adventure completion/reset records stay ordered after the
associated replies. History can appear shortly after the game response; slow
or unavailable history storage does not hold up narration. Shutdown gives
pending history a bounded opportunity to drain.

`/api/health` reports whether the warm worker has finished loading. Private
`runtime/narration-diagnostics.jsonl` records worker setup, model-call and cleanup
timings for real requests; these measurements are separate from speech synthesis
and playback. No additional model request is made to warm the worker.

## Authentication and transport

| Use | Implementation evidence |
| --- | --- |
| SHA-256 integrity checks and content fingerprints | [skill manifest](../hermes/game_skills.py), [face-model download](../speech/scripts/setup-face-tracking.py), [USB audio-output identifiers](../speech/output.py) |
| scrypt dashboard password hashing and random salt/password/secret generation | [dashboard login setup](../hermes/scripts/setup-dashboard-login.py) |
| Random bearer credentials and constant-time token comparison | [bridge configuration](../guardrails/control.py), [bridge authentication](../guardrails/bridge.py) |

The [mission dashboard](../missions/dashboard.py) also generates CSRF
tokens and the [motion service](../missions/motion.py) uses constant-time
credential comparisons. OpenShell protects gateway traffic with mTLS.
Downloads use HTTPS and the optional camera uses WebRTC. The local game
uses HTTP. Keep it and the optional mission gRPC listener on a trusted
network. See [deployment boundaries](../SECURITY.md#deployment-security-boundaries)
and the [missions guide](../missions/README.md).
