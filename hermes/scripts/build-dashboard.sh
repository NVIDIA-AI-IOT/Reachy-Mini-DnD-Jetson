#!/usr/bin/env bash
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

# Build the pinned Hermes frontend, optionally with the read-only game viewer adapter.
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: build-dashboard.sh [--native] [--check] [HERMES_CHECKOUT]

Build the pinned Hermes web workspace into hermes_cli/web_dist.
The default read-only viewer adaptation is applied only to a temporary source copy.
--native builds the upstream frontend and bundled Chat terminal, including
the recent-session navigation fix, without the viewer adapter. Node runs the terminal bundle without npm at runtime.
HERMES_CHECKOUT defaults to DND_HERMES_DIR, then ~/.hermes/hermes-agent.
--check verifies prerequisites without installing packages or building files.
Run this during setup, before starting the game. It refreshes the checkout's
bundle from an isolated npm ci build. The checkout and lockfile stay unchanged.
USAGE
}

check_only=0
build_mode="viewer"
checkout_argument=""
while (( $# )); do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --check) check_only=1 ;;
    --native) build_mode="native" ;;
    -*) usage >&2; exit 2 ;;
    *)
      if [[ -n "$checkout_argument" ]]; then
        usage >&2
        exit 2
      fi
      checkout_argument="$1"
      ;;
  esac
  shift
done
hermes_checkout="${checkout_argument:-${DND_HERMES_DIR:-$HOME/.hermes/hermes-agent}}"
marker_name="reachy-game-viewer.json"
if [[ "$build_mode" == native ]]; then
  marker_name="hermes-native-dashboard.json"
fi
hermes_checkout="$(cd -- "$hermes_checkout" && pwd)"
expected_revision="${DND_HERMES_REVISION:-b3aa561faffd64f05436e429a6415d175e534ec9}"
for command_name in git node npm python3 tar mktemp; do
  if ! command -v "$command_name" >/dev/null 2>&1; then
    printf 'Missing %s. Install Node.js >=22.22.0 with a compatible npm before building.\n' "$command_name" >&2
    exit 1
  fi
done
if [[ ! -f "$hermes_checkout/package-lock.json" || ! -f "$hermes_checkout/web/package.json" ]]; then
  printf 'Expected the complete Hermes checkout with its root package-lock.json: %s\n' "$hermes_checkout" >&2
  exit 1
fi
actual_revision="$(git -C "$hermes_checkout" rev-parse HEAD)"
if [[ "$actual_revision" != "$expected_revision" ]]; then
  printf 'Expected Hermes revision %s; found %s. Use the documented checkout.\n' "$expected_revision" "$actual_revision" >&2
  exit 1
fi
if ! git -C "$hermes_checkout" diff --quiet HEAD -- package.json package-lock.json web apps/shared; then
  printf 'Local frontend changes are preserved; this build uses only the pinned committed sources.\n' >&2
fi
npm_version="$(npm --version)"
node - "$npm_version" <<'NODE'
const nodeVersion = process.versions.node.split('.').map(Number);
const npmVersion = process.argv[2].split('.').map(Number);
const atLeast = (actual, minimum) => {
  for (let i = 0; i < 3; i++) {
    if (actual[i] !== minimum[i]) return actual[i] > minimum[i];
  }
  return true;
};
if (!atLeast(nodeVersion, [22, 22, 0])) {
  console.error('Hermes requires Node.js >=22.22.0.');
  process.exit(1);
}
// Match the tested checkout's engines.npm range. The excluded npm releases
// have upstream workspace issues; do not silently rewrite the lockfile.
if (atLeast(npmVersion, [11, 10, 0]) && !atLeast(npmVersion, [11, 17, 0])) {
  console.error('Use npm <11.10.0 or >=11.17.0, as required by Hermes.');
  process.exit(1);
}
NODE
printf 'Hermes frontend prerequisites ready: Node %s, npm %s.\n' "$(node --version)" "$npm_version"
if (( check_only )); then
  if [[ -s "$hermes_checkout/hermes_cli/web_dist/index.html" && -s "$hermes_checkout/hermes_cli/web_dist/$marker_name" ]]; then
    printf 'A %s dashboard bundle is already present. No files changed.\n' "$build_mode"
  else
    printf 'The %s dashboard bundle is missing. Run again without --check to build it.\n' "$build_mode"
  fi
  exit 0
fi
adapter_directory="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
adapter_path="$adapter_directory/prepare-dashboard-viewer.py"
native_patch_path="$adapter_directory/prepare-native-dashboard.py"
if [[ "$build_mode" == viewer && ! -f "$adapter_path" ]]; then
  printf 'Missing pinned game-viewer source adapter: %s\n' "$adapter_path" >&2
  exit 1
