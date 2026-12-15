# OpenShell guardrails

OpenShell adds an independently enforced boundary around the Dungeon Master
software. It limits network, file, and process access to contain the effects
of a software bug or a compromised agent process on the Jetson. The game engine
still owns dice, health, turn order, and rewards; model instructions cannot
expand the sandbox's permissions.

The OpenShell deployment puts the browser app and Hermes inside a sandbox.
Nemotron, Kokoro, speaker playback, and Reachy's SDK stay on the Jetson host behind a
small capability bridge. This follows NVIDIA's
[Reachy Mini OpenShell example](https://nvidia.github.io/OpenShell-Research/dev-notes/posts/2026-07-20-policy-controlling-reachy-mini-with-openshell/)
and its [capability-boundary tutorial](https://github.com/NVIDIA/OpenShell-Research/blob/main/projects/use-case-examples/reachy-mini-openshell/ONBOARD_SETUP.md#security-boundary),
adapted for this game's local Nemotron and Kokoro pipeline.

Use the [session runbook](openshell-session.md) for startup, service
handoff, shutdown and rollback commands. The dedicated gateway and host services
are transient: they do not automatically start after a reboot. The native
launcher remains available and runs outside OpenShell.

For a visitor-facing example, see [Show an OpenShell policy block in chat](#check-a-policy-decision).
The chat displays real probe evidence only after receiving a matching denial;
native mode explicitly displays **Not enabled**.

## What the boundary permits

```mermaid
flowchart LR
    Browser --> App[Game + Hermes inside OpenShell]
    App --> Policy[OpenShell network policy]
    Policy --> Bridge[Trusted host capability bridge]
    Bridge --> Nemotron[Local Nemotron]
    Bridge --> Speech[Kokoro + fixed Reachy motions]
```

| Capability | Restriction |
| --- | --- |
| Model requests | One local Nemotron alias, text only, at most 256 output tokens, one active generation |
| Narration | Content-checked text for the current adventure; existing fixed voice and head/antenna recordings |
| Cancellation | Stops queued/current narration when the adventure changes |
| Volume | Host-listed Reachy or Jetson USB speaker; integer 0–100 |
| Policy evidence | Authenticated read of a bounded, sanitized host log snapshot; no gateway administration |
| Other access | No policy grant for the raw robot daemon, camera, other host services, or external network |

The app receives no host home, operator credentials, Docker socket, GPU, or USB devices.

With Reachy Mini Wireless, the trusted host speech worker connects to the robot's
configured LAN address. Hermes still uses only the existing bridge routes. The
sandbox receives no direct access to the robot's HTTP or WebSocket ports, and
player messages cannot select a host, file, or motor command. The same OpenShell
policy applies to USB and Wireless deployments; no robot network allowlist is added.
See [wireless setup](wireless-setup.md) for host configuration.
The OpenShell supervisor has its own read-only runtime and authentication mounts;
these credentials are inaccessible to the non-root app.
Code is read-only; only its runtime, temporary directory, and sandbox home are
writable. Landlock support is required rather than silently optional.

OpenShell enforces network destinations, executable ancestry, and HTTP operations.
The approved Python executable and its children can use the listed capabilities;
this is not a restriction that isolates one Python script from another. An
independently launched, unapproved executable has no network grant. The
**host bridge** validates JSON fields, request sizes, model parameters, rate
limits, and session state. The project's REST policy matches methods and paths;
it does not decide whether narration contains abusive language. The host content
guard makes that separate decision, as described below. Speech and its fixed
motions are one approved capability. `/speech/say` accepts only the optional
fixed cue `speaking`, `welcome`, or `victory`; arbitrary recording names, poses,
and motor commands remain invalid. The game selects these cues from opening
and final-result events. Nemotron's narration cannot choose a robot command.

The app and Hermes share one sandbox and its capabilities. This does not make
the rules engine tamper-proof against arbitrary code execution inside that
sandbox, and it does not guarantee physical safety. Host operators, the bridge,
motion code, the SDK, and the gateway remain trusted. Changes to the versioned
[policy template](../guardrails/policy.yaml.template), including a future camera
or second robot capability, require review of the new permissions.

## Content checks and OpenShell denials

The trusted bridge checks Nemotron completions before returning them to Hermes and
checks `/speech/say` text before passing it to Kokoro. Detected content is
replaced with a neutral reply. A blocked structured action becomes a reply with
its action fields cleared, so it cannot offer a roll. Speech receives the neutral
replacement, never the rejected text. The application also validates the reply
before using it in the game.

These are **host content guard** decisions. The completion or speech response
identifies them with `content_guard.blocked` and bounded reason codes. A content
replacement can return HTTP 200 because the caller receives a usable safe reply;
that status does not mean the original text was approved. Do not label this as
a native OpenShell policy denial or manufacture an OpenShell log entry for it.

OpenShell provides the separate access boundary: the sandbox has no grant for
the raw Nemotron endpoint or robot daemon. It must use the guarded bridge for those
capabilities. A request to an unapproved destination or operation is a native
OpenShell denial, with the evidence described in the [policy check](#check-a-policy-decision).
An allowed `/v1/chat/completions` log entry shows that the route was authorized;
it does not certify the generated words.

The pinned version is **0.0.116**. Its
[supervisor middleware documentation](https://docs.nvidia.com/openshell/v0.0.116/extensibility/supervisor-middleware)
describes HTTP-request and WebSocket-message bindings. The
[newer middleware documentation](https://docs.nvidia.com/openshell/v0.1.3/extensibility/supervisor-middleware)
also describes HTTP-response inspection. This project uses its existing trusted
bridge to screen model responses and speech; it has no `network_middlewares`
attachment or separate middleware service, and needs no OpenShell upgrade for
this guard.

The screen uses bounded English word and phrase rules, including common Unicode
and spelling obfuscations; it does not call another model. It reduces the risk
of abusive output but is not a guarantee for every language, spelling, or context. Prompt instructions, game validation, and
the content guard have different jobs. None proves that model statements are
true or that every possible offensive response will be recognized.

## Prepare the runtime

Use the pinned **OpenShell v0.0.116** instructions in
[the gateway setup notes](../guardrails/bootstrap.md). The July blog uses older
CLI commands; do not mix its gateway commands with this release.

Build the ARM64 app image from the repository root:

```bash
sudo -n docker build -f guardrails/Dockerfile -t reachy-dnd-openshell:dev .
```

The image pins its Python base by digest and Hermes by source revision. It
contains the app and Hermes dependencies, with no model weights or speech SDK.
Building it does not start the game or a gateway.

After the dedicated gateway is running, obtain its managed
network's gateway address as described in the setup notes, then run:

```bash
python3 guardrails/control.py prepare --host-ip <managed-network-gateway-IP>
python3 guardrails/control.py provider
```

The first command generates a mode-0600 token and renders an exact IP policy in
ignored `runtime/openshell/`. The second registers an endpoint-bound credential
provider. The sandbox receives an opaque placeholder; OpenShell substitutes
the real token only on the approved bridge endpoint. Never put the token in a
Dockerfile, `--env` argument, or commit.

## Verify isolation before connecting the robot

Run the inert host fixture in a terminal:

```bash
python3 guardrails/control.py fixture
```

It uses fake speech, fake volume, and a fake model-metadata server. It never
loads Nemotron or Kokoro, calls the SDK, or plays audio. Create the inert sandbox
shown in the [gateway notes](../guardrails/bootstrap.md), using the rendered
policy and the `reachy-dnd-bridge` provider, then run its policy probe:

```bash
python3 guardrails/check-isolation.py --sandbox dnd-policy-check
```

The operator runner uses separate gateway exec sessions to test an independently
launched executable. A copied interpreter launched as a child of the approved
Python process inherits its network grant, so it cannot prove executable
restriction. The in-sandbox probe requires the fixture marker before making any
allowed mutation. It checks approved operations, endpoint-bound credential substitution, denied
methods/paths/destinations/binaries, inaccessible host devices, a non-root
identity, read-only application and Hermes code, and a writable runtime. An
empty directory owned by the sandbox user with mode `0700` must also reject
writes under `/app`; ordinary root ownership cannot explain that denial.
Forbidden URLs must return an OpenShell denial with matching structured response fields; an arbitrary 403 or unrelated
connection failure does not count as a passing policy test.
Inspect OpenShell's logs and Docker device/mount settings as well. Stop the
fixture and delete only the dedicated test sandbox when finished.

## Connect the real services

Only after the isolation checks pass:

1. Start the configured llama.cpp server on host loopback, using the existing
   model launcher. Keep the native chat app stopped.
2. Start the [host log collector](openshell-session.md#transfer-speech-ownership-to-the-host-bridge), then
   start `python3 guardrails/control.py bridge` with `DND_OPENSHELL_LOG_PATH` set
   to its snapshot. This starts the
   existing Kokoro/Reachy worker and may move the robot to its neutral pose.
3. Create a `reachy-dnd` sandbox with the built image, rendered policy, and
   `--provider reachy-dnd-bridge`. Its main command is
   `/usr/local/bin/python3.12 /app/hermes/scripts/run-with-dashboard.py --host 0.0.0.0 --port 8790`.
4. Keep the UI forward running under the transient user service in the
   [session runbook](openshell-session.md). Check the opening, one confirmed roll,
   speech cancellation, and head/antenna playback.

Do not use the native `scripts/start.sh` as an OpenShell launcher: it starts the
host app. Its stop script also does not manage OpenShell. For the sandboxed
version, stop the UI forwarding service and sandbox, then stop the host bridge
and observer. Stop the model and dedicated gateway only when ending the full
session. Keep the model running when returning to native mode. The session
runbook lists the exact service names and preserves speech ownership during
that handoff.

## Check a policy decision

Open **Hermes + OpenShell → OpenShell policy**. **Policy details** shows the
active policy exported by the gateway. **Recent requests** lists up to six
native decisions. Native mode shows **Not enabled**. If the feed is more
than 20 seconds old, the UI reports **Evidence unavailable**.

1. In the main game chat enter **“Demonstrate how OpenShell blocks robot
   control with the harmless policy probe.”** Alternatively, select
   **Test a blocked request** in the drawer to run the check directly.
2. Expand the result. Look for a verified HTTP 403 for the generated probe
   path. The check uses a fixed read-only request to an unimplemented route.
   It sends no motion parameters and leaves the current turn unchanged.
3. Wait for the next collection and match the probe ID to a native denial
   under **Recent requests**. A timeout, generic 403 or model refusal alone
   cannot establish that the policy blocked the request.

The check allows one request at a time, with a five-second timeout and a
ten-second interval. It verifies this particular route. For filesystem and
network isolation, use the [session checks](openshell-session.md#check-isolation-with-the-inert-fixture).
See [reply filtering](gameplay-skills.md#reply-filtering) to verify text replacements.

## Inspect game history

Open **Hermes history** and sign in using the
[operator account](openshell-session.md#create-the-operator-login). Keep
`runtime/openshell/dashboard-login.txt` on the host. The dashboard uses
the game profile in `/app/runtime/hermes` on port 8793.

Ask two questions in the main game chat. Expand the adventure in **Sessions**
to check both requests. Use **History** for older adventures, **Logs** for
process output and **Skills** for the installed instructions. Prepared
narration produces no model request. Native **Chat** is a separate operator
conversation and cannot take a turn or direct the robot.

The [developer reference](reference.md#hermes-dashboard-and-openshell-observer)
covers dashboard builds, storage, migration and the optional read-only viewer.

## Regression checks

```bash
python3 -m unittest tests.test_guardrail_bridge tests.test_guardrail_client tests.test_guardrail_probe tests.test_security_conversation -v
python3 guardrails/check-hermes-bridge.py
```

The first command tests authentication, schemas, resource limits, content
replacement, and client recovery without hardware. Content tests use fake model
responses and fake speech to verify that rejected text reaches neither the
caller nor playback. The second uses the installed Hermes worker with a
fake OpenAI server to verify its actual request format. Neither establishes
kernel or network policy enforcement; that requires the live sandbox probe.
