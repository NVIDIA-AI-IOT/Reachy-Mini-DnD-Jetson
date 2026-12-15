---
name: reachy-mini-setup
description: Set up or troubleshoot Reachy-Mini-DnD-Jetson, including local Hermes/Nemotron, Kokoro speech, Reachy Mini Lite USB or Wireless network playback, and the existing robot daemon. Use for reproducing the demo or checking a missing dependency; ordinary story or UI edits do not need this skill.
---
<!--
SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# Reachy-Mini-DnD-Jetson setup

Work from the `reachy-dnd-chat` repository root. The goal is a working demo in
the user's requested mode: UI preview, local chat, or speaking robot. Keep the
user's existing models, environments, game settings, and running services when
they already satisfy that mode.

## Inspect the environment

1. Read the [setup guide](../../docs/jetson-setup.md), inspect the checkout's
   status, and identify `DND_REACHY_MODE` (`usb` by default, or `wireless`). Run
   `python3 scripts/check-setup.py --mode ui`, `--mode chat`, or `--mode robot`
   as appropriate. Add `--json` for a report. This checker is
   read-only and does not load models, make sound, or move motors.
2. For Jetson inference or robot setup, confirm architecture, L4T/JetPack, CUDA,
   Python, memory, configured interpreter paths, and available disk space.
   Compare the result with the guide's pinned components. A nonmatching platform
   needs its own supported runtime, not assumed compatibility.
3. Check failures at their layer: llama-server/GGUF/Hermes for chat; Kokoro
   assets and ONNX providers for speech; USB serial permissions/audio sink/local
   daemon for Lite, or the explicit remote host/port and a matching SDK/daemon
   pair (1.9.0 or 1.11.0) for Wireless. Also inspect the saved speaker under Sound: an external USB choice
   needs Jetson `paplay`/`pactl` and that sink, while only Reachy's own Wireless
   speaker requires enabled daemon media. A stopped Nemotron server before `start.sh` is normal. The
   selected robot daemon must already be running for robot mode.

## Apply the requested setup

- Use the guide's pinned sources and model checksum when reproducing the known
  setup. Preserve existing environments; do not replace a working Jetson CUDA
  wheel with a generic `aarch64` package. The project's speech installer uses the
  pinned assistant's platform check and GPU manifest without running its full
  installer or vision/voice pipeline.
- For speech, use [the TTS guide](../../docs/speech-setup.md) and
  `speech/scripts/setup-speech.sh` to create a new GPU/SDK environment plus a
  separate CPU-only phonemizer environment. Never reuse the old mixed assistant
  environment. Set `DND_SPEECH_PYTHON` and `DND_PHONEMIZER_PYTHON` accordingly;
  keep Kokoro/phonemizer/eSpeak imports out of the GPU process. Verify voice assets
  with `speech/assets.sha256`, real synthesis, and the post-synthesis process
  report. A provider list alone does not prove synthesis or isolation. Do not
  install CPU `onnxruntime` alongside `onnxruntime-gpu`, which shares its import.
