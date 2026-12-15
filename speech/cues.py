# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fixed game presentation cues, never model-selected motor commands."""

SPEECH_CUES = frozenset(('speaking', 'welcome', 'victory'))


def valid_cue(value):
    return isinstance(value, str) and value in SPEECH_CUES
