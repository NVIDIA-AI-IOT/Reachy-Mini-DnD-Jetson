# Third-party software and assets

This inventory separates material present in this source tree from software and
model data fetched during setup. It is a review aid, not a complete transitive
SBOM or an approval to publish a binary, container, model, or device image.
The license of each component continues to apply independently of this project's
license. See [release preparation](docs/releasing.md) for the scope of a
source release. Applicable license texts are in [LICENSE](LICENSE) and
[LICENSES/](LICENSES/), with project attribution in [NOTICE](NOTICE).

## Material included in this repository

| Material and location | Source / revision | License and attribution |
| --- | --- | --- |
| Community policy, `CODE_OF_CONDUCT.md` | [Contributor Covenant 3.0](https://www.contributor-covenant.org/version/3/0/) | Adapted for this project; CC-BY-SA-4.0. Attribution and license link are preserved in the document. |
| Full DCO text in `CONTRIBUTING.md` | [Developer Certificate of Origin 1.1](https://developercertificate.org/) | Copyright (C) 2004, 2006 The Linux Foundation and its contributors. The document permits verbatim copying and distribution; its text is reproduced unchanged. |
| Adapted motion controller, `speech/tracking_motion.py` | [NVIDIA Reachy Mini Jetson Assistant `app/movement_manager.py`](https://github.com/NVIDIA-AI-IOT/reachy-mini-jetson-assistant/blob/2483880695d5c05f336a6126590a757082b1ef9a/app/movement_manager.py), `2483880695d5c05f336a6126590a757082b1ef9a` | Apache-2.0; Copyright (c) 2023–2025 NVIDIA CORPORATION & AFFILIATES. Its header describes the adaptation. The shared [Apache-2.0 license](LICENSE) and attribution in the root [NOTICE](NOTICE) cover this NVIDIA-authored controller; no separate assistant source tree is bundled. |
| Kokoro inference adapter and vocabulary, `speech/onnx_synthesis.py` and `speech/kokoro_vocab.json` | Adapted from [`kokoro-onnx` 0.5.0 source archive](https://pypi.org/project/kokoro-onnx/0.5.0/#files), including its model-input contract and vocabulary | MIT, Copyright (c) 2025 github.com/thewh1teagle. NVIDIA modifications are Apache-2.0; the adapter retains the upstream attribution and scoped license header. The unchanged vocabulary mapping remains MIT. See the shared [MIT license text](LICENSES/MIT.txt). The upstream package itself is not imported or installed by the new speech setup. |
| Mono-audio silence trimming in `speech/onnx_synthesis.py` | Adapted from the ISC-licensed librosa extraction in Kokoro 0.5.0; [upstream librosa source](https://github.com/librosa/librosa/blob/894942673d55aa2206df1296b6c4c50827c7f1d6/librosa/effects.py#L612) | ISC; Copyright (c) 2013–2023, librosa development team. Preserved attribution in the adapter and [ISC license text](LICENSES/ISC.txt). |
| OpenShell supervisor protocol, `missions/proto/supervisor_middleware.proto` | [NVIDIA OpenShell `proto/supervisor_middleware.proto`](https://github.com/NVIDIA/OpenShell/blob/v0.0.116/proto/supervisor_middleware.proto), `v0.0.116` | Apache-2.0; Copyright (c) 2025–2026 NVIDIA CORPORATION & AFFILIATES. The schema is an unchanged copy. [Apache-2.0 license](LICENSE) and attribution in [NOTICE](NOTICE). |
| Hermes frontend patch excerpts, `hermes/scripts/prepare-native-dashboard.py` and `prepare-dashboard-viewer.py` | [Hermes web sources](https://github.com/NousResearch/hermes-agent/tree/b3aa561faffd64f05436e429a6415d175e534ec9/web/src), `b3aa561faffd64f05436e429a6415d175e534ec9` | The adapters contain upstream JSX/TypeScript anchor excerpts and modify an isolated source copy. MIT, Copyright (c) 2025 Nous Research; [preserved MIT copyright and permission notice](LICENSES/MIT.txt). |
| Generated protocol bindings, `missions/proto/supervisor_middleware_pb2.py` and `supervisor_middleware_pb2_grpc.py` | Generated from the schema above; embedded generator versions identify Protobuf Python 6.31.1 and gRPC 1.76.0 | Generated from the NVIDIA-owned Apache-2.0 schema above. Generator/runtime references: [Protobuf](https://github.com/protocolbuffers/protobuf/blob/v31.1/LICENSE) and [gRPC](https://github.com/grpc/grpc/blob/v1.76.0/LICENSE). Their runtime packages have separate terms; generator use alone does not relicense the generated schema bindings. See the regeneration command below. |
| UI screenshot, `docs/images/gameplay.png` | This project's UI; `scripts/capture-ui.py` describes its offline preview and synthetic player names | No external image library is loaded by the UI. The map, miniatures, and die are implemented in the repository's JavaScript/SVG/CSS. The screenshot is an illustrative preview, not evidence of model or robot operation. Original artwork is project-created and covered by Apache-2.0. Ownership confirmation and the screenshot hash are retained in the private review evidence. |
| Demo GIF, `docs/images/reachy-mini-demo.gif` | A 25-second excerpt from the project's Reachy Mini gameplay recording | NVIDIA-owned project media, licensed under Apache-2.0. |

The UI uses locally available system fonts; the source tree contains no standalone
font files. No model weights, robot motion recordings, Python wheels, Node modules, or
container layers are committed. A built container is a separate distribution:
it contains downloaded dependencies and compiled Hermes frontend assets.

The OpenShell schema retains its original copyright header. To regenerate its
bindings in an isolated development environment, install `grpcio-tools==1.76.0`
and run from the repository root:

```bash
python -m grpc_tools.protoc -I. --python_out=. --grpc_python_out=. missions/proto/supervisor_middleware.proto
```

Review generated changes and runtime compatibility; preserve upstream headers.

## Separately fetched runtime components

These are installed by the operator or a build, rather than copied into this
source tree. Versions below describe the repository's setup instructions and
constraints; they are not a claim about every installation.

| Component | Selected version / source | License / scope |
| --- | --- | --- |
| [Hermes Agent](https://github.com/NousResearch/hermes-agent/blob/b3aa561faffd64f05436e429a6415d175e534ec9/LICENSE) | `b3aa561faffd64f05436e429a6415d175e534ec9`; native `[all]`, container `[web,pty]` extras | MIT, Copyright (c) 2025 Nous Research. Its Python dependencies and npm workspaces need separate resolved inventories for a release. |
| [llama.cpp](https://github.com/ggml-org/llama.cpp/blob/7ba604f1cb61cd14898138e9abc0b4ff2601f180/LICENSE) | `7ba604f1cb61cd14898138e9abc0b4ff2601f180` (`b10331`) | MIT; separately built local model server. |
| [OpenShell](https://github.com/NVIDIA/OpenShell/blob/v0.0.116/LICENSE) | `v0.0.116` in the mission protocol/runbook | Apache-2.0; sandbox platform, distinct from the copied protocol described above. |
| [Reachy Mini SDK](https://github.com/pollen-robotics/reachy_mini) | USB `1.3.1`; Wireless `1.9.0` or `1.11.0`, selected to match the robot daemon | Apache-2.0; downloaded SDK and its dependencies. |
| [Reachy Mini Jetson Assistant installer](https://github.com/NVIDIA-AI-IOT/reachy-mini-jetson-assistant/tree/1afddebb493c9fe935a7ddf0dc77633cdfd93217) | `1afddebb493c9fe935a7ddf0dc77633cdfd93217` | Apache-2.0; supplies the pinned platform manifest and GPU wheel selection, distinct from the controller revision above. The project installer does not run the assistant's full installation or install its speech-recognition stack. |
| [phonemizer-fork](https://pypi.org/project/phonemizer-fork/3.3.2/) | `3.3.2` | GPL-3.0-or-later in the exact source archive metadata and headers. Loaded only in the separate CPU phonemizer helper; the [speech licensing guide](#speech-components-and-distribution) identifies source and distribution scope. The package is downloaded separately. |
| [espeakng-loader](https://github.com/thewh1teagle/espeakng-loader) and [eSpeak NG](https://github.com/espeak-ng/espeak-ng) | Loader `0.2.4`; selected ARM64 wheel payload maps to eSpeak NG `1.52.0` at `4870adfa25b1a32b4361592f1be8a40337c58d6c` | Loaded only in the CPU phonemizer helper. The upstream loader identifies MIT; eSpeak NG source headers specify GPL-3.0-or-later. The wheel omits license files and has no PyPI source distribution. [Selected source mapping and distribution requirements](#speech-components-and-distribution) describe this wheel; binary redistribution needs its own corresponding-source and notice bundle. |
| [ONNX Runtime GPU](https://github.com/microsoft/onnxruntime) | Recorded Jetson build `1.28.0+reachy.jp72.cu132.sm87`, selected from the pinned assistant manifest | MIT plus bundled third-party notices, including other licenses. Preserve the selected wheel's full notices and the upstream build/patch evidence if redistributing. |
| [NumPy](https://numpy.org/doc/stable/license.html) | Wireless `2.5.2`; test environment `1.26.4` | BSD-3-Clause plus bundled dependency notices in wheels. |
| [SciPy](https://github.com/scipy/scipy) | GPU/robot environment requirement `>=1.15.3,<2.0.0`; recorded validation environment `1.18.1` | BSD-3-Clause project license, Copyright (c) 2001–2002 Enthought, Inc. 2003, SciPy Developers, plus the actual wheel's bundled-library notices and terms. Used for motion/rotation helpers; retain the complete selected wheel license bundle if redistributing. |
| [Hugging Face Hub](https://github.com/huggingface/huggingface_hub) | GPU/robot setup dependency; recorded validation environment `1.3.0` | Apache-2.0 in the installed package license. Used by official recording downloads. Setup does not independently pin this dependency; record the resolved version and its dependency inventory for each release profile. |
| [OpenCV Python headless](https://github.com/opencv/opencv-python) | `4.13.0.92` | [MIT packaging license](https://github.com/opencv/opencv-python/blob/e67bb4408050cc0322a4f18691d1f1de782922d1/LICENSE.txt), Copyright (c) Olli-Pekka Heinisuo, plus Apache-2.0 OpenCV code and wheel-specific third-party notices. The packaging-license reference is not an assertion that this commit built the selected wheel. Optional host face detection; retain the actual wheel notices. |
| [PyGObject](https://github.com/GNOME/pygobject/blob/3.46.0/COPYING) | Wireless `3.46.0` | LGPL-2.1-or-later in the exact source archive headers; [license/source evidence](#speech-components-and-distribution) is preserved. Native GLib/GObject/GStreamer dependencies need their own records for the selected distribution. |
| [gRPC Python](https://github.com/grpc/grpc/blob/v1.76.0/LICENSE) | `grpcio==1.76.0` | Apache-2.0; mission middleware host environment. |
| [Protobuf Python](https://github.com/protocolbuffers/protobuf/blob/v33.5/LICENSE) | `protobuf==6.33.5` | BSD-3-Clause; mission middleware runtime. Generated bindings identify an older, compatible generator as described above. |
| [PyYAML](https://github.com/yaml/pyyaml), [websockets](https://github.com/python-websockets/websockets) | Tests pin PyYAML `6.0.3`. Runtime versions come from the selected Hermes/robot environments. | MIT and BSD-3-Clause respectively. Capture their resolved versions along with the supplying environment. |

## Speech components and distribution

The GPU speech worker uses the included ONNX adapter and vocabulary. Loading
`kokoro_onnx` 0.5.0 would also import its tokenizer, phonemizer and eSpeak
library, even with precomputed phonemes. A separate CPU process converts text
to phonemes. The processes exchange text through a local pipe. See the
[speech guide](docs/speech-setup.md) for runtime checks. Process separation
alone does not settle GPL or LGPL redistribution obligations.

| Component | Recorded version and terms | Upstream source |
| --- | --- | --- |
| Kokoro-derived adapter and vocabulary, included in this source tree | Adapted from `kokoro-onnx` 0.5.0, MIT, Copyright (c) 2025 github.com/thewh1teagle; the package is not installed in either production environment | [Versioned PyPI release and source archive](https://pypi.org/project/kokoro-onnx/0.5.0/#files), [preserved MIT notice](LICENSES/MIT.txt) |
| Mono-audio silence trimming, included in the adapter | Derived from the librosa extraction in Kokoro 0.5.0; ISC, Copyright (c) 2013–2023, librosa development team | [Upstream librosa trim source](https://github.com/librosa/librosa/blob/894942673d55aa2206df1296b6c4c50827c7f1d6/librosa/effects.py#L612), [ISC license](LICENSES/ISC.txt) |
| CPU-only phonemization helper | `phonemizer-fork` 3.3.2, GPL-3.0-or-later in source headers | [Versioned PyPI release and source archive](https://pypi.org/project/phonemizer-fork/3.3.2/#files) |
| eSpeak loader | `espeakng-loader` 0.2.4; loader code matches revision `146599e29be31bf17d99f0bcb7dbb2f92aef3d95` | [Source/build scripts](https://github.com/thewh1teagle/espeakng-loader/tree/146599e29be31bf17d99f0bcb7dbb2f92aef3d95), [upstream MIT notice](https://github.com/thewh1teagle/espeakng-loader/blob/0ddc87adf77e5850d7eeb542ac8a87d421b64daa/LICENSE) |
| eSpeak library/data | eSpeak NG 1.52.0 at `4870adfa25b1a32b4361592f1be8a40337c58d6c`, GPL-3.0-or-later; source tree includes additional component notices | [Pinned source and COPYING files](https://github.com/espeak-ng/espeak-ng/tree/4870adfa25b1a32b4361592f1be8a40337c58d6c) |
| Python media bindings | PyGObject 3.46.0, LGPL-2.1-or-later in source headers; native libraries have separate terms | [Versioned PyPI release and source archive](https://pypi.org/project/PyGObject/3.46.0/#files) |

The selected ARM64 `espeakng-loader` wheel contains no license files and has no
PyPI source distribution. Its loader MIT notice was added upstream after that
wheel was published. Its matching library/data archives come from the loader's
[`v0.1.0` release](https://github.com/thewh1teagle/espeakng-loader/releases/tag/v0.1.0),
and the recorded build scripts pin eSpeak NG 1.52.0. Copying the wheel alone does
not supply the missing notices or corresponding-source material. The private
source mapping records this provenance; it is not a binary-release approval.

### Model and voice attribution

The separately downloaded `kokoro-v1.0.onnx` and `voices-v1.0.bin` are verified
with [speech/assets.sha256](speech/assets.sha256). The
[conversion release](https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0)
credits [taylorchu/kokoro-onnx v0.2.0](https://github.com/taylorchu/kokoro-onnx/releases/tag/v0.2.0).
The pinned [Kokoro-82M model card](https://huggingface.co/hexgrad/Kokoro-82M/blob/f3ff3571791e39611d31c381e3a41a3af07b4987/README.md)
declares Apache-2.0 and credits Li et al. (StyleTTS 2), trainer rzvzn,
[Koniwa `tnc`](https://github.com/koniwa/koniwa) training audio (CC-BY-3.0), and
[SIWIS](https://datashare.ed.ac.uk/items/1de74991-eede-4b48-8fbe-6c2abaed88d8)
training audio (CC-BY-4.0). Preserve the original model card's applicable credits
and terms with any model bundle.

Independent license coverage for the exact converted voice pack remains
unconfirmed. The model declaration and MIT runtime license do not independently
establish the voice pack's terms. Resolve that question before distributing it.
Neither model nor voice file is included in this source repository.

### Distributing an installed runtime

A container, preinstalled device, virtual environment, offline installer, or
model bundle requires its own contents inventory and release review:

1. Record actual packages, native libraries, model versions, and artifact hashes.
   Preserve included copyright/license files and nested dependency notices.
2. Supply the notices and versioned source/build material required for the
   selected distribution method. For the eSpeak wheel, include the missing
   notices and the matching loader, eSpeak source/data, and build inputs.
3. Inventory platform components separately. The reference assistant's
   [Jetson wheel evidence](https://github.com/NVIDIA-AI-IOT/reachy-mini-jetson-assistant/tree/2673202a360a41935b45ac79141ef0bb529492ba/packaging/releases/native-jp72-cu132-py312-sm87-r1)
   covers its CTranslate2/ONNX Runtime builds, not this entire speech environment.
4. Attach the resolved inventory/SBOM, scan results, source-availability evidence,
   and license bundle to the review. Private review copies do not replace the
   notices or source material that must accompany a distributed artifact.

## Hermes frontend fonts: separate distribution review

The pinned Hermes checkout includes WOFF2 fonts that the build copies into the
native dashboard. They are not committed in this repository, but they are present
in resulting frontend builds and containers. A root MIT software license does
not establish permission to redistribute every font asset. The pinned source
clone also contains three identical JetBrains Mono files under
`apps/desktop/src/fonts/`; those source-clone copies are included in the font
private review inventory, separately from the ten web dashboard fonts.

- JetBrains Mono regular/bold/italic identify version 2.305 and SIL OFL-1.1 in
  their embedded metadata. The [copyright and OFL text below](#jetbrains-mono-font-notice)
  preserves the [v2.304 upstream notice](https://github.com/JetBrains/JetBrainsMono/blob/v2.304/OFL.txt)
  with the matching copyright. The exact
  source build corresponding to the embedded 2.305 version remains unrecorded.
- Collapse regular/bold and Rules Compressed/Expanded identify Blaze Type
  copyright. Collapse metadata points to the [Blaze Type EULA](https://blazetype.eu/eula/).
- Mondwest identifies Pangram Pangram Foundry copyright and all-rights-reserved
  metadata. Review the [foundry EULA](https://pangrampangram.com/pages/eula).

No redistribution grant for Collapse, Rules, or Mondwest was established by this
repository audit. Before publishing a built dashboard/container, establish rights
covering the intended distribution or replace/exclude these assets in a reviewed
build. Do not label them MIT or Apache-2.0. Exact upstream paths, file hashes and
embedded metadata are retained in the private review packet for the pinned Hermes revision.
This is an unresolved release item; the source/license of a font cannot be inferred
from the software project's top-level license.

## Optional camera media and codec dependencies

Wireless face tracking uses PyGObject and GStreamer WebRTC/SDP, libnice, video
conversion, and decoder plugins. The camera receiver explicitly implements an
H.264 path using `openh264dec` and a conditional VP8 path using `vp8dec`; these
are third-party codec implementations. It discards incoming audio RTP before
decoding. Speech output is mono 16-bit PCM WAV. See
[`speech/tracking_camera.py`](speech/tracking_camera.py),
[`speech/wireless.py`](speech/wireless.py), and the
[tracking installation guide](docs/wireless-setup.md#optional-background-face-tracking).

Relevant upstream sources are [GStreamer](https://gstreamer.freedesktop.org/),
[OpenH264](https://github.com/cisco/openh264),
[libvpx](https://chromium.googlesource.com/webm/libvpx/), and
[libnice](https://libnice.freedesktop.org/). These native components are installed
by the operator; this source tree does not contain their libraries or codec
source. Record the exact OS packages, linked libraries, source versions, and
notices for any runtime distribution. GStreamer's
[licensing guidance](https://gstreamer.freedesktop.org/documentation/application-development/appendix/licensing.html)
distinguishes library/plugin licensing and codec concerns. No claim that these
codecs are absent, patent-free, or cleared for every binary distribution is made.

## Downloaded models, voices, and recordings

| Asset | Exact selection / verification | Source terms |
| --- | --- | --- |
| NVIDIA Nemotron 3.5 Bolt E4B Q4_K_M GGUF | [NVIDIA revision `1db54d5b12533ff1bcaa8e42cf4c667988a1f1be`](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB/tree/1db54d5b12533ff1bcaa8e42cf4c667988a1f1be); `Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf`; 6,180,446,208 bytes; SHA-256 `c8af2b8aea10a690a1d9491db744a9446660173cb38fc489612b556615a69612` | The [pinned NVIDIA model card](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB/blob/1db54d5b12533ff1bcaa8e42cf4c667988a1f1be/README.md) declares [OpenMDW-1.1](https://openmdw.ai/license/1-1/) and credits its Google Gemma 4 base under Apache-2.0. Weights are downloaded separately, not bundled or relicensed as project code. Preserve the applicable model license, notices, and original/quantized provenance in any model distribution. |
| Kokoro v1.0 ONNX model and voice pack | [`model-files-v1.0` release](https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0); `kokoro-v1.0.onnx` and `voices-v1.0.bin`; exact checksums in [`speech/assets.sha256`](speech/assets.sha256) | [Kokoro model card](https://huggingface.co/hexgrad/Kokoro-82M/blob/f3ff3571791e39611d31c381e3a41a3af07b4987/README.md): Apache-2.0 weights. The model card additionally credits Koniwa `tnc` (CC-BY-3.0) and SIWIS (CC-BY-4.0) training audio. Preserve those credits in any model bundle; model license is distinct from the MIT runtime package. The model card credits Li et al. (StyleTTS 2) and trainer rzvzn; the conversion is credited to [taylorchu/kokoro-onnx v0.2.0](https://github.com/taylorchu/kokoro-onnx/releases/tag/v0.2.0). The exact converted voice pack's license coverage is not independently established; do not treat the model declaration as a verified blanket license for that file. |
| YuNet face detector | [OpenCV revision `3cc26e7f1014a5ee5d74a42acee58bafc9d0a310`](https://huggingface.co/opencv/face_detection_yunet/tree/3cc26e7f1014a5ee5d74a42acee58bafc9d0a310); `face_detection_yunet_2023mar.onnx`; SHA-256 `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4` | MIT, Copyright (c) 2020 Shiqi Yu. [Pinned upstream license](https://huggingface.co/opencv/face_detection_yunet/blob/3cc26e7f1014a5ee5d74a42acee58bafc9d0a310/LICENSE); downloaded by `speech/scripts/setup-face-tracking.py`. |
| Reachy Mini official emotion recordings | [Pollen Robotics dataset](https://huggingface.co/datasets/pollen-robotics/reachy-mini-emotions-library/tree/873ae49f0b89114b7e535eff0c1f7560d21d9357), source revision `873ae49f0b89114b7e535eff0c1f7560d21d9357` | Apache-2.0 per the pinned dataset card. SDK `RecordedMoves` may fetch the current dataset because the documented SDK loader does not accept a revision. Cache/source revision and individual hashes need recording for a reproducible release. This app uses trajectories, not the recordings' sound effects. |

Kokoro training credits: [Koniwa `tnc`](https://github.com/koniwa/koniwa),
[SIWIS French speech synthesis database](https://datashare.ed.ac.uk/items/1de74991-eede-4b48-8fbe-6c2abaed88d8).
The application does not bundle the training datasets.

## Build, test, and host environment

- Backend tests use `numpy==1.26.4` (BSD-3-Clause),
  [`jsonschema==4.23.0`](https://github.com/python-jsonschema/jsonschema) (MIT),
  and the middleware dependencies above.
- Browser tests use [`playwright==1.62.0`](https://github.com/microsoft/playwright-python)
  (Apache-2.0), which downloads a browser with its own third-party notices.
- Regeneration uses `grpcio-tools==1.76.0`; preserve gRPC/Protobuf notices and the
  source schema. Do not treat the checked-in bindings as a full dependency lock.
- `guardrails/Dockerfile` pins Node `22.23.3-bookworm-slim` and Python
  `3.12-slim-bookworm` images by digest. Node (MIT and bundled notices), Python
  (PSF and bundled notices), Debian packages, and Hermes' compiled npm dependencies
  become part of a resulting image. The Dockerfile preserves Node's upstream
  `LICENSE` alongside the copied executable. An image release still needs its
  own resolved SBOM and accompanying notices for all included components.
- Build tools and platform packages include Git, CMake, a C/C++ compiler, curl,
  OpenSSL development headers, audio utilities, GLib/GObject/GStreamer,
  `iproute2`, and `nftables`. Their complete versions and licenses depend on the
  chosen OS image. CUDA, cuDNN, JetPack, and robot firmware are separately installed
  platform components under their own terms; no blanket Apache/MIT label applies.
- The source tree uses pinned `actions/checkout` and `actions/setup-python`
  revisions in `.github/workflows/checks.yml`. These CI tools are downloaded by
  GitHub Actions and are not vendored here.

## Remaining provenance and distribution checks

The project owner confirmed that the original story and UI artwork were created
for this project and authorized for release on November 11, 2026. The existing
screenshot is preserved; its exact original capture command is not recorded.
The owner declaration, screenshot digest, and original inspection records are
retained with the private review evidence.

The Dungeons & Dragons name and other third-party product names are not licensed
by this project's source-code license. Retaining the existing name does not
establish trademark permission; any applicable naming/attribution decisions
remain part of release review. No SRD text, Wizards artwork, or trademark
permission is asserted by this inventory.

This file covers identified direct components. It deliberately does not claim
that mutable package resolutions, system packages, a model cache, or a built
container have been exhaustively scanned. Generate and review a complete resolved
SBOM, vulnerability/secret scan evidence, and artifact-specific license bundle
for each actual release target.

## JetBrains Mono font notice

The Hermes image includes JetBrains Mono fonts obtained during the frontend
build. This copyright and OFL text is retained in the image's notice bundle.
It comes from the v2.304 upstream license reference; the inspected font metadata
reports 2.305, whose exact source build remains unresolved as described above.
These font terms do not replace the licenses of the application or other fonts.

```text
Copyright 2020 The JetBrains Mono Project Authors (https://github.com/JetBrains/JetBrainsMono)

This Font Software is licensed under the SIL Open Font License, Version 1.1.
This license is copied below, and is also available with a FAQ at:
https://scripts.sil.org/OFL


-----------------------------------------------------------
SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007
-----------------------------------------------------------

PREAMBLE
The goals of the Open Font License (OFL) are to stimulate worldwide
development of collaborative font projects, to support the font creation
efforts of academic and linguistic communities, and to provide a free and
open framework in which fonts may be shared and improved in partnership
with others.

The OFL allows the licensed fonts to be used, studied, modified and
redistributed freely as long as they are not sold by themselves. The
fonts, including any derivative works, can be bundled, embedded,
redistributed and/or sold with any software provided that any reserved
names are not used by derivative works. The fonts and derivatives,
however, cannot be released under any other type of license. The
requirement for fonts to remain under this license does not apply
to any document created using the fonts or their derivatives.

DEFINITIONS
"Font Software" refers to the set of files released by the Copyright
Holder(s) under this license and clearly marked as such. This may
include source files, build scripts and documentation.

"Reserved Font Name" refers to any names specified as such after the
copyright statement(s).

"Original Version" refers to the collection of Font Software components as
distributed by the Copyright Holder(s).

"Modified Version" refers to any derivative made by adding to, deleting,
or substituting -- in part or in whole -- any of the components of the
Original Version, by changing formats or by porting the Font Software to a
new environment.

"Author" refers to any designer, engineer, programmer, technical
writer or other person who contributed to the Font Software.

PERMISSION & CONDITIONS
Permission is hereby granted, free of charge, to any person obtaining
a copy of the Font Software, to use, study, copy, merge, embed, modify,
redistribute, and sell modified and unmodified copies of the Font
Software, subject to the following conditions:

1) Neither the Font Software nor any of its individual components,
in Original or Modified Versions, may be sold by itself.

2) Original or Modified Versions of the Font Software may be bundled,
redistributed and/or sold with any software, provided that each copy
contains the above copyright notice and this license. These can be
included either as stand-alone text files, human-readable headers or
in the appropriate machine-readable metadata fields within text or
binary files as long as those fields can be easily viewed by the user.

3) No Modified Version of the Font Software may use the Reserved Font
Name(s) unless explicit written permission is granted by the corresponding
Copyright Holder. This restriction only applies to the primary font name as
presented to the users.

4) The name(s) of the Copyright Holder(s) or the Author(s) of the Font
Software shall not be used to promote, endorse or advertise any
Modified Version, except to acknowledge the contribution(s) of the
Copyright Holder(s) and the Author(s) or with their explicit written
permission.

5) The Font Software, modified or unmodified, in part or in whole,
must be distributed entirely under this license, and must not be
distributed under any other license. The requirement for fonts to
remain under this license does not apply to any document created
using the Font Software.

TERMINATION
This license becomes null and void if any of the above conditions are
not met.

DISCLAIMER
THE FONT SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO ANY WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT
OF COPYRIGHT, PATENT, TRADEMARK, OR OTHER RIGHT. IN NO EVENT SHALL THE
COPYRIGHT HOLDER BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
INCLUDING ANY GENERAL, SPECIAL, INDIRECT, INCIDENTAL, OR CONSEQUENTIAL
DAMAGES, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
FROM, OUT OF THE USE OR INABILITY TO USE THE FONT SOFTWARE OR FROM
OTHER DEALINGS IN THE FONT SOFTWARE.
```