- For a first Wireless connection, use the [connection guide](../../docs/wireless-setup.md#1-connect-to-reachy).
  Try the shared-network hostname/IP first; if the robot advertises its hotspot,
  the Jetson can use a spare Wi-Fi interface while retaining Ethernet internet.
  Keep that profile from changing the default route or DNS; identify the actual
  robot address from the connection rather than assuming `10.42.0.1`.
  Read daemon status before installing dependencies. Both matching SDK/daemon
  pairs, 1.9.0 and 1.11.0, are supported. A 1.9.0 robot does not need an update;
  choose its matching SDK. Connection success alone does not authorize or require
  a robot software update.
- For Wireless, follow [its setup guide](../../docs/wireless-setup.md) and
  use `speech/scripts/setup-wireless.sh` with a new environment. Preserve the
  working USB SDK 1.3.1 environment. Pass `--sdk-version 1.9.0` for a 1.9.0
  daemon, or `--sdk-version 1.11.0` for a 1.11.0 daemon (the installer default).
  Set `DND_SPEECH_PYTHON` to that separate interpreter and
  `DND_PHONEMIZER_PYTHON` to its CPU helper; the 1.9.0 setup uses
  `/home/jetson/.venvs/reachy-dnd-wireless-1.9/bin/python` and
  `/home/jetson/.venvs/reachy-dnd-wireless-1.9-phonemizer/bin/python`, with original
  voice files.
  The helper restores the verified GPU runtime after the
  full SDK install and rejects unrelated dependency conflicts. SDK imports need
  PyGObject/GLib even though playback uses HTTP WAV upload and control uses
  WebSocket. The default speech path uses no Jetson WebRTC plugin or camera/microphone stream.
  Optional background face tracking follows [its guide](../../docs/wireless-setup.md#optional-background-face-tracking):
  a video-only receiver and CPU YuNet share the existing worker and motor writer;
  do not launch another assistant or enable the daemon's separate tracking controller.
  Preflight reads remote status/version without creating a robot client; do not
  instantiate `ReachyMini(media_backend="no_media")` as a harmless diagnostic,
  because that can release the robot's media hardware.
- Configure `.env` with literal `DND_*` values and absolute paths. `start.sh` and
  `check-setup.py` load it automatically; exported variables win. It is not a
  shell script and does not expand `$HOME`. Use the [reference](../../docs/reference.md)
  for other settings and direct-app launch details.
- Preserve an active Reachy daemon. If no daemon exists and robot bring-up is
  in scope, use the documented SDK launch command. Keep one speech/motion
  application controlling Reachy; do not start a second Kokoro worker to test
  a live one. Jetson model and TTS allocations share the same small memory pool.
- Preserve the explicit speaker choice in **Sound → Speaker**. **Reachy Mini**
  uses its Lite USB sink or configured Wireless speaker; a listed external USB
  speaker targets only that selected Jetson sink. Refresh after connecting one.
  The opaque ID is saved in host `runtime/audio-output.json`, independent of
  adventure resets. Do not replace a missing choice or change the system default.
  Selection changes take effect next reply; only one output plays each line.
  Keep the selected speaker attached during playback: PipeWire honors per-stream
  no-fallback properties, while native PulseAudio can reroute an existing stream.
  Reachy's separate USB master-gain adjustment applies only to its own speaker.
  For Wireless speaker volume, use SDK control; its REST setter plays a test beep.
- For a native deployment, start with `./scripts/start.sh` once checks pass.
  A launch configuration change needs stopping/restarting the demo, which resets its in-memory game. Speaker selection applies live on the next reply.
  Its stop script stops both demo services and leaves the robot daemon alone.
  OpenShell deployments follow [their runbook](../../docs/openshell-session.md):
  the trusted host bridge owns speech and receives Wireless settings; do not
  broaden sandbox robot access or start a native game alongside it.
  Apply installation and hardware actions within the user's requested scope;
  a read-only diagnosis request alone is not a request to reinstall or move it.

## Confirm operation

Rerun the failed preflight layer. For UI-only work, use the README's scripted,
speech-disabled preview; no robot or model should be started. For local chat,
verify a question produces a reply without a roll and a proposed action waits
for die confirmation. The optional private Hermes check in the guide does not
mutate the public game.

For robot setup, start one party and complete one short turn: the opening plays
once, the selected speaker plays the result and next question, the head and
antennas move through playback, and a reset cancels speech. Confirm a one-second
gap between DM messages. Inspect the speech log for provider, playback completion,
and errors. Preflight reads configuration and device status; confirm audibility
and motion at the robot. Wireless playback completion is estimated from PCM
duration, not a daemon completion event. Keep the user's chosen speaker and
volume, and perform hardware actions within the requested scope.

Keep credentials, model weights, voice files, and player logs out of commits.
This skill ships with this repository; it is setup guidance, not an additional
Hermes game agent or a runtime dependency.
