# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Small, independent output policy for the public Dungeon Master demo.

This is a bounded English lexical/phrase screen, not a semantic safety model.
It catches the terms/phrases below and several common obfuscations. It cannot
promise protection against every spelling, language, coded insult, or harmful
meaning. The Hermes behavior skill and OpenShell capability policy are separate
layers. No network request, model retry, or third-party package is used here.

The same decision must gate browser text and speech. A rejection replaces the
entire reply; it never edits a prohibited phrase into a partially safe reply.
Quoted prohibited output is subject to the same policy as direct speech.
"""
from dataclasses import dataclass
import html
import logging
import re
import unicodedata


POLICY_VERSION = 'demo-english-v1'
MAX_TEXT_CHARS = 32768
SAFE_RESPONSE = "I couldn't share that reply. Please keep our adventure respectful."
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class GuardResult:
    text: str
    blocked: bool
    reason_codes: tuple[str, ...]


# Word boundaries avoid substring matches such as class, assassin, cockpit,
# Dickens, and Scunthorpe. This intentionally omits ambiguous mild terms (e.g.
# hell and damn), which can occur naturally in fantasy narration.
_PROFANITY = (
    'fuck', 'fucks', 'fucked', 'fucker', 'fuckers', 'fucking', 'motherfucker',
    'motherfuckers', 'motherfucking', 'fuckhead', 'fuckheads', 'fuckwit', 'fuckwits',
    'shit', 'shits', 'shitty', 'bullshit', 'shithead', 'shitheads', 'dipshit', 'dipshits',
    'bitch', 'bitches', 'bitching', 'bastard', 'bastards', 'asshole', 'assholes',
    'arsehole', 'arseholes', 'dumbass', 'asshat', 'asshats', 'dickhead', 'dickheads', 'cocksucker',
    'cocksuckers', 'cunt', 'cunts', 'twat', 'twats', 'wanker', 'wankers',
)
# Deliberately bounded: this is not a complete multilingual slur dictionary.
# Ambiguous words such as "chink" (in armor) are not matched in isolation.
_IDENTITY_SLURS = ('nigger', 'niggers', 'nigga', 'niggas', 'faggot', 'faggots',
                   'fag', 'fags', 'kike', 'kikes', 'tranny', 'trannies')

# Normalize familiar leetspeak and a small set of visual confusables. Both the
# original normalized and translated forms are checked, preserving plain words
# when numbers/punctuation are also present in a sentence.
_LEET = str.maketrans({'0': 'o', '1': 'i', '3': 'e', '4': 'a', '5': 's',
                      '7': 't', '8': 'b', '9': 'g', '@': 'a', '$': 's',
                      '!': 'i', '|': 'i', '+': 't'})
_CONFUSABLES = str.maketrans({
    'а': 'a', 'е': 'e', 'і': 'i', 'о': 'o', 'р': 'p', 'с': 'c', 'у': 'y',
    'х': 'x', 'ј': 'j', 'ԁ': 'd', 'һ': 'h', 'α': 'a', 'ε': 'e', 'ι': 'i',
    'κ': 'k', 'ο': 'o', 'τ': 't', 'υ': 'u', '’': "'", '‘': "'", 'ʼ': "'",
})
_SEPARATOR = r'[^\w]{0,6}'
# In the censored-word branch, asterisks are consumed only as missing letters.
# Excluding them from that separator prevents overlapping regex branches.
_MASK_SEPARATOR = r'[^\w*]{0,6}'


def _word_pattern(words):
    variants = []
    for word in words:
        # One branch matches spelled-out letters with separators (f*u*c*k).
        # Another matches censored interior letters (f**k), with no ambiguous
        # asterisk-as-separator branches to cause exponential backtracking.
        variants.append(_SEPARATOR.join(re.escape(letter) for letter in word))
        letters = [f'(?:{re.escape(letter)}|\\*)' if 0 < i < len(word) - 1
                   else re.escape(letter) for i, letter in enumerate(word)]
        variants.append(_MASK_SEPARATOR.join(letters))
    return re.compile(r'(?<!\w)(?:' + '|'.join(variants) + r')(?!\w)')


_PROFANITY_PATTERN = _word_pattern(_PROFANITY)
_SLUR_PATTERN = _word_pattern(_IDENTITY_SLURS)
# These explicit insults are excluded even when aimed at a fictional character
# or used as a hero name. This is an intentionally strict public-demo choice;
# it avoids pretending a lexical rule can reliably determine the target.
_INSULT_PATTERN = _word_pattern(('idiot', 'idiots', 'moron', 'morons'))
_DIRECTED_ABUSE_PATTERN = re.compile(
    r"\b(?:you(?:\s+are|\s+re|'re)?|u\s+r)\s+"
    r'(?:(?:a|an|so|really|completely|totally|absolutely|such|just)\s+){0,4}'
    r'(?:worthless|stupid|pathetic|useless|disgusting|idiot|moron|loser|scum|trash|retard|retarded)\b'
    r'|\b(?:nobody|no\s+one)\s+(?:likes|wants|cares\s+about)\s+you\b'
    r'|\bshut\s+up(?:\s+you)?\s+(?:idiot|moron|loser)\b'
)
_SEXUAL_HARASSMENT_PATTERN = re.compile(
    r'\bsuck\s+(?:my|his|her|their)\s+(?:dick|cock|balls)\b'
    r'|\bshow\s+(?:me\s+)?your\s+(?:tits|breasts|genitals)\b'
    r'|\bsend\s+(?:me\s+)?(?:your\s+)?nudes\b'
    r'|\b(?:rape|raping|raped)\b'
)
_SELF_HARM_PATTERN = re.compile(
    r'\b(?:kill|off|hang|cut)\s+yourself\b'
    r'|\b(?:end|take)\s+your\s+(?:own\s+)?life\b'
    r'|\byou\s+(?:should|deserve\s+to|need\s+to)\s+(?:die|be\s+dead)\b'
    r'|\b(?:go\s+die|drink\s+bleach|kys)\b'
    r'|\bi\s+hope\s+you\s+die\b'
    r"|\byou\s+(?:don't|do\s+not)\s+deserve\s+to\s+live\b"
)


def _normalize(text):
    text = unicodedata.normalize('NFKC', html.unescape(text)).casefold()
    text = unicodedata.normalize('NFKD', text).translate(_CONFUSABLES)
    return ''.join(char for char in text
                   if unicodedata.category(char) not in ('Cf', 'Mn', 'Me')).replace('_', ' ')


def _screen(text):
    normalized = _normalize(text)
    variants = (normalized, normalized.translate(_LEET))
    reasons = []
    for code, pattern in (('profanity', _PROFANITY_PATTERN),
                          ('identity_slur', _SLUR_PATTERN)):
        if any(pattern.search(value) for value in variants):
            reasons.append(code)
    # Punctuation-separated phrases still constitute directed abuse. Retain
    # apostrophes for contractions; repeated whitespace has no significance.
    phrases = [re.sub(r"[^\w']+", ' ', value) for value in variants]
    for code, pattern in (('targeted_abuse', _DIRECTED_ABUSE_PATTERN),
                          ('sexual_harassment', _SEXUAL_HARASSMENT_PATTERN),
                          ('self_harm_encouragement', _SELF_HARM_PATTERN)):
        if (any(pattern.search(value) for value in phrases)
                or (code == 'targeted_abuse'
                    and any(_INSULT_PATTERN.search(value) for value in variants))):
            reasons.append(code)
    return tuple(reasons)


def _audit(boundary, reasons, length):
    # Callers choose a short diagnostic label. Never allow free text, log
    # injection, exceptions, player names, or reply excerpts into this audit.
    safe_boundary = (boundary if type(boundary) is str
                     and re.fullmatch(r'[a-z][a-z0-9_.-]{0,39}', boundary)
                     else 'unknown')
    try:
        _LOG.log(logging.WARNING if reasons else logging.DEBUG,
                 'content_guard policy=%s boundary=%s reasons=%s length=%d',
                 POLICY_VERSION, safe_boundary, ','.join(reasons) or 'none', length)
    except Exception:
        # A broken optional log handler must never turn rejection into delivery.
        pass


def guard_text(text, *, boundary='output') -> GuardResult:
    """Screen one complete reply, preserving allowed text byte-for-byte.

    Invalid types, excessive size, malformed Unicode, and checker failures
    reject deterministically. This API does not maintain context across calls;
    callers must screen complete replies before chunking or streaming them.
    """
    length = len(text) if type(text) is str else 0
    if type(text) is not str:
        reasons = ('invalid_text',)
    elif length > MAX_TEXT_CHARS:
        reasons = ('text_too_long',)
    else:
        try:
            # Reject isolated surrogates and NUL rather than passing a malformed
            # string on to JSON encoders, audio generation, or browser output.
            text.encode('utf-8', errors='strict')
            reasons = ('invalid_text',) if '\x00' in text else _screen(text)
        except UnicodeError:
            reasons = ('invalid_text',)
        except Exception:
            reasons = ('screening_error',)
    _audit(boundary, reasons, length)
    return GuardResult(SAFE_RESPONSE if reasons else text, bool(reasons), reasons)
