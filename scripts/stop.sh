#!/usr/bin/env bash
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

set -euo pipefail
for unit in reachy-dnd-chat.service reachy-dnd-model.service; do
  if [[ "$(systemctl --user show "$unit" --property=LoadState --value)" != not-found ]]; then
    systemctl --user stop "$unit"
  fi
done
