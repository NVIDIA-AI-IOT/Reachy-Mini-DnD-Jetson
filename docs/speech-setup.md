# Make Reachy speak

Kokoro generates speech on the Jetson in both robot modes. With
`DND_REACHY_MODE=usb`, the worker plays it through the Lite's USB speaker and
controls the local Reachy daemon. With `DND_REACHY_MODE=wireless`, playback and
motion use the configured Wireless robot over your local network. Nemotron and
Hermes also stay on the Jetson. Either robot mode can instead play speech through
a USB speaker connected to the Jetson, while Reachy keeps performing the same
head and antenna movements.

Speech runs in two processes with separate Python environments. The main speech
worker runs the Kokoro ONNX model on CUDA and handles audio playback and robot
control. A CPU-only helper converts text to phonemes using `phonemizer-fork` and
eSpeak NG. Only text and phoneme strings cross their local pipe; the helper does
not load ONNX Runtime or CUDA.

**Create the two environments with this project's setup helper.** Reusing the
assistant's full environment would put its GPL phonemization packages in the GPU
worker's environment. The installer reuses the assistant's pinned platform
manifest and GPU wheel, without running its complete application installer.

Start with [step 3 of the Jetson guide](jetson-setup.md#3-prepare-kokoro-and-the-reachy-sdk)
for USB. For Wireless, follow [the Wireless setup guide](wireless-setup.md), using
SDK **1.9.0** for daemon **1.9.0**, or SDK **1.11.0** for daemon **1.11.0**.
These connection modes share the same two-process synthesis path.

## What gets installed?

| Piece | Location | Source |
| --- | --- | --- |
| Kokoro ONNX inference adapter and vocabulary | This repository, GPU worker | Adapted from MIT-licensed `kokoro-onnx` 0.5.0; the package itself is not installed or imported |
| Silence trimming | This repository, GPU worker | Small mono-audio adaptation of the ISC-licensed librosa code included in Kokoro |
| Pronunciation support | Separate CPU-only environment | `phonemizer-fork==3.3.2` and `espeakng-loader==0.2.4`, including eSpeak NG |
| GPU execution | GPU speech environment | Matching ONNX Runtime GPU wheel selected from the pinned assistant manifest |
| Voice and model data | `DND_REACHY_SOURCE/voices/` | Existing checksum-verified `kokoro-v1.0.onnx` and `voices-v1.0.bin` |
| Head and antenna control | GPU speech environment | USB SDK `1.3.1`, or Wireless SDK `1.9.0` / `1.11.0` matching the daemon |
| Jetson USB audio playback | Host system | `paplay`, `pactl`, and `amixer` for the Lite's built-in speaker gain |

The selected GPU platform is **JetPack 7.2 / L4T 39.2.0, CUDA 13.2, Python 3.12,
Linux aarch64, and an Orin GPU (SM 8.7)**. The prebuilt runtime is supplied by the
[assistant's `native-jp72-cu132-py312-sm87-r1` release](https://github.com/NVIDIA-AI-IOT/reachy-mini-jetson-assistant/releases/tag/native-jp72-cu132-py312-sm87-r1).
JetPack's CUDA 13.2 and cuDNN 9 libraries must already be installed; the wheel
does not bundle those system libraries. The setup helper selects the platform
and verifies the GPU wheel. It does not install the assistant's conversation
pipeline or speech-recognition runtime.

The [GPU requirements](../speech/requirements-gpu.txt) and SDK-specific
constraints contain no Kokoro or GPL phonemization packages. The separate
[phonemizer requirements](../speech/requirements-phonemizer.txt) contain no GPU
runtime. The helper starts through a fresh Python executable with isolated
imports and a restricted environment; it is not a fork that keeps an initialized
CUDA session. See [speech licensing](../THIRD-PARTY-NOTICES.md#speech-components-and-distribution) for source attribution
and the remaining distribution requirements.

## Configure the separate environments

Keep an existing assistant environment intact and create new environments with
[the USB installer](jetson-setup.md#3-prepare-kokoro-and-the-reachy-sdk) or
[the Wireless installer](wireless-setup.md#2-create-a-separate-speech-environment).
For example, the USB instructions create this pair:

```dotenv
DND_SPEECH=1
DND_REACHY_MODE=usb
DND_REACHY_SOURCE=/home/jetson/src/reachy-mini-jetson-assistant
DND_SPEECH_PYTHON=/home/jetson/reachy-dnd-chat/.venv-speech/bin/python
DND_PHONEMIZER_PYTHON=/home/jetson/reachy-dnd-chat/.venv-speech-phonemizer/bin/python
DND_VOICE=bm_george
DND_VOICE_SPEED=.92
DND_TTS_PROVIDER=cuda
```

Use your actual **absolute** paths; `.env` does not expand shell variables.
`DND_REACHY_SOURCE` identifies the existing model and voice files, independently
of the two Python environments. `--phonemizer-venv DIR` overrides the installer's
default CPU environment path, which is the GPU environment path plus
`-phonemizer`. Keep `DND_PHONEMIZER_PYTHON` aligned with that selection.

Do not add `kokoro-onnx`, `phonemizer-fork`, or `espeakng-loader` to the GPU
environment, or GPU/ONNX runtimes to the phonemizer environment. Switching only
`DND_TTS_PROVIDER` does not migrate an old mixed environment. Use fresh directories
and point the configuration at them after validation.

Do not run the upstream assistant alongside the D&D game. The game should own
one speech worker and use the existing Reachy daemon. On an 8 GB Nano, a second
loaded speech model also consumes memory needed by Nemotron.

## Opening, speaking gestures, and results

Each adventure's opening first says: “I'm the Dungeon Master, your host for this
Dungeons and Dragons adventure, powered by Hermes Agent on Jetson Orin Nano.”
It plays once when the game starts its opening, followed by the scene. Refreshing
the page does not replay it. New Adventure cancels pending speech and rearms the
introduction for the new game.

Head and antenna poses come from the SDK's
[official emotion recordings](https://huggingface.co/datasets/pollen-robotics/reachy-mini-emotions-library/tree/873ae49f0b89114b7e535eff0c1f7560d21d9357).
Speaking rotates through `welcoming1`, `inquiring1`, `attentive1`, `yes1`,
`curious1`, `cheerful1`, `helpful1`, and `enthusiastic2`. The welcome uses
`welcoming1`, `cheerful1`, and `helpful1`; the winner announcement uses
`success1`, `success2`, `enthusiastic1`, and `proud3`. Each playlist runs during
its spoken line, with smooth SDK transitions and the existing modest travel
scales, then returns to neutral. Recorded sound effects are not played.

Cache all twelve recordings during setup, before running the worker. This is
model/robot-free: instantiate `RecordedMoves` and load each listed name, as in
the [Jetson setup guide](jetson-setup.md). The pinned recording revision is
`873ae49f0b89114b7e535eff0c1f7560d21d9357`; SDK 1.9's loader has no revision
argument. Missing optional clips fall back to available official recordings;
the worker's `ready` log reports `gestures` and `missing_gestures`. Complete the
cache before deployment to get the full variety and celebration sequence.

The final result names the actual winner or tied winners only after all heroes
finish. It plays after the last outcome narration with a `victory` cue. An
adventure with no treasure winner announces that result without celebrating.
These cues share the existing queue and session cancellation, so a reset cannot
replay the previous adventure's victory.

## Choose a speaker

Open **Sound** at the bottom of the game, then use **Speaker** to choose
**Reachy Mini** or a connected USB speaker. Plug external speakers into the
**Jetson**, then select **Refresh** to update the list. HDMI, built-in Jetson
outputs, Bluetooth and network speakers are not offered.

The volume control reads and changes the selected device's listening level.
Changing speakers lets the current line finish; the next reply uses the new
choice. Only one output plays each reply. Reachy's head and antenna movements
continue in both Lite and Wireless modes. Choosing an external speaker does
not change the robot connection or start a second TTS model.

The choice is stored on the host in `runtime/audio-output.json` and survives
**New Adventure** and service restarts. If that speaker is missing, speech
reports it as unavailable; reconnect it or choose another output. The app does
not select a replacement automatically. PipeWire receives per-stream flags to
prevent fallback after unplugging; native PulseAudio can still reroute an
already playing stream under its own policy. Keep the speaker connected during
a reply. The game does not change your desktop's default audio device.

External USB playback needs `paplay` and `pactl` on the Jetson:

```bash
sudo apt-get install pulseaudio-utils
```

Install them only if missing. Preflight checks the saved speaker, so select the
intended output before running it. With a Wireless robot and external USB
speaker, robot media may be disabled or released: speech stays on the Jetson,
and only head/antenna commands go to Reachy. Its daemon must still be running.

## Check the setup

From the game folder, run:

```bash
python3 scripts/check-setup.py --mode robot
```

The checker reads `.env`, inspects the speech package versions and available
ONNX Runtime providers, checks for conflicting CPU and GPU installations, and
checks the voice files and the connection selected by `DND_REACHY_MODE`.
Lite mode checks the local daemon and serial device; Wireless mode checks the
configured network robot and its speech environment. Both check the saved
speaker choice. External USB playback needs the selected Jetson sink, rather
than the Lite's audio sink or the Wireless daemon's media. It does not
load Kokoro, play audio, or move Reachy. Reachability alone does not prove that
the robot can play speech or perform movements.

`CUDAExecutionProvider` in the provider list is a useful prerequisite, but
**a real synthesis is the next check**: CUDA libraries or a model file can still
fail when a session starts. The worker checks the provider of its actual model
session and reports an error if CUDA was requested but that session uses CPU.

The Reachy SDK may require the distribution named `onnxruntime`, while the GPU
package is named `onnxruntime-gpu` and provides that same Python module. The setup
helper handles this specific metadata mismatch and rejects other dependency
errors. Installing both distributions can overwrite shared module files; do not
add the CPU package just to silence the SDK's warning. A dependency warning
mentioning Kokoro or phonemizer in the GPU environment indicates an old or mixed
installation and must be resolved by creating the separate environments above.

## Generate a speech sample

Do this **before starting the game**, or between games. If the game is running,
release its speech worker first. In native mode, stop only the chat service;
this ends the current adventure. Nemotron and the Reachy daemon can stay running:

```bash
systemctl --user stop reachy-dnd-chat.service
```

For an OpenShell deployment, the host bridge owns speech instead. Follow the
[OpenShell runbook](openshell-session.md) to stop that worker before the sample,
then restore that deployment afterward. The native stop/start commands here
are for a native session.

From the game folder, the following command reads your `.env` and writes a short
WAV using your configured interpreter, voice, speed, and provider:

```bash
python3 scripts/config.py --exec python3 - <<'PY_SAMPLE'
import os
from pathlib import Path

source = Path(os.environ.get(
    'DND_REACHY_SOURCE', '/home/jetson/src/reachy-mini-jetson-assistant'))
python = os.environ.get('DND_SPEECH_PYTHON', str(Path('.venv-speech/bin/python').absolute()))
output = Path('runtime/speech-sample.wav').resolve()
output.parent.mkdir(exist_ok=True)
os.execv(python, [
    python, '-m', 'speech.scripts.worker',
    '--source', str(source),
    '--voice', os.environ.get('DND_VOICE', 'bm_george'),
    '--speed', os.environ.get('DND_VOICE_SPEED', '.92'),
    '--provider', os.environ.get('DND_TTS_PROVIDER', 'cuda'),
    '--sample', str(output),
    '--isolation-report', '/tmp/reachy-speech-isolation.json',
])
PY_SAMPLE
```

Expect a `tts_ready` event with `provider: CUDAExecutionProvider` when CUDA is
selected, followed by `sample_ready` with the WAV path, sample rate, audio
duration, and synthesis duration. The sample is mono, 16-bit PCM at 24 kHz.
This mode does **not** connect to Reachy or play through any speaker.

The sample also writes `/tmp/reachy-speech-isolation.json` after real inference.
The report has separate `synthesis` and `phonemizer` entries, each with its process
ID, loaded Python modules, native-library mappings, and any forbidden matches.
Retain it outside the source checkout with the environment inventories when
collecting release evidence. Check that:

- The two process IDs differ and both forbidden-module/library lists are empty.
- The synthesis process reports CUDA use and contains no `kokoro_onnx`,
  `phonemizer`, `espeakng_loader`, or loaded eSpeak library.
- The helper contains phonemizer/eSpeak but no ONNX Runtime, CUDA runtime, or
  cuDNN libraries. This is checked after it has actually phonemized the sample.

A guard failure stops synthesis instead of silently running with mixed imports.
The report proves only the checked processes and execution path on that host.
Robot playback, SDK media imports, and optional tracking must also be exercised
in the intended deployment; the WAV sample does not open those connections.

When the command has finished, restart a native game with:

```bash
./scripts/start.sh
```

## Playback and recovery

Choose a speaker and comfortable nonzero volume under
**Sound**, then start an adventure. The opening should speak once through that
speaker. After a roll, the result and next question should play with Reachy's
head and antenna movements
through playback. Every DM message has a minimum one-second pause before the
next one, including answers, roll prompts and player handoffs. The same timing
applies within a combined reply and between separate replies.
See `runtime/speech.log` for synthesis, playback, cancellation, or motion errors.
If the USB speaker disconnects during the first second of playback, the worker
waits up to three seconds for that same device and retries the existing audio
once. It does not switch speakers or repeat narration interrupted later. Repeated
USB disconnects still require checking the speaker connection and power.
Wireless playback uses uploaded WAV files and SDK WebSocket motion commands.
The daemon has no audible-completion event, so motion duration is estimated
from the WAV length plus a short tail. See the [Wireless guide](wireless-setup.md)
for connection settings, playback behavior, and troubleshooting.

## What if my JetPack is different?

Use the upstream guide for your exact platform. The published JP7.2 wheel is
not interchangeable with a JetPack 6 / Python 3.10 wheel. The installer stops
when it cannot find an exact match.

Building a new ONNX Runtime GPU wheel is a maintainer fallback, not the normal
setup. It needs matching CUDA/cuDNN development packages and substantial build
memory; the upstream guide describes additional swap for an 8 GB Nano. Follow
its [source-build instructions](https://github.com/NVIDIA-AI-IOT/reachy-mini-jetson-assistant/blob/1afddebb493c9fe935a7ddf0dc77633cdfd93217/docs/JETPACK_7_2_SETUP.md#maintainer-installation-and-source-build-fallback)
when adding an unsupported platform.

The game also accepts `DND_TTS_PROVIDER=cpu` as an explicit fallback with a
compatible CPU ONNX Runtime environment. The phonemizer remains a separate
process. This moves neural waveform generation onto the CPU and may increase
synthesis latency and CPU contention with the game. Measure actual reply latency
on the intended hardware before choosing it for interactive play.

## Bounded speech allocations

Kokoro synthesizes short text chunks on its existing CUDA session. Each chunk is
at most 80 characters. If ONNX Runtime reports a recognized memory allocation
failure, only that failed chunk is split into smaller word groups, with at most
three splits. Successful chunks remain ordered and are played once after the
complete reply is ready. This keeps the existing GPU memory cap, voice, selected
speaker and one-second pauses between Dungeon Master messages.

A reset cancels synthesis and discards the unfinished reply, including during
allocation recovery. Unrelated errors and allocation failures that remain after
the retry limit are still reported in `runtime/speech.log`. Recovery events use
`synthesis_retry`; they contain chunk sizes rather than spoken text.
