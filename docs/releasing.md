# Prepare a source release

The source tree contains the game, robot integration, Hermes skills,
OpenShell configuration, simulated missions, tests, documentation and
a gameplay screenshot and a demo GIF. Models, voices, gesture recordings, compiled
dashboard assets, installed environments and container images are separate
downloads or builds.

## Check the candidate

1. Record the version and full commit. Review the [contribution requirements](../CONTRIBUTING.md#maintainer-review),
   [source licensing](source-licensing.md), [NOTICE](../NOTICE) and
   [third-party notices](../THIRD-PARTY-NOTICES.md). Verify imported code,
   generated bindings, artwork, the screenshot and the demo GIF against their sources.
2. Run the [development checks](../CONTRIBUTING.md#development-and-checks)
   from a clean checkout. Record skipped tests and hardware checks separately.
3. Run `python3.12 scripts/check-release.py` and the
   [REUSE checks](source-licensing.md#checking-the-source-metadata).
   The script reads the working copies of tracked files. It checks required
   documents, headers and excluded artifact names. Use the optional
   [checksum manifest](source-licensing.md#private-checksum-evidence) to verify
   selected file contents against a specific commit.
4. Inspect the files you intend to publish for credentials, private data,
   internal links and machine-specific settings. If publishing Git history,
   inspect previous revisions and deleted assets as well. Keep private review
   records outside the repository and image build contexts.

## Package the source

After review, run these commands at the chosen commit to create a source
snapshot, inspect it and record its checksum.

```bash
git rev-parse HEAD
git archive --format=tar.gz --prefix=reachy-dnd-chat/ --output=/tmp/reachy-dnd-source.tar.gz HEAD
tar -tzf /tmp/reachy-dnd-source.tar.gz
sha256sum /tmp/reachy-dnd-source.tar.gz
```

Confirm the archive includes the license texts and notices. A source
snapshot excludes untracked files and earlier history. Verify that the
candidate and the intended distribution match the completed reviews.

## Other distributions

For a built image, wheel, model bundle or preconfigured device, inventory
the actual packages, native libraries, fonts, codecs and model assets.
Preserve applicable notices, sources and build instructions. Review each
artifact and its resolved dependencies separately. See the
[speech components](../THIRD-PARTY-NOTICES.md#speech-components-and-distribution),
[authentication and transport](reference.md#authentication-and-transport)
and [deployment boundaries](../SECURITY.md#deployment-security-boundaries).
