# Contributing

We welcome [GitHub pull requests](https://github.com/NVIDIA-AI-IOT/Reachy-Mini-DnD-Jetson/pulls).
All contributions are subject to maintainer review and the Developer
Certificate of Origin below.

Create a branch from `main`. In your pull request, describe the problem,
your change and how you tested it. Keep changes to the game, deployment
and robot behavior independently reviewable.

## Development and checks

Python 3.12 is the supported development version. Install test dependencies in
a separate virtual environment:

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r tests/requirements-dev.txt
.venv/bin/python scripts/check-release.py
.venv/bin/python -m unittest discover -v
.venv/bin/python scripts/check-setup.py --mode ui
```

For browser checks, use the same environment. The browser requirements
include the backend dependencies and add Playwright. Install Chromium once.

```bash
.venv/bin/python -m pip install -r tests/requirements-browser.txt
.venv/bin/python -m playwright install --with-deps chromium
.venv/bin/python scripts/check-multiplayer-browser.py
.venv/bin/python scripts/check-shared-party-browser.py
.venv/bin/python speech/scripts/check-start-intro-browser.py
```

These checks use isolated tables and simulated hardware. They cover concurrent
tabs, turn order, individual hero progress, standings and opening narration.
The [CI workflow](.github/workflows/checks.yml) also covers audio selection,
policy messages, mission status and the observer. Set `DND_TEST_CHROMIUM` to
use a local Chromium executable.

### Optional checks on Jetson

With a running local model, run the multiplayer scenarios between games.
They use private tables and leave the current adventure and robot alone.

```bash
python3 scripts/config.py --exec python3 hermes/scripts/check-live-multiplayer.py
```

Inspect `runtime/multiplayer-hermes-check.json` for replies, timing and
validation errors. A prepared fallback fails this check even if gameplay
continues correctly. Use `--case 5_players_victory` for one scenario.
Record [physical robot checks](docs/jetson-setup.md#verify-a-game) separately.

Do not include credentials, saved conversations, model weights, voice recordings,
local environment files, or runtime reports in a contribution.

## License and provenance

Original project source is licensed under [Apache-2.0](LICENSE). Preserve the
licenses of imported code and assets. Identify copied or adapted work by its
upstream URL, exact revision, affected files, and modifications; update
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) and retain required license texts.
Generated code must identify its input schema and generator version.

Add SPDX copyright and license comments to source files. For NVIDIA-authored
work created in 2026, the format is:

```python
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
```

Use the actual copyright holder and years for your work; do not replace an
upstream author's attribution with NVIDIA attribution. Keep shell shebangs and
Python encoding declarations in their required positions. Preserve third-party
and generated files rather than relabeling them as original project code.

## Developer Certificate of Origin

New contributions must be certified under the
[Developer Certificate of Origin 1.1](https://developercertificate.org/).
Read it before adding your own `Signed-off-by` line with `git commit -s`.
A sign-off is the contributor's certification of the right to submit the work;
do not add someone else's certification or rewrite existing history to invent
sign-offs. Contributions containing commits without sign-off will not be accepted.

Use `--signoff` (or `-s`) when committing, for example:

```bash
git commit -s -m "Describe the change"
```

This appends your configured Git identity to the commit message in this form:

```text
Signed-off-by: Your Name <your.email@example.com>
```

Full DCO text:

```text
Developer Certificate of Origin
Version 1.1

Copyright (C) 2004, 2006 The Linux Foundation and its contributors.

Everyone is permitted to copy and distribute verbatim copies of this
license document, but changing it is not allowed.


Developer's Certificate of Origin 1.1

By making a contribution to this project, I certify that:

(a) The contribution was created in whole or in part by me and I
    have the right to submit it under the open source license
    indicated in the file; or

(b) The contribution is based upon previous work that, to the best
    of my knowledge, is covered under an appropriate open source
    license and I have the right under that license to submit that
    work with modifications, whether created in whole or in part
    by me, under the same open source license (unless I am
    permitted to submit under a different license), as indicated
    in the file; or

(c) The contribution was provided directly to me by some other
    person who certified (a), (b) or (c) and I have not modified
    it.

(d) I understand and agree that this project and the contribution
    are public and that a record of the contribution (including all
    personal information I submit with it, including my sign-off) is
    maintained indefinitely and may be redistributed consistent with
    this project or the open source license(s) involved.
```

Participants must follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## Maintainer review

Review source provenance, licenses, attribution, assets, models, dependency
changes, and redistribution obligations before accepting changes or publishing
a release.

NVIDIA maintainers must follow the
[NVIDIA IP Review Process](https://nvidia.atlassian.net/wiki/display/OSS/IP+Review+Process)
for ongoing project changes and third-party contributions. Complete the team's
self-review and assigned reviewer checks before distribution, covering source,
documentation and other release files. Retain the review with the release
records. DCO sign-off does not replace IP review or OSRB approval; external
contributors do not need access to the internal review system.

See [release preparation](docs/releasing.md) for the release evidence to retain.
Report vulnerabilities using [SECURITY.md](SECURITY.md), not a public issue with
private data or credentials.
