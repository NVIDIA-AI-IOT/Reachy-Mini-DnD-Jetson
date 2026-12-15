# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Small speech-only wording fixes for the Dungeon Master's Kokoro voice."""
import re


# Keep identifiers such as playerD20, D20_token, and room-D20 intact.
_D20 = re.compile(r"(?<![\w-])d(?:[ \t]*-[ \t]*|[ \t]*)20(?![\w-]|\.\d)", re.IGNORECASE)
_BARE_ROLL = re.compile(r"(\broll[ \t]+)(twenty-sided die\b)", re.IGNORECASE)
# Only direct prompts at the start of a sentence/after a speaker label.
# Narrative text such as "the goblins roll the dice" keeps its original meaning.
_ROLL_DICE_PROMPT = re.compile(
    r"(^|[.!?:][ \t\n]+)(roll)(?:[ \t]+the)?[ \t]+dice\b", re.IGNORECASE
)


def spoken_text(text):
    """Expand game shorthand without changing the browser's chat text."""
    text = _D20.sub('twenty-sided die', text)
    text = _BARE_ROLL.sub(r'\1the \2', text)

    def direct_roll(match):
        command = 'Make your roll' if match[2][0].isupper() else 'make your roll'
        return match[1] + command

    return _ROLL_DICE_PROMPT.sub(direct_roll, text)
