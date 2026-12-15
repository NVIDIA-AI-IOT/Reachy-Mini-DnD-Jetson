#!/usr/bin/env bash
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
# Load .env as data once. Exported settings always take precedence.
if [[ "${1:-}" != --configured ]]; then
  exec /usr/bin/python3 "$project_dir/scripts/config.py" --exec /bin/bash "$project_dir/scripts/start.sh" --configured "$@"
fi
shift
mkdir -p "$project_dir/runtime"
model_port="${DND_MODEL_PORT:-8081}"
model_url="${DND_MODEL_URL:-http://127.0.0.1:$model_port/v1}"
hermes_dir="${DND_HERMES_DIR:-/home/jetson/.hermes/hermes-agent}"
reachy_source="${DND_REACHY_SOURCE:-/home/jetson/src/reachy-mini-jetson-assistant}"
if [[ "${DND_NARRATOR:-hermes}" != scripted ]]; then
  if ! systemctl --user is-active --quiet reachy-dnd-model.service; then
    systemd-run --user --unit=reachy-dnd-model --collect \
      --property="StandardOutput=append:$project_dir/runtime/model.log" \
      --property="StandardError=append:$project_dir/runtime/model.log" \
      --setenv="DND_MODEL_PATH=${DND_MODEL_PATH:-/home/jetson/models/NVIDIA-Nemotron-3.5-Bolt-E4B-GGUF/Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf}" \
      --setenv="DND_LLAMA_SERVER=${DND_LLAMA_SERVER:-/home/jetson/reachy2/.build/llama.cpp-cuda13/bin/llama-server}" \
      --setenv="DND_MODEL_PORT=$model_port" \
      --setenv="DND_MODEL_NAME=${DND_MODEL_NAME:-nemotron-3.5-bolt-e4b-q4km}" \
      --setenv="DND_MODEL_MMAP=${DND_MODEL_MMAP:-on}" \
      --setenv="DND_GPU_LAYERS=${DND_GPU_LAYERS:-99}" \
      /bin/bash "$project_dir/hermes/scripts/start-model.sh"
  fi
  ready=0
  for attempt in {1..60}; do
    if curl -fsS --max-time 1 "http://127.0.0.1:$model_port/health" >/dev/null 2>&1; then ready=1; break; fi
    if ! systemctl --user is-active --quiet reachy-dnd-model.service; then
      echo "Model failed to start. See $project_dir/runtime/model.log" >&2
      exit 1
    fi
    sleep 1
  done
  if [[ "$ready" != 1 ]]; then echo 'Model readiness timed out.' >&2; exit 1; fi
fi
if systemctl --user is-active --quiet reachy-dnd-chat.service; then
  echo 'Chat is already running. Use scripts/stop.sh before changing its settings.'
else
  systemd-run --user --unit=reachy-dnd-chat --collect \
    --working-directory="$project_dir" \
    --property="StandardOutput=append:$project_dir/runtime/chat.log" \
    --property="StandardError=append:$project_dir/runtime/chat.log" \
    --setenv="DND_NARRATOR=${DND_NARRATOR:-hermes}" \
    --setenv="DND_MODEL_URL=$model_url" \
    --setenv="DND_MODEL_NAME=${DND_MODEL_NAME:-nemotron-3.5-bolt-e4b-q4km}" \
    --setenv="DND_HERMES_DIR=$hermes_dir" \
    --setenv="DND_HERMES_PYTHON=${DND_HERMES_PYTHON:-$hermes_dir/venv/bin/python}" \
    --setenv="DND_SPEECH=${DND_SPEECH:-1}" \
    --setenv="DND_REACHY_MODE=${DND_REACHY_MODE:-usb}" \
    --setenv="DND_REACHY_HOST=${DND_REACHY_HOST:-reachy-mini.local}" \
    --setenv="DND_REACHY_PORT=${DND_REACHY_PORT:-8000}" \
    --setenv="DND_REACHY_SOURCE=$reachy_source" \
    --setenv="DND_SPEECH_PYTHON=${DND_SPEECH_PYTHON:-$project_dir/.venv-speech/bin/python}" \
    --setenv="DND_PHONEMIZER_PYTHON=${DND_PHONEMIZER_PYTHON:-}" \
    --setenv="DND_VOICE=${DND_VOICE:-bm_george}" \
    --setenv="DND_VOICE_SPEED=${DND_VOICE_SPEED:-.92}" \
    --setenv="DND_TTS_PROVIDER=${DND_TTS_PROVIDER:-cuda}" \
    /usr/bin/python3 "$project_dir/app.py" --host "${DND_HOST:-0.0.0.0}" --port "${DND_PORT:-8790}"
fi
for attempt in {1..20}; do
  if curl -fsS --max-time 1 "http://127.0.0.1:${DND_PORT:-8790}/api/health" >/dev/null 2>&1; then
    echo "Open http://127.0.0.1:${DND_PORT:-8790} on the Jetson, or its LAN address from your browser."
    exit 0
  fi
  sleep 1
done
echo "Chat failed to become ready. See $project_dir/runtime/chat.log" >&2
exit 1
