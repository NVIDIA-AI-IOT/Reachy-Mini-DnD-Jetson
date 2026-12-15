#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2025 Nous Research
#
# Upstream Hermes excerpts retain this MIT notice:
# Copyright (c) 2025 Nous Research
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# Original adapter: Apache-2.0; embedded upstream Hermes snippets: MIT.
# See THIRD-PARTY-NOTICES.md and LICENSES/MIT.txt for source attribution.
#
# NVIDIA modifications:
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0 AND MIT

"""Fix recent-session expansion in an isolated copy of the pinned Hermes UI.

Both Overview and History reuse Hermes's transcript loader and message renderer.
Open transcripts refresh when the native session poll reports more messages.
No routes, permissions, or model behavior are changed. Reject upstream drift so
an upgrade requires reviewing whether this patch is still needed.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

EXPECTED = 'ee07fbd96dfe8c784a508446f58923a152cf51b32067840f9fcc9cbcd7f2ee2f'
PATCH_ID = 'recent-session-transcript-v1'


def prepare(root: Path):
    path = root / 'web/src/pages/SessionsPage.tsx'
    original = path.read_text()
    if hashlib.sha256(original.encode()).hexdigest() != EXPECTED:
        raise SystemExit('Native dashboard patch refused changed upstream SessionsPage.tsx')
    source = original

    def change(old: str, new: str):
        nonlocal source
        if source.count(old) != 1:
            raise SystemExit(f'Native dashboard patch anchor mismatch: {old[:80]!r}')
        source = source.replace(old, new, 1)

    # Share the existing native loader, spinner, error state and message view.
    state = '''  const [messages, setMessages] = useState<SessionMessage[] | null>(null);
  const [error, setError] = useState<string | null>(null);
'''
    effect_start = original.index('  useEffect(() => {\n    if (!isExpanded || messages !== null) return;')
    effect_end = original.index('\n\n  const sourceKey', effect_start)
    effect = original[effect_start:effect_end]
    panel_start = original.index('        <div className="min-w-0 border-t border-border bg-background/50 p-4">')
    panel_end = original.index('\n      )}', panel_start)
    panel = original[panel_start:panel_end]
    change(state, '')
    change(effect + '\n\n', '')
    change(panel, '        <SessionTranscript key={session.id} sessionId={session.id} messageCount={session.message_count} highlight={searchQuery} />')
    shared_effect = effect.replace('    if (!isExpanded || messages !== null) return;\n', '')
    shared_effect = shared_effect.replace('session.id', 'sessionId').replace('[isExpanded, sessionId, messages]', '[sessionId, messageCount]')
    shared_effect = shared_effect.replace('    let cancelled = false;', '    let cancelled = false;\n    setError(null);')
    shared_panel = panel.replace('highlight={searchQuery}', 'highlight={highlight}')
    transcript = '''function SessionTranscript({ sessionId, messageCount, highlight }: {
  sessionId: string;
  messageCount: number;
  highlight?: string;
}) {
''' + state + '  const { t } = useI18n();\n\n' + shared_effect + '\n\n  return (\n' + shared_panel + '\n  );\n}\n\n'
    change('function SessionRow({', transcript + 'function SessionRow({')

    # Keep the native Overview card; make its entire header a keyboard-accessible
    # toggle. Expanding by ID works even if History is on a different page.
    old_start = '''                  <div
                    key={s.id}
                    className="flex min-w-0 max-w-full flex-col gap-2 border border-border p-3 sm:flex-row sm:items-center sm:justify-between"
                  >
                    <div className="flex min-w-0 flex-1 flex-col gap-1">'''
    new_start = '''                  <div key={s.id} className="min-w-0 max-w-full overflow-hidden border border-border">
                    <button
                      type="button"
                      className="flex w-full min-w-0 max-w-full cursor-pointer flex-col gap-2 p-3 text-left transition-colors hover:bg-secondary/30 focus-visible:outline-2 focus-visible:outline-primary focus-visible:-outline-offset-2 sm:flex-row sm:items-center sm:justify-between"
                      aria-label={`Open session: ${s.title ?? s.preview ?? t.common.untitled}`}
                      aria-expanded={expandedId === s.id}
                      aria-controls={`recent-session-${s.id}`}
                      onClick={() => setExpandedId(expandedId === s.id ? null : s.id)}
                    >
                    <span className="flex min-w-0 flex-1 flex-col gap-1">'''
    change(old_start, new_start)
    change('''                        <p className="font-mondwest normal-case min-w-0 max-w-full text-xs leading-snug text-text-tertiary [overflow-wrap:anywhere]">
                          {s.preview}
                        </p>
                      )}
                    </div>

                    <Badge''', '''                        <span className="font-mondwest normal-case min-w-0 max-w-full text-xs leading-snug text-text-tertiary [overflow-wrap:anywhere]">
                          {s.preview}
                        </span>
                      )}
                    </span>

                    <Badge''')
    change('''                      {s.source ? sourceLabel(s.source) : "local"}
                    </Badge>
                  </div>''', '''                      {s.source ? sourceLabel(s.source) : "local"}
                      <ChevronDown aria-hidden="true" className={`ml-2 h-3 w-3 transition-transform ${expandedId === s.id ? "rotate-180" : ""}`} />
                    </Badge>
                    </button>
                    <div id={`recent-session-${s.id}`} hidden={expandedId !== s.id}>
                      {expandedId === s.id && (
                        <SessionTranscript key={s.id} sessionId={s.id} messageCount={s.message_count} />
                      )}
                    </div>
                  </div>''')
    # The existing five-second overview poll also supplies History's change
    # signal. Continuing games keep their session ID, so message counts must
    # trigger the native silent list refresh as well. Stable counts do no work.
    change('  const newestSeenRef = useRef<string | null>(null);',
           '  const newestSeenRef = useRef<string | null>(null);\n'
           '  const overviewCountsRef = useRef<string | null>(null);')
    change('''          if (shouldRefreshSessions(newestSeenRef.current, newest)) {
            loadSessions(pageRef.current, true);
          }
          newestSeenRef.current = newest;''', '''          const counts = JSON.stringify(r.sessions.map((s) => [s.id, s.message_count]));
          if (shouldRefreshSessions(newestSeenRef.current, newest) ||
              (overviewCountsRef.current !== null && overviewCountsRef.current !== counts)) {
            loadSessions(pageRef.current, true);
          }
          newestSeenRef.current = newest;
          overviewCountsRef.current = counts;''')
    path.write_text(source)
    print(f'Applied native Hermes UI fix: {PATCH_ID}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('checkout', type=Path)
    args = parser.parse_args()
    prepare(args.checkout)