fi
if [[ "$build_mode" == native && ! -f "$native_patch_path" ]]; then
  printf 'Missing pinned native dashboard fix: %s\n' "$native_patch_path" >&2
  exit 1
fi
build_directory="$(mktemp -d -t reachy-hermes-dashboard.XXXXXXXX)"
bundle_stage=""
previous_bundle=""
tui_stage=""
previous_tui=""
cleanup() {
  if [[ -n "$previous_bundle" && -d "$previous_bundle" && ! -d "$hermes_checkout/hermes_cli/web_dist" ]]; then
    mv -- "$previous_bundle" "$hermes_checkout/hermes_cli/web_dist"
  fi
  if [[ -n "$previous_tui" && -d "$previous_tui" && ! -d "$hermes_checkout/ui-tui/dist" ]]; then
    mv -- "$previous_tui" "$hermes_checkout/ui-tui/dist"
  fi
  rm -rf -- "$build_directory"
  [[ -z "$bundle_stage" ]] || rm -rf -- "$bundle_stage"
  [[ -z "$previous_bundle" ]] || rm -rf -- "$previous_bundle"
  [[ -z "$tui_stage" ]] || rm -rf -- "$tui_stage"
  [[ -z "$previous_tui" ]] || rm -rf -- "$previous_tui"
}
trap cleanup EXIT
# Export tracked sources only; no personal state, local modifications, or
# credentials enter the isolated build. Fingerprints reject upstream drift.
git -C "$hermes_checkout" archive HEAD | tar -x -C "$build_directory"
if [[ "$build_mode" == viewer ]]; then
  python3 "$adapter_path" "$build_directory"
else
  python3 "$native_patch_path" "$build_directory"
fi
cd "$build_directory"
workspace_args=(--workspace web)
if [[ "$build_mode" == native ]]; then
  workspace_args+=(--workspace ui-tui)
fi
CI=1 npm ci "${workspace_args[@]}" --include=dev --no-audit --no-fund
CI=1 npm run build --workspace web
if [[ "$build_mode" == native ]]; then
  CI=1 npm run build --workspace ui-tui
  if [[ ! -s ui-tui/dist/entry.js ]]; then
    printf 'The Hermes Chat build did not produce ui-tui/dist/entry.js.\n' >&2
    exit 1
  fi
  node --check ui-tui/dist/entry.js
fi
if [[ ! -s hermes_cli/web_dist/index.html ]]; then
  printf 'The Hermes build did not produce hermes_cli/web_dist/index.html.\n' >&2
  exit 1
fi
python3 - "$expected_revision" "$marker_name" <<'MARKER'
import json
from pathlib import Path
import sys
bundle = Path('hermes_cli/web_dist')
for marker in ('reachy-game-viewer.json', 'hermes-native-dashboard.json'):
    (bundle / marker).unlink(missing_ok=True)
(bundle / sys.argv[2]).write_text(json.dumps({
    'version': 1, 'hermes_revision': sys.argv[1],
    'patches': ['recent-session-transcript-v1'] if sys.argv[2] == 'hermes-native-dashboard.json' else [],
}) + '\n')
MARKER
# Publish the original self-contained terminal before the native dashboard.
# HERMES_TUI_DIR points the upstream launcher here; runtime npm is unnecessary.
if [[ "$build_mode" == native ]]; then
  mkdir -p "$hermes_checkout/ui-tui"
  tui_stage="$(mktemp -d "$hermes_checkout/ui-tui/.dist-build.XXXXXXXX")"
  cp -a ui-tui/dist/. "$tui_stage/"
  if [[ -e "$hermes_checkout/ui-tui/dist" ]]; then
    previous_tui="$hermes_checkout/ui-tui/.dist-previous-$$"
    mv -- "$hermes_checkout/ui-tui/dist" "$previous_tui"
  fi
  mv -- "$tui_stage" "$hermes_checkout/ui-tui/dist"
  tui_stage=""
fi
# Publish a complete web bundle, including its compatibility marker, together.
mkdir -p "$hermes_checkout/hermes_cli"
bundle_stage="$(mktemp -d "$hermes_checkout/hermes_cli/.web_dist-build.XXXXXXXX")"
cp -a hermes_cli/web_dist/. "$bundle_stage/"
if [[ -e "$hermes_checkout/hermes_cli/web_dist" ]]; then
  previous_bundle="$hermes_checkout/hermes_cli/.web_dist-previous-$$"
  mv -- "$hermes_checkout/hermes_cli/web_dist" "$previous_bundle"
fi
mv -- "$bundle_stage" "$hermes_checkout/hermes_cli/web_dist"
bundle_stage=""
printf 'Hermes %s dashboard built at %s/hermes_cli/web_dist.\n' "$build_mode" "$hermes_checkout"
