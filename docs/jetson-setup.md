# Set up the demo on a Jetson

If you already tried the [UI preview](../README.md#quick-start) on your Jetson,
reuse that checkout. Otherwise, clone the game into your home directory
on the Jetson. The commands below use `$HOME/reachy-dnd-chat`.

```bash
git clone https://github.com/NVIDIA-AI-IOT/Reachy-Mini-DnD-Jetson.git "$HOME/reachy-dnd-chat"
cd "$HOME/reachy-dnd-chat"
```

You will prepare three things: **Nemotron + Hermes for conversation**, **Kokoro for
speech**, and **Reachy's daemon for movement**. The game launcher connects them.
Reuse working installations; skip the corresponding install commands below.

For **Reachy Mini Wireless**, complete steps 1 and 2, then follow
[Wireless setup](wireless-setup.md) for the robot and speech configuration.

## 1. Check the Jetson

This installation targets an **Orin Nano 8 GB**, with **JetPack 7.2 /
L4T 39.2.0, CUDA 13.2, cuDNN 9, Ubuntu 24.04, and Python 3.12**. You need an
assembled Reachy Mini Lite with its power supply and USB cable, or a Reachy Mini
Wireless on the same network as the Jetson, plus internet for the
initial downloads, and disk space for model files and environments. The Nemotron
GGUF file alone is 6.18 GB; an NVMe drive is useful for builds and storage.

On the Jetson, run:

```bash
uname -m
cat /etc/nv_tegra_release
python3 --version
/usr/local/cuda/bin/nvcc --version
free -h
```

For this configuration, expect `aarch64`, release `R39` revision `2.0`, Python
`3.12`, and CUDA `13.2`. A different JetPack needs its own compatible GPU
packages. The upstream [JetPack 7.2 guide](https://github.com/NVIDIA-AI-IOT/reachy-mini-jetson-assistant/blob/1afddebb493c9fe935a7ddf0dc77633cdfd93217/docs/JETPACK_7_2_SETUP.md)
explains prerequisites; its [JetPack 6 guide](https://github.com/NVIDIA-AI-IOT/reachy-mini-jetson-assistant/blob/1afddebb493c9fe935a7ddf0dc77633cdfd93217/SETUP.md)
covers a different platform; the GPU wheels selected here are not interchangeable
with its JetPack 6 / Python 3.10 packages.

Keep commands in a normal logged-in user session, which owns both audio and
`systemctl --user`. Use `sudo` only where a setup command explicitly needs it.

## 2. Prepare Nemotron and Hermes

### Build llama.cpp, or reuse your CUDA build

The launcher needs a native `llama-server` executable. For a new build on the
matching Jetson, install the build tools, then build the pinned source revision:

```bash
sudo apt update
sudo apt install -y build-essential cmake git curl libssl-dev
mkdir -p "$HOME/src"
git clone https://github.com/ggml-org/llama.cpp.git "$HOME/src/llama.cpp-dnd"
cd "$HOME/src/llama.cpp-dnd"
git checkout 7ba604f1cb61cd14898138e9abc0b4ff2601f180
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DGGML_CUDA=ON \
  -DCMAKE_CUDA_COMPILER=/usr/local/cuda-13.2/bin/nvcc \
  -DCMAKE_CUDA_ARCHITECTURES=87
cmake --build build --target llama-server --parallel 2
./build/bin/llama-server --version
```

Expect a working executable reporting `b10331` / `7ba604f1c`. The CUDA options
follow [llama.cpp's build guide](https://github.com/ggml-org/llama.cpp/blob/7ba604f1cb61cd14898138e9abc0b4ff2601f180/docs/build.md#cuda).
Two build jobs keep memory use more manageable on an 8 GB Nano.

### Download the model

Use NVIDIA's official **NVIDIA-Nemotron-3.5-Bolt-E4B-4GB** repository and its
Q4_K_M GGUF for text-only inference. No vision projector or draft model is
needed. Fetch the pinned artifact and verify it:

```bash
mkdir -p "$HOME/models/NVIDIA-Nemotron-3.5-Bolt-E4B-GGUF"
curl --fail --location --retry 3 --continue-at - \
  'https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB/resolve/1db54d5b12533ff1bcaa8e42cf4c667988a1f1be/Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf' \
  --output "$HOME/models/NVIDIA-Nemotron-3.5-Bolt-E4B-GGUF/Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf"
printf '%s  %s\n' \
  'c8af2b8aea10a690a1d9491db744a9446660173cb38fc489612b556615a69612' \
  "$HOME/models/NVIDIA-Nemotron-3.5-Bolt-E4B-GGUF/Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf" | sha256sum --check
```

Expect `OK`. The file is **6,180,446,208 bytes**, from
[NVIDIA's pinned model repository](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB/tree/1db54d5b12533ff1bcaa8e42cf4c667988a1f1be).
The `4GB` repository name is not the download size or a total demo RAM budget.
The launcher uses a 4,096-token context, one generation slot, 128-token batches,
memory mapping, and disabled reasoning. Keep `DND_MODEL_MMAP=on` for this
configuration. The app prepares the interpretation prompt in the background
at startup and when an adventure becomes ready. It processes the shared skills
and current hero context with a one-token response that is discarded, without
adding history, speaking, or taking a game action. The next question can reuse
that prompt cache; another model task can replace it because there is one slot.
Model weights are downloaded separately and use
[OpenMDW-1.1](https://openmdw.ai/license/1-1/), as declared in the
[pinned model card](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB/blob/1db54d5b12533ff1bcaa8e42cf4c667988a1f1be/README.md).

### Install Hermes, or point to your installation

An existing per-user Hermes install normally lives at
`~/.hermes/hermes-agent`, with its interpreter at `venv/bin/python`. For a new
managed installation, follow [Hermes' official installer](https://hermes-agent.nousresearch.com/docs/getting-started/installation).
This demo provides its own local model settings, so it needs no cloud API key
or Hermes messaging gateway.

For a separate checkout at the **pinned revision**, use Hermes' source-install
layout and keep its environment outside the source tree.
Install `uv` using [its official installer](https://docs.astral.sh/uv/getting-started/installation/) if it is not already available:

```bash
mkdir -p "$HOME/src" "$HOME/.venvs"
git clone https://github.com/NousResearch/hermes-agent.git "$HOME/src/hermes-agent-dnd"
cd "$HOME/src/hermes-agent-dnd"
git checkout b3aa561faffd64f05436e429a6415d175e534ec9
uv venv "$HOME/.venvs/hermes-dnd" --python 3.11
uv pip install --python "$HOME/.venvs/hermes-dnd/bin/python" -e '.[all]'
"$HOME/.venvs/hermes-dnd/bin/python" -c 'from run_agent import AIAgent; print("Hermes import OK")'
```

Expect `Hermes import OK`. This checks the dependency installation, not an LLM
reply. Step 6 verifies an actual conversation. Newer Hermes revisions may change
internal interfaces used by this adapter; use the pinned revision when
reproducing the demo. Python package resolution still depends on upstream
indexes; this repository does not ship a fully offline environment archive.

### Optional dashboard

You can play without installing the Hermes dashboard. The OpenShell image
builds it automatically. See the [developer reference](reference.md#hermes-dashboard-and-openshell-observer)
for a separate build or the read-only viewer.

## 3. Prepare Kokoro and the Reachy SDK

**Wireless users** can skip the USB installation and local daemon in steps
3 and 4. Follow [Wireless setup](wireless-setup.md) for the matching SDK,
then use your Wireless paths in step 5. The Lite uses SDK 1.3.1.

**Use the project's two-environment speech installer.** It reuses the Reachy
assistant's pinned platform manifest and ONNX Runtime GPU wheel without running
the assistant's full installer. The GPU worker does not install or import Kokoro's
GPL phonemization dependency chain; a separate CPU-only helper supplies phonemes.
[Speech setup explained](speech-setup.md) describes the process boundary.

Keep any existing assistant environment intact. For a fresh checkout on the
matching JetPack 7.2 host, set `dnd_demo_dir` to your demo clone and prepare the
pinned source used for platform selection and voice files:

```bash
dnd_demo_dir="$HOME/reachy-dnd-chat"
mkdir -p "$HOME/src"
git clone https://github.com/NVIDIA-AI-IOT/reachy-mini-jetson-assistant.git \
  "$HOME/src/reachy-mini-jetson-assistant"
git -C "$HOME/src/reachy-mini-jetson-assistant" checkout \
  1afddebb493c9fe935a7ddf0dc77633cdfd93217
cd "$dnd_demo_dir"
./speech/scripts/setup-speech.sh \
  --source "$HOME/src/reachy-mini-jetson-assistant" \
  --venv "$dnd_demo_dir/.venv-speech" --check-only
./speech/scripts/setup-speech.sh \
  --source "$HOME/src/reachy-mini-jetson-assistant" \
  --venv "$dnd_demo_dir/.venv-speech"
```

Reuse an existing clean source checkout at that revision instead of cloning it
again. `--check-only` checks the source and exact Jetson platform without
installing packages. The install command creates `.venv-speech` for CUDA synthesis
and SDK 1.3.1, plus `.venv-speech-phonemizer` for CPU-only pronunciation. It refuses
to overwrite either environment. Choose fresh paths when migrating or retrying
an incomplete installation; do not reuse the assistant's mixed `.venv`.

The helper can install missing system prerequisites. Use
`--skip-system-packages` only if they are already installed. The GPU wheel must
match the host's architecture, CUDA, Python, and SM version. If compatibility or
wheel validation fails, follow the [upstream setup guide](https://github.com/NVIDIA-AI-IOT/reachy-mini-jetson-assistant/blob/1afddebb493c9fe935a7ddf0dc77633cdfd93217/docs/JETPACK_7_2_SETUP.md)
for the matching wheel; do not substitute a generic ARM CPU wheel.

### Download and verify voice assets

Choose the paths for your installation. Use the Lite paths below or
replace them with the paths from [Wireless setup](wireless-setup.md#voice-files).
Keep the same shell open for the asset and gesture checks.

```bash
dnd_demo_dir="$HOME/reachy-dnd-chat"
assistant_dir="$HOME/src/reachy-mini-jetson-assistant"
speech_python="$dnd_demo_dir/.venv-speech/bin/python"
```

Download the model and voice files into the assistant checkout. If both
files already exist, skip the downloads and run the checksum check.

```bash
cd "$assistant_dir"
mkdir -p voices
curl --fail --location --retry 3 --continue-at - \
  'https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx' \
  --output voices/kokoro-v1.0.onnx
curl --fail --location --retry 3 --continue-at - \
  'https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin' \
  --output voices/voices-v1.0.bin
```

```bash
(cd "$assistant_dir/voices" && sha256sum --check "$dnd_demo_dir/speech/assets.sha256")
cd "$dnd_demo_dir"
"$speech_python" -c 'import onnxruntime as ort; print(ort.__version__, ort.get_available_providers())'
```

Expect `OK` for both assets and `CUDAExecutionProvider` in the list. A provider
list checks the installed runtime; use the [WAV sample instructions](speech-setup.md#generate-a-speech-sample)
to prove that Kokoro actually generates audio on CUDA. `alsa-utils` supplies the
USB master gain check; the speech setup helper also supplies `paplay` and `pactl`.
Cache the twelve official gestures; this downloads data and reads recordings
without connecting to the robot:

```bash
"$speech_python" - <<'PY_GESTURES'
from reachy_mini.motion.recorded_move import RecordedMoves
moves = RecordedMoves('pollen-robotics/reachy-mini-emotions-library')
for name in ('welcoming1', 'inquiring1', 'attentive1', 'yes1',
             'curious1', 'cheerful1', 'helpful1', 'enthusiastic2',
             'success1', 'success2', 'enthusiastic1', 'proud3'):
    print(name, round(moves.get(name).duration, 2), 'seconds')
PY_GESTURES
```

Expect all twelve names with positive durations. Keep this environment dedicated
to the Jetson speech packages. Use a separate environment for game tests.
Wireless users can now [configure the game](wireless-setup.md#3-select-wireless-in-the-game).

## 4. Connect Reachy Mini Lite

For Wireless, use its on-board daemon and the [network setup guide](wireless-setup.md).

Power Reachy with its supplied adapter, then connect its USB data cable to the
Jetson. Follow the [official Lite connection guide](https://huggingface.co/docs/reachy_mini/platforms/reachy_mini_lite/get_started)
for assembly and hardware details. On Jetson, this demo uses the Python SDK.

```bash
lsusb
ls -l /dev/ttyACM*
pactl list short sinks
pgrep -af reachy-mini-daemon
```

Expect a USB serial device and an audio sink containing `Reachy_Mini_Audio`.
If your account cannot access the serial device, add it to `dialout` and then
log out and back in before continuing:

```bash
sudo usermod -aG dialout "$USER"
```

**Reuse a running Reachy daemon.** If none is running, open a separate terminal
and start one using the environment from step 3:

```bash
"$HOME/reachy-dnd-chat/.venv-speech/bin/reachy-mini-daemon" \
  --localhost-only --no-wake-up-on-start
```

Leave that terminal open. The daemon connects to Reachy; the game will enable
its motors and move its head and antennas when speech starts. Keep room around
the robot. In another terminal, check:

```bash
curl -fsS http://127.0.0.1:8000/api/daemon/status
```

Expect a JSON response with a running daemon and no device error. Do not run the
upstream voice assistant or a separate motion script alongside this game: the
game's speech worker should be the only application controlling speech motions.

## 5. Tell the game where everything is

Return to your `reachy-dnd-chat` clone:

```bash
cd "$HOME/reachy-dnd-chat"
cp -n .env.example .env
```

If you cloned elsewhere, use that folder instead. Edit `.env` with a text
editor. The important paths are:

| Setting | Path to enter |
| --- | --- |
| `DND_LLAMA_SERVER` | Your built `llama-server`, e.g. `/home/jetson/src/llama.cpp-dnd/build/bin/llama-server` |
| `DND_MODEL_PATH` | The downloaded `Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf` file |
| `DND_HERMES_DIR` | Hermes source checkout |
| `DND_HERMES_PYTHON` | Hermes interpreter; for the separate install above, `/home/jetson/.venvs/hermes-dnd/bin/python` |
| `DND_REACHY_SOURCE` | The assistant checkout from step 3 |
| `DND_SPEECH_PYTHON` | The new GPU environment, e.g. `/home/jetson/reachy-dnd-chat/.venv-speech/bin/python` |
| `DND_PHONEMIZER_PYTHON` | Its separate CPU environment, e.g. `/home/jetson/reachy-dnd-chat/.venv-speech-phonemizer/bin/python` |

Use **absolute paths**, replacing `/home/jetson` with your actual home directory.
The `.env` file is data: `$HOME` and shell commands are not expanded. The start
script reads it automatically, and exported environment variables override it.
Use `DND_VOICE=bm_george`, `DND_VOICE_SPEED=.92`, and `DND_TTS_PROVIDER=cuda` for
the default Dungeon Master voice.

For Wireless, [add the robot address and matching speech paths](wireless-setup.md#3-select-wireless-in-the-game)
before running the read-only preflight.

```bash
python3 scripts/check-setup.py --mode robot
```

Resolve reported failures before starting. A stopped language model is normal
at this point—the launcher starts it. Robot mode requires a running Reachy daemon
and access to the selected speaker. For text chat only, set `DND_SPEECH=0` and
use `--mode chat`. Use `--json` to save a report for troubleshooting.

## 6. Start the game

```bash
./scripts/start.sh
curl -fsS http://127.0.0.1:8790/api/health
```

The launcher prints the browser address once ready. Open it, choose your speaker
and a comfortable nonzero volume under **Sound**, then enter a name and start
the adventure. The opening should speak once while you choose a hero.

### Verify a game

Ask **“What is happening here?”** and check that no die rolls. Choose an action
and click the die. Confirm one roll, a spoken result, head and antenna motion
and a quiet gap of at least one second before the next reply. In multiplayer,
only the acting hero should move or lose HP. Confirm that the next player
takes over and that a retired hero is skipped.

Start **New Adventure** while Reachy is speaking. The old audio should stop
and the table should reset. Check audio and movement directly, since worker
health alone cannot tell you what players heard or saw.

For a model-only check using private game instances:

```bash
python3 scripts/config.py --exec python3 hermes/scripts/check-live-individual-health.py
```

Expect `"passed": true` with Hermes responses. It uses the running local model
but does not reset the browser's game or speak. Preflight alone does not prove
CUDA synthesis, audible playback, or movement; the actual turn above does.

To stop:

```bash
./scripts/stop.sh
```

This stops the chat and Nemotron services, resets the in-memory adventure, and leaves
the daemon alone. In the daemon terminal, Ctrl+C stops it when you are finished
with the robot. Nothing in these launchers is enabled automatically at boot.

## Troubleshooting

| What you see | What to check |
| --- | --- |
| Clone says repository not found | Check that you can open [NVIDIA-AI-IOT/Reachy-Mini-DnD-Jetson](https://github.com/NVIDIA-AI-IOT/Reachy-Mini-DnD-Jetson) on GitHub and that the URL matches the clone command above. |
| Missing path in preflight | Open `.env`; use an existing absolute path. Check interpreter paths as well as source folders. |
| CUDA wheel mismatch or only a CPU provider | Compare step 1 with the upstream manifest. Use the matching Jetson wheels and the correct speech interpreter. |
| Model fails to start | Read `runtime/model.log`; check the GGUF checksum, CUDA build, port 8081, and available memory. |
| Prepared narration appears | Read `runtime/narration-diagnostics.jsonl`; Hermes timed out, failed, or returned invalid output. Check `runtime/chat.log` and the pinned Hermes revision. |
| No sound | Raise the selected speaker's volume above 0 under **Sound**, confirm the USB sink with `pactl list short sinks`, then read `runtime/speech.log`. Run as the audio-session user, not with `sudo`. |
| Volume is low even at 100% | The worker checks Reachy's separate USB master gain before playback. Look for `audio_gain_error` in `runtime/speech.log`; do not raise an unrelated speaker's gain. |
| Speech works but Reachy stays still | Check the daemon, serial permissions, and `motion_error` in `runtime/speech.log`. Stop other applications writing robot movements. |
| “Failed to connect to bus” | Run from the logged-in user's terminal; the launchers require that user's systemd session. |
| Changing `.env` has no effect | Stop and start the demo. An active service keeps its original environment. |
| Multiple heroes move on one roll | Each check should move only its actor. If all heroes advance together, the app is running an older shared-party version; rebuild/restart the deployment and start a new game. |

For all settings, log locations, API endpoints, and development tests, see the
[reference](reference.md). Runtime logs can include player messages; keep them
local unless you deliberately share a relevant excerpt.

## Pinned components

| Component | Version or revision |
| --- | --- |
| Jetson | Orin Nano 8 GB; L4T 39.2.0; CUDA 13.2; Python 3.12.3 |
| llama.cpp | `7ba604f1cb61cd14898138e9abc0b4ff2601f180` (`b10331`) |
| Nemotron 3.5 Bolt E4B Q4_K_M | NVIDIA HF revision `1db54d5b12533ff1bcaa8e42cf4c667988a1f1be`; file/hash above |
| Hermes Agent | `b3aa561faffd64f05436e429a6415d175e534ec9` |
| Reachy assistant | `1afddebb493c9fe935a7ddf0dc77633cdfd93217` |
| Reachy Mini SDK | USB `1.3.1`; Wireless `1.9.0` or `1.11.0`, matching the robot daemon |
| Kokoro ONNX | v1.0 model files and `bm_george` voice; adapter derived from `kokoro-onnx` 0.5.0 without importing that package |
| CPU phonemizer | `phonemizer-fork==3.3.2` and `espeakng-loader==0.2.4` in the separate helper environment |
| ONNX Runtime | `1.28.0+reachy.jp72.cu132.sm87`, CUDA execution provider |

The speech installer keeps GPU synthesis and CPU phonemization in separate
environments. Use the setup steps above when changing SDK or runtime versions;
package compatibility depends on the JetPack, Python, and CUDA combination.
