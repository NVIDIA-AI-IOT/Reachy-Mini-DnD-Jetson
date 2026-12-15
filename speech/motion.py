# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Play a fixed selection of official Reachy head and antenna recordings."""

import math


DATASET = 'pollen-robotics/reachy-mini-emotions-library'
GESTURES = ('welcoming1', 'inquiring1', 'attentive1', 'yes1',
            'curious1', 'cheerful1', 'helpful1', 'enthusiastic2')
PLAYLISTS = {
    'speaking': GESTURES,
    'welcome': ('welcoming1', 'cheerful1', 'helpful1'),
    'victory': ('success1', 'success2', 'enthusiastic1', 'proud3'),
}
REST_ANTENNAS = (-0.1745, 0.1745)


class SpeakingMotion:
    def __init__(self):
        import numpy as np
        from reachy_mini.motion.recorded_move import RecordedMoves
        from reachy_mini.utils import create_head_pose
        self.library = RecordedMoves(DATASET)
        self.moves = []
        self.unavailable = []
        # SDK get() only reads the loaded library. A partial/offline cache may
        # lack newer clips; that should not disable every existing gesture.
        for name in dict.fromkeys(name for names in PLAYLISTS.values() for name in names):
            try:
                recorded = self.library.get(name)
                if not math.isfinite(recorded.duration) or recorded.duration <= 0:
                    raise ValueError('Recording has no positive duration')
                self.moves.append((name, recorded))
            except Exception:
                self.unavailable.append(name)
        if not self.moves:
            raise ValueError('No supported official Reachy recordings are cached')
        self._recordings = dict(self.moves)
        fallback = tuple(name for name in GESTURES if name in self._recordings)
        fallback = fallback or tuple(self._recordings)
        self.playlists = {
            cue: tuple(name for name in names if name in self._recordings) or fallback
            for cue, names in PLAYLISTS.items()
        }
        self.neutral_head = create_head_pose()
        self.neutral_antennas = np.asarray(REST_ANTENNAS)
        self.next_index = 0
        self.cue = 'speaking'

    def set_cue(self, cue):
        """Select one fixed playlist before playback, never arbitrary motor commands."""
        if not isinstance(cue, str) or cue not in PLAYLISTS:
            raise ValueError('Unknown Reachy motion cue')
        self.cue = cue

    def begin(self, cue=None):
        # Playback and its recovery paths call begin() without arguments. Keep
        # the utterance's cue, but replay its welcome/victory from the beginning.
        if cue is not None:
            self.set_cue(cue)
        self.cue_index = 0
        self.segment = None
        self.segment_start = 0.0
        self.head = self.neutral_head.copy()
        self.antennas = self.neutral_antennas.copy()
        self.recording = None
        self.active_name = None

    def _pose(self, recorded, t):
        from reachy_mini.utils.interpolation import linear_pose_interpolation
        head, antennas, _ = recorded.evaluate(t)
        # Keep the recorded gesture recognizable, with modest travel for a table demo.
        return (linear_pose_interpolation(self.neutral_head, head, .75),
                self.neutral_antennas + .8 * (antennas - self.neutral_antennas))

    def evaluate(self, elapsed):
        from reachy_mini.motion.goto import GotoMove
        from reachy_mini.utils.interpolation import InterpolationTechnique
        # Use SDK interpolation to enter each recording smoothly, including repeats.
        while self.segment is None or elapsed >= self.segment_start + self.segment.duration:
            if self.segment is not None:
                self.segment_start += self.segment.duration
            if self.recording is None:
                playlist = self.playlists[self.cue]
                index = self.next_index if self.cue == 'speaking' else self.cue_index
                self.active_name = playlist[index % len(playlist)]
                recorded = self._recordings[self.active_name]
                if self.cue == 'speaking':
                    self.next_index += 1
                else:
                    self.cue_index += 1
                target_head, target_antennas = self._pose(recorded, 0.0)
                self.segment = GotoMove(self.head, target_head, self.antennas, target_antennas,
                                        0.0, 0.0, .45, InterpolationTechnique.MIN_JERK)
                self.recording = recorded
                self.entering = True
            elif self.entering:
                self.segment = self.recording
                self.entering = False
            else:
                self.head, self.antennas = self._pose(self.recording, self.recording.duration - 1e-4)
                self.recording = None
                self.segment = None
                continue
        t = max(0.0, elapsed - self.segment_start)
        if self.entering:
            self.head, self.antennas, _ = self.segment.evaluate(t)
        else:
            self.head, self.antennas = self._pose(self.segment, t)
        return self.head, self.antennas
