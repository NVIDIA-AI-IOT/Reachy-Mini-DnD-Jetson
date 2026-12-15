# Source licensing

Original project code, documentation, game content, and project-created artwork
are licensed under Apache-2.0. Imported material retains its own terms. The
[third-party notices](../THIRD-PARTY-NOTICES.md) explain component provenance;
[REUSE.toml](../REUSE.toml) associates SPDX metadata with individual documents,
fixtures, generated files, and assets that do not carry an inline source header.
It lists exact paths so that adding a file requires a licensing decision.
Source attribution and applicable license texts are retained when records are
consolidated; the game code and generated bindings are not relicensed.

## Checking the source metadata

From a clean Git checkout at the intended release commit, run the existing
network-free source-release check:

```bash
python3 scripts/check-release.py
```

Use the external [REUSE tool](https://reuse.software/) to validate per-file
metadata and create an SPDX source report. For example, with `pipx` available:

```bash
pipx run --spec reuse==6.3.0 reuse lint
pipx run --spec reuse==6.3.0 reuse spdx -o /tmp/reachy-source.spdx
```

An existing isolated REUSE 6.3.0 installation can run `reuse lint` and
`reuse spdx -o /tmp/reachy-source.spdx` directly. REUSE is review tooling; it is
not a dependency of the demo. Keep reports outside the checkout and retain them
with the reviewed commit and release evidence. These commands inspect local
source bytes, including modifications and nonignored new files. They do not
scan prior Git history or downloaded/runtime dependencies. Run the final check
in a clean checkout so that its results describe the intended commit.

The SPDX report describes source files and their declarations. It is not a
complete dependency or runtime SBOM: downloaded models, Python packages, system
libraries, container images, and distributed binaries require separate records.
The [speech licensing guide](../THIRD-PARTY-NOTICES.md#speech-components-and-distribution) explains the speech stack's
additional distribution considerations.

## Adding or importing files

For source formats supporting comments, retain the applicable inline SPDX
copyright and license header near the top. Use the actual rights holder and
years; do not replace upstream notices. For documents, JSON, exact text
fixtures, generated outputs, and binary assets, add an explicit path to
`REUSE.toml` with the appropriate copyright and license expression. Imported
material also needs its source revision and modification description in the
third-party provenance records.

The metadata follows [REUSE 3.3](https://reuse.software/spec-3.3/). Its explicit
annotations preserve the file formats and bytes used by the application.
`CONTRIBUTING.md` uses `override` because it contains an example source header
as well as the verbatim DCO. `scripts/check-release.py` has an annotation matching
its existing header because it also contains an SPDX tag in a diagnostic string;
that string does not license the file. Neither annotation changes the original
source text or suppresses an upstream license.

License documents are preserved without adding project copyright headers,
following REUSE's license-document exception. Exact upstream copies and their
source hashes for detailed review are kept in the candidate's private evidence
packet. Public attribution is consolidated in `NOTICE` and `THIRD-PARTY-NOTICES.md`.
The `LICENSES/` directory supplies the text for each expression used in source metadata:

| Identifier | Text and scope |
| --- | --- |
| `Apache-2.0` | `LICENSES/Apache-2.0.txt` links to the root `LICENSE`, keeping one copy of the text. |
| `MIT` | Preserved Hermes and Kokoro MIT notices, including their original copyrights. |
| `ISC` | Preserved librosa license for the silence-trimming code adapted through Kokoro. |
| `CC-BY-SA-4.0` | Contributor Covenant adaptation in `CODE_OF_CONDUCT.md`; text from [SPDX license-list-data](https://github.com/spdx/license-list-data/blob/31846481de7ea17d92f2f46fad76abe58b2e9bb0/text/CC-BY-SA-4.0.txt). |
| `LicenseRef-DCO-1.1-Document` | The [DCO 1.1](https://developercertificate.org/) document's verbatim-copy permission, for the text reproduced in `CONTRIBUTING.md`. This is not a replacement software license. |

Combined expressions describe files containing separately licensed material.
They do not relicense third-party material. The contribution guide contains
Apache-2.0 project instructions plus the verbatim DCO document. Generated
protobuf modules are mapped to their input schema's NVIDIA 2025–2026 / Apache-2.0
attribution; generator and runtime references appear in the third-party notices.
The notices also preserve the JetBrains Mono copyright/OFL text used by the
Hermes image. An image's downloaded dependencies and font assets still need
an inventory and notices specific to that build.

The mixed-source Hermes patch adapters and Kokoro synthesis adapter also retain
the full upstream MIT/ISC permission notices in comments. NVIDIA's SPDX shorthand
does not replace those upstream notices. Each `SKILL.md` keeps its NVIDIA
copyright and Apache-2.0 identifier in an HTML comment immediately after the YAML
frontmatter; the gameplay loader excludes that license-only comment from model
instructions while preserving the complete file for attribution and hashing.

## Private checksum evidence

The default source check requires no private review files. To verify a candidate
against recorded file hashes, keep a manifest outside the checkout and run:

```bash
python3 scripts/check-release.py --evidence /path/outside/checkout/source-evidence.json
```

The JSON format is `schema_version: 1`, `source_commit` set to the full candidate
Git commit, and a nonempty `files` list. Each entry has a repository-relative
`path` and its lowercase SHA-256 `sha256`. Record source license texts, copied
material, and assets such as the screenshot as appropriate for the review scope.
The checker rejects a different commit, escaping paths, duplicate entries, and
mismatched hashes. A list of selected hashes is not a complete security or
license scan. Archive the manifest with the source snapshot, detailed dependency
and font evidence, and review results; do not put it in the Docker build context.

Passing the checks demonstrates the stated metadata coverage and, when an
external manifest is supplied, checksum consistency for its selected files.
It does not establish authorship, license compatibility, absence of secrets or
trademarks, or completion of any organization's release approval process.
