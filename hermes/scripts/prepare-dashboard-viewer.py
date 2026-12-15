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

"""Adapt the pinned native Hermes frontend to the game's read-only API.

Run only against an isolated copy. Every input is fingerprinted before any
write; a changed upstream revision requires an explicit review of this adapter.
The original React pages and components remain in use. Server-side permissions,
not these presentation guards, enforce read-only access.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

EXPECTED = {'lib/dashboard-flags.ts': '3ea7399273b663afd94419ada45f97749d203327c8b31362148211427457b2b4',
 'App.tsx': '0cd1238953f9666dc2e1a624211ebe1b74f289a67deb3096525b13071ca8b399',
 'pages/SessionsPage.tsx': 'ee07fbd96dfe8c784a508446f58923a152cf51b32067840f9fcc9cbcd7f2ee2f',
 'pages/SkillsPage.tsx': '0dea99c29201b20c3d9eaf53bff90a3d3f41f34bab98e41adf8369bc1989a102',
 'components/SkillEditorDialog.tsx': 'fe6084909ab16cb8e7e143a1af41ab111e83438287eaa5da5e4ecab5fbd54e0e',
 'pages/ModelsPage.tsx': 'ed1f51e2d38b5e4ba4b47867172e657edf1af45862684cb1b03318e401c44ce2',
 'pages/LogsPage.tsx': '3cc1186530f6bf9eba8b0c3c074f59e3b5570d14b12ad14b8e08bc6a86ea28bd'}


def prepare(root: Path):
    source = root / 'web/src'
    files = {}
    for name, digest in EXPECTED.items():
        path = source / name
        content = path.read_bytes()
        if hashlib.sha256(content).hexdigest() != digest:
            raise SystemExit(f'Viewer adaptation refused changed upstream source: {name}')
        files[name] = content.decode()

    def change(name, old, new, count=1):
        text = files[name]
        if text.count(old) != count:
            raise SystemExit(f'Viewer adaptation anchor mismatch: {name}: {old[:70]!r}')
        files[name] = text.replace(old, new)

    def wrap(name, first, last):
        text = files[name]
        start = text.index(first)
        end = text.index(last, start) + len(last)
        change(name, text[start:end], '{!GAME_VIEWER && <>\n' + text[start:end] + '\n</>}')

    def imported(name):
        files[name] = 'import { GAME_VIEWER } from "@/lib/game-viewer";\n' + files[name]

    name = 'lib/dashboard-flags.ts'
    imported(name)
    change(name, '  return true;', '  return !GAME_VIEWER && window.__HERMES_DASHBOARD_EMBEDDED_CHAT__ !== false;')

    name = 'App.tsx'
    imported(name)
    change(name, '  const builtinRoutes = useMemo(',
           '  const viewerRoutes = new Set(["/", "/sessions", "/models", "/logs", "/skills"]);\n\n  const builtinRoutes = useMemo(')
    change(name, '      ...BUILTIN_ROUTES_CORE,',
           '      ...Object.fromEntries(Object.entries(BUILTIN_ROUTES_CORE).filter(\n        ([path]) => !GAME_VIEWER || viewerRoutes.has(path))),')
    change(name, '    return showTokenAnalytics\n      ? base\n      : base.filter((n) => n.path !== "/analytics");',
           '    if (GAME_VIEWER) return base.filter((n) => viewerRoutes.has(n.path));\n    return showTokenAnalytics\n      ? base\n      : base.filter((n) => n.path !== "/analytics");')
    change(name, '  useEffect(() => {\n    api\n      .getConfig()',
           '  useEffect(() => {\n    if (GAME_VIEWER) return;\n    api\n      .getConfig()')
    wrap(name, '<ProfileSwitcher collapsed={isDesktopCollapsed} />', '<ProfileSwitcher collapsed={isDesktopCollapsed} />')
    wrap(name, '<SidebarSystemActions\n', '              tooltipWarmRef={tooltipWarmRef}\n            />')
    wrap(name, '<AuthWidget />', '<AuthWidget />')
    # Theme/font choices persist through unavailable admin endpoints. Keep the
    # language switcher (local presentation) but omit the management selector.
    wrap(name, '<SidebarIconWithTooltip\n                  collapsed={isDesktopCollapsed}\n                  label={t.theme?.switchTheme', '                </SidebarIconWithTooltip>')

    name = 'pages/SessionsPage.tsx'
    imported(name)
    change(name, 'useState<SessionsView>("overview")', 'useState<SessionsView>(GAME_VIEWER ? "list" : "overview")')
    change(name, '    platformEntries.length > 0 || recentSessions.length > 0;',
           '    !GAME_VIEWER && (platformEntries.length > 0 || recentSessions.length > 0);')
    change(name, '    setEnd(\n      <Button\n        outlined\n        size="sm"\n        onClick={() => setPruneOpen(true)}',
           '    setEnd(\n      GAME_VIEWER ? null : <Button\n        outlined\n        size="sm"\n        onClick={() => setPruneOpen(true)}')
    wrap(name, '      <Button\n        ghost\n        size="icon"\n        className="text-muted-foreground hover:text-foreground"\n        aria-label="Rename session"',
         '        <Trash2 />\n      </Button>')
    wrap(name, '        <span className="flex shrink-0 items-center pt-0.5">\n          <Checkbox', '        </span>')
    change(name, '{showList && emptyCount > 0 && !isSearching && (', '{!GAME_VIEWER && showList && emptyCount > 0 && !isSearching && (')
    change(name, '{!isSearching && (\n              <Button\n                outlined\n                size="sm"\n                className="shrink-0"\n                disabled={importingSessions}',
           '{!GAME_VIEWER && !isSearching && (\n              <Button\n                outlined\n                size="sm"\n                className="shrink-0"\n                disabled={importingSessions}')
    change(name, '{showList && selectedIds.size > 0 && (', '{!GAME_VIEWER && showList && selectedIds.size > 0 && (')

    name = 'pages/SkillsPage.tsx'
    imported(name)
    wrap(name, '                <PanelItem\n                  icon={Search}\n                  label="Browse hub"', '                />')
    wrap(name, '                    <Button\n                      size="sm"\n                      outlined\n                      onClick={openLearn}',
         '                      New skill\n                    </Button>')
    change(name, 'disabled={toggling}', 'disabled={GAME_VIEWER || toggling}')
    change(name, 'title="Edit SKILL.md"', 'title={GAME_VIEWER ? "View SKILL.md" : "Edit SKILL.md"}')
    change(name, 'aria-label={`Edit ${skill.name}`}', 'aria-label={`${GAME_VIEWER ? "View" : "Edit"} ${skill.name}`}')
    # The original file dialog provides the same source view without a write UI.
    name = 'components/SkillEditorDialog.tsx'
    imported(name)
    change(name, '{isEdit ? `Edit skill: ${editName}` : "New skill"}',
           '{GAME_VIEWER ? `View skill: ${editName}` : isEdit ? `Edit skill: ${editName}` : "New skill"}')
    change(name, '          {isEdit\n            ? "Rewrite this skill',
           '          {GAME_VIEWER ? "Gameplay instructions loaded by Hermes. Read only." : isEdit\n            ? "Rewrite this skill')
    change(name, '              spellCheck={false}', '              spellCheck={false}\n              readOnly={GAME_VIEWER}')
    change(name, '            Cancel\n          </Button>', '            {GAME_VIEWER ? "Close" : "Cancel"}\n          </Button>')
    wrap(name, '          <Button\n            size="sm"\n            className="uppercase"\n            onClick={handleSave}',
         '            {saving ? "Saving…" : isEdit ? "Save changes" : "Create skill"}\n          </Button>')

    name = 'pages/ModelsPage.tsx'
    imported(name)
    change(name, '  useEffect(() => {\n    api\n      .getConfig()',
           '  useEffect(() => {\n    if (GAME_VIEWER) return;\n    api\n      .getConfig()')
    change(name, '  useEffect(() => {\n    api.getMoaModels()',
           '  useEffect(() => {\n    if (GAME_VIEWER) return;\n    api.getMoaModels()')
    change(name, '<CardTitle className="text-sm">Model Settings</CardTitle>',
           '<CardTitle className="text-sm">{GAME_VIEWER ? "Game model" : "Model Settings"}</CardTitle>')
    change(name, '            applies to new sessions',
           '            {GAME_VIEWER ? "read only · used by this adventure" : "applies to new sessions"}')
    wrap(name, '          <Button\n            size="sm"\n            onClick={() => setPicker({ kind: "main" })}',
         '            Change\n          </Button>')
    wrap(name, '        {/* Auxiliary tasks summary + open modal */}', '\n        {picker && (')
    # The last anchor is the next expression, outside the wrapped summaries.
    change(name, '\n        {picker && (\n</>}', '\n</>}\n        {picker && (')
    wrap(name, '            <UseAsMenu\n', '              onAssigned={onAssigned}\n            />')
    change(name, '{!showTokens && (', '{!GAME_VIEWER && !showTokens && (')

    name = 'pages/LogsPage.tsx'
    imported(name)
    change(name, 'const LEVELS = ["ALL", "DEBUG", "INFO", "WARNING", "ERROR"] as const;',
           'const LEVELS = GAME_VIEWER ? ["ALL", "INFO"] as const : ["ALL", "DEBUG", "INFO", "WARNING", "ERROR"] as const;')
    change(name, '{formatFilterLabel(file)} · {formatFilterLabel(level)}',
           '{GAME_VIEWER ? "GAME" : formatFilterLabel(file)} · {formatFilterLabel(level)}')
    wrap(name, '        <FilterGroup label={t.logs.file}', '        </FilterGroup>')
    wrap(name, '        <FilterGroup label={t.logs.component}', '        </FilterGroup>')
    change(name, '{file}.log', '{GAME_VIEWER ? "Game request log" : `${file}.log`}')

    for name, text in files.items():
        (source / name).write_text(text)
    (source / 'lib/game-viewer.ts').write_text('''/** Presentation mode; server permissions enforce read-only access. */
declare global {
  interface Window { __HERMES_GAME_VIEWER__?: boolean; }
}
export const GAME_VIEWER = window.__HERMES_GAME_VIEWER__ === true;
''')
    print(f'Adapted {len(files)} pinned Hermes frontend files for the game viewer.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('checkout', type=Path)
    args = parser.parse_args()
    prepare(args.checkout.resolve())
