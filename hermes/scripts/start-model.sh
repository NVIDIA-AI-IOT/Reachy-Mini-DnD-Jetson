#!/usr/bin/env bash
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

# Foreground model server; scripts/start.sh owns the transient service lifecycle.
set -euo pipefail
DND_MODEL_PATH="${DND_MODEL_PATH:-/home/jetson/models/NVIDIA-Nemotron-3.5-Bolt-E4B-GGUF/Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf}"
DND_LLAMA_SERVER="${DND_LLAMA_SERVER:-/home/jetson/reachy2/.build/llama.cpp-cuda13/bin/llama-server}"
DND_MODEL_PORT="${DND_MODEL_PORT:-8081}"
DND_MODEL_NAME="${DND_MODEL_NAME:-nemotron-3.5-bolt-e4b-q4km}"
DND_GPU_LAYERS="${DND_GPU_LAYERS:-99}"
case "${DND_MODEL_MMAP:-on}" in
  on) model_mmap_flag=--mmap ;;
  off) model_mmap_flag=--no-mmap ;;
  *) printf 'DND_MODEL_MMAP must be on or off.\n' >&2; exit 1 ;;
esac
if [[ ! -x "$DND_LLAMA_SERVER" ]]; then
  printf 'llama-server is missing or not executable: %s\n' "$DND_LLAMA_SERVER" >&2
  exit 1
fi
if [[ ! -f "$DND_MODEL_PATH" ]]; then
  printf 'Model GGUF is missing: %s\n' "$DND_MODEL_PATH" >&2
  printf 'See README.md for the pinned download and SHA256 verification.\n' >&2
  exit 1
fi
exec "$DND_LLAMA_SERVER" \
  --model "$DND_MODEL_PATH" \
  --alias "$DND_MODEL_NAME" \
  --host 127.0.0.1 --port "$DND_MODEL_PORT" \
  -ngl "$DND_GPU_LAYERS" -c 4096 -np 1 -b 128 -ub 128 \
  -fa on --cache-ram 0 "$model_mmap_flag" \
  --reasoning off --reasoning-budget 0 \
  --jinja --chat-template-kwargs '{"enable_thinking":false}' \
  --no-mmproj
