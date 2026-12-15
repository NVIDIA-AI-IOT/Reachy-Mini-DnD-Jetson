# OpenShell runtime notes

This integration targets **OpenShell v0.0.116 on Linux ARM64**. The instructions
below describe a dedicated local gateway with a Docker compute driver. They do
not start the D&D game, Nemotron, Kokoro, or the robot.

The dedicated gateway uses mTLS and the Docker driver's restricted supervisor
callback listener. It requires privileged Docker access and remains under
operator control. The gateway, host bridge, observer and UI forward use transient
services, with no automatic startup at boot. Use the
[session runbook](../docs/openshell-session.md) for startup, verification, shutdown
and native-mode rollback.

## Pinned artifacts

Download the following artifacts into `/home/jetson/.local/share/reachy-dnd-openshell`
and verify their SHA-256 checksums:

| Artifact | SHA-256 |
| --- | --- |
| `openshell_0.0.116-1_arm64.deb` | `d39e93477e8a160012fc199ae1d08ddea15a2e76ba700dcf7c485593a9bd6e1b` |
| `openshell-sandbox-aarch64-unknown-linux-musl.tar.gz` | `959d9a88270e0336f04342560df750591da603424d0a9bfb481ee29670342557` |

Both come from the official
[v0.0.116 release](https://github.com/NVIDIA/OpenShell/releases/tag/v0.0.116).
Extract the Debian package with `dpkg-deb -x` rather than installing it, and
extract the supervisor archive under `supervisor/`. The expected executable
paths, relative to the runtime directory, are:

```text
release/usr/bin/openshell
release/usr/bin/openshell-gateway
supervisor/openshell-sandbox
```

Check that the extracted CLI reports `openshell 0.0.116`. Its ordinary Python
wheel is the SDK, not the CLI. The official package installer normally starts and enables a
user gateway; extracting the release artifacts avoids that implicit activation.

Check the host against the
[release support matrix](https://github.com/NVIDIA/OpenShell/blob/v0.0.116/docs/reference/support-matrix.mdx),
which requires Docker 28 or later, seccomp, and glibc 2.28 or later for the gateway.
The policy uses `hard_requirement` so unavailable Landlock support or missing
explicit filesystem paths must fail startup.

## Dedicated gateway configuration

Use a separate runtime directory and CLI configuration; do not replace another
OpenShell installation. For example:

```bash
openshell_root=/home/jetson/.local/share/reachy-dnd-openshell
openshell_cli="$openshell_root/release/usr/bin/openshell"
export XDG_CONFIG_HOME="$openshell_root/cli-config"
```

Create the gateway certificates with the following command. It creates secret
keys on disk; never print or commit their contents:

```bash
"$openshell_root/release/usr/bin/openshell-gateway" generate-certs \
  --output-dir "$openshell_root/gateway/tls" \
  --server-san host.openshell.internal \
  --server-san localhost \
  --server-san 127.0.0.1
```

The gateway bundle is under `gateway/tls`; its matching CLI client bundle is
under `cli-config/openshell/gateways/openshell/mtls`. Keep the CA, server, and
JWT signing keys outside every sandbox.

Create `gateway/gateway.toml` with your absolute runtime directory substituted
into these paths. Writing this configuration does not start the gateway:

```toml
[openshell]
version = 1

[openshell.gateway]
name = "reachy-dnd-openshell"
bind_address = "127.0.0.1:17670"
compute_drivers = ["docker"]
log_level = "info"

[openshell.gateway.credential_storage]
key_encryption_key_path = "/home/jetson/.local/share/reachy-dnd-openshell/gateway/credentials/key-encryption-key.bin"

[openshell.drivers.docker]
socket_path = "/var/run/docker.sock"
network_name = "reachy-dnd-openshell"
supervisor_bin = "/home/jetson/.local/share/reachy-dnd-openshell/supervisor/openshell-sandbox"
grpc_endpoint = "https://host.openshell.internal:17670"
guest_tls_ca = "/home/jetson/.local/share/reachy-dnd-openshell/gateway/tls/ca.crt"
guest_tls_cert = "/home/jetson/.local/share/reachy-dnd-openshell/gateway/tls/client/tls.crt"
guest_tls_key = "/home/jetson/.local/share/reachy-dnd-openshell/gateway/tls/client/tls.key"
image_pull_policy = "IfNotPresent"
enable_bind_mounts = false
sandbox_pids_limit = 1024
```

Protect the gateway executable, supervisor, configuration, and server keys from
untrusted writes. The gateway start uses a transient system service
because the current desktop user cannot access Docker's socket. It does not
add that user to the Docker group or enable startup at boot. The explicit
credential-key path and XDG directories keep all gateway state in this dedicated
installation. A system service may have no `HOME`; relying on default paths
prevented this gateway from starting.

The credential encryption key is a gateway secret. Keep its directory private,
retain it with the gateway database, and never mount either into a sandbox.

Follow [gateway startup and registration](../docs/openshell-session.md#start-the-dedicated-gateway-if-it-is-stopped)
to create the runtime directories, start the gateway and register it with
this CLI configuration on first use. Skip startup if the service is running.

The local gateway uses mTLS. Keep its operator listener on loopback; the Docker
driver provides the restricted bridge callback listener for supervisors. Do not
replace this with an unauthenticated gateway bound to every network interface.

## Host bridge and policy

The Docker driver creates its managed network and gives the sandbox the hostname
`host.openshell.internal`. Discover the actual gateway address after authorized
provisioning:

```bash
sudo -n docker network inspect reachy-dnd-openshell \
  --format '{{range .IPAM.Config}}{{.Gateway}}{{end}}'
```

Bind the trusted host bridge to that address on port **8792**. Render
`__HOST_GATEWAY_IP__` in [policy.yaml.template](policy.yaml.template) to the same
IPv4 address. Do not substitute an entire private subnet. The OpenShell proxy
blocks loopback and link-local destinations even when listed in `allowed_ips`;
the bridge may proxy approved requests onward to Nemotron's host-loopback listener.

The policy permits Python 3.12 and its descendants to use the eleven explicitly
listed HTTP operations. Independently launched unapproved executables, other
methods, paths, ports, and external hosts have no ordinary egress grant. There
is no attached cloud provider or managed inference route. The app receives no
host home, Docker socket, GPU, USB, audio, camera, or raw robot handles. The
supervisor has its own read-only runtime and authentication mounts, inaccessible
to the non-root app.

OpenShell REST policy does **not** validate arbitrary JSON body values. The host
bridge must independently authenticate requests, reject query strings and
unknown fields, limit text and request sizes, enforce queue and rate limits,
and keep robot actions within its fixed SDK movement set. The sandbox receives
only an opaque bridge-credential placeholder. The real token remains outside the
sandbox and is substituted by the OpenShell proxy for the permitted endpoint.

This follows the tutorial's
[capability adapter boundary](https://github.com/NVIDIA/OpenShell-Research/blob/main/projects/use-case-examples/reachy-mini-openshell/ONBOARD_SETUP.md#security-boundary),
with local Nemotron and Kokoro replacing its remote Realtime model.

## Bridge credential provider

[bridge-provider.yaml](bridge-provider.yaml) is a custom v0.0.116 provider
profile. It has no endpoints or binaries and is not inference-capable; importing
it cannot add a model route or network grant. The sandbox policy binds its one
allowed endpoint to the provider instance named `reachy-dnd-bridge`. That binding
covers all eleven listed model, speech, speaker and observer operations, while the method and path
allowlist still applies.

After the gateway is running, render the policy using its actual managed network
gateway address and configure the provider with the operator helper:

```bash
python3 guardrails/control.py prepare --host-ip <managed-network-gateway-IP>
python3 guardrails/control.py provider
```

The helper is safe to rerun. For a new profile it runs **lint before import**.
For an existing custom workspace profile it exports the current
`resource_version`, adds that version to a temporary copy of the repository
profile, and uses the gateway's validated update operation. A concurrent profile
change causes the update to fail; the helper does not force an overwrite. In
v0.0.116, lint checks whether an ID can be imported; running lint after import
fails because the profile already exists.

The helper loads the private token into the child process environment, then
creates or updates the provider with `--credential DND_BRIDGE_TOKEN`: a **bare
environment-variable name**, not `KEY=value`. Do not type or expand the token
into the command line, pass it with sandbox `--env`, print it, or commit it.
Attach the provider using `--provider reachy-dnd-bridge` when creating the
sandbox. A legacy `generic` provider without this profile is not a substitute
for this setup.

Inside the sandbox, `DND_BRIDGE_TOKEN` contains an opaque value such as
`openshell:resolve:env:DND_BRIDGE_TOKEN` (38 ASCII characters), or a revisioned
form with `v<revision>_` before the variable name. The client reads the injected
value and sends `Authorization: Bearer <value>`. It must not hard-code a
placeholder: provider revisions can change it. Existing 32–512 character ASCII
validation accepts the base form. The profile's `auth_style` and `header_name`
metadata do not replace the client's responsibility to set this header.

The proxy resolves the placeholder only for the bound, policy-permitted
endpoint. The trusted host bridge still checks the real token. Keep the same
bearer behavior for both model and speech requests, and preserve the injected
HTTP proxy environment. Do not create a managed `inference.local` route. An
endpoint binding remains active with the default `providers_v2_enabled=false`;
that setting controls provider-generated policy composition, not this explicit
binding.

Profile registration does not prove credential substitution or policy
enforcement. Verify both inside the live fixture before connecting the real
services, using the checks below.

## Image and process contract

Build dependencies into the image before sandbox creation. Do not allow runtime
package downloads to compensate for an incomplete image. Use an ARM64 Python
3.12 Linux image with `iproute2` and `nftables`, a `sandbox` user/group with UID
and GID 1000, and these paths:

```text
/app                 root-owned application code, read-only to the sandbox
/app/runtime         sandbox-owned runtime output
/opt/hermes          root-owned Hermes checkout and environment
/home/sandbox        sandbox-owned HOME and image WORKDIR
/usr/local/bin/python3.12   approved network client executable
```

The Docker driver validates that the image's WORKDIR is writable by the selected
identity. Set it to `/home/sandbox`; setting it to read-only `/app` can prevent
provisioning. The policy's `include_workdir: false` avoids an implicit write grant
to application code. Every explicit policy path must exist in the image.

OpenShell v0.0.116 does not expose a Docker `HostConfig.Runtime` override.
On hosts using NVIDIA as the default Docker runtime, set
`NVIDIA_VISIBLE_DEVICES=void`, leave driver capabilities empty, and omit `--gpu`;
then inspect the resulting container to verify no GPU devices or device requests
were granted. Keep Docker's global default runtime unchanged.

Create an inert fixture first, with the rendered policy and no real host bridge.
Sandbox names are limited to 19 characters in this release; `dnd-policy-check`
fits that limit:

```bash
"$openshell_cli" sandbox create \
  --name dnd-policy-check \
  --from reachy-dnd-openshell:dev \
  --policy /absolute/path/to/rendered-policy.yaml \
  --provider reachy-dnd-bridge \
  --cpu 1 --memory 768Mi \
  --env NVIDIA_VISIBLE_DEVICES=void \
  --env NVIDIA_DRIVER_CAPABILITIES= \
  --approval-mode manual --no-auto-providers --detach --no-tty \
  -- /usr/local/bin/python3.12 -c 'import time; time.sleep(86400)'

"$openshell_cli" sandbox get dnd-policy-check
"$openshell_cli" policy get dnd-policy-check
"$openshell_cli" sandbox exec --name dnd-policy-check --no-tty --timeout 30 \
  -- /usr/local/bin/python3.12 -c 'import os; print("sandbox uid", os.getuid())'
```

The last command checks the sandbox identity only; it does not prove network or
filesystem enforcement. Complete the live checks below before deployment. On
this OpenShell version the command
after `--` is the sandbox's canonical main process. Do not rely on image `CMD`
alone, and do not use a short-lived command as the canonical process for a
persistent sandbox.

## UI access after deployment

The app listens on `0.0.0.0:8790` **inside** the sandbox. On the host,
a transient user service keeps its LAN forward alive after the terminal closes:

```bash
systemd-run --user --unit=reachy-dnd-openshell-ui --collect \
  --setenv="XDG_CONFIG_HOME=$openshell_root/cli-config" \
  --property=Restart=on-failure \
  --property=RestartSec=2 \
  "$openshell_cli" forward start 0.0.0.0:8790 reachy-dnd
```

Use `127.0.0.1:8790` instead of `0.0.0.0:8790` for a local-browser-only session.
Do not add `--background` under this service. A background forward launched
from a temporary tool session stopped when that session ended. Do not create a
second forwarding service if it is already active.

This exposes only the game UI. It remains one shared adventure without a login;
it does not expose the host bridge or gateway control API. The native app must
be stopped before this forward binds port 8790. See the
[session runbook](../docs/openshell-session.md) for the complete handoff.

Host-bridge requests must use
`http://host.openshell.internal:8792/...` and retain the authority, including port
8792, in their HTTP `Host` header. Use the proxy configuration supplied by
OpenShell; do not bypass it with direct sockets or `trust_env=False`.

## Required live checks

Run these checks against the inert HTTP fixture before connecting real services
on a new deployment, or after changing the image or policy:

```bash
python3 guardrails/check-isolation.py --sandbox dnd-policy-check
```

The wrapper executes `check-policy.py` in separate gateway exec sessions. The
unapproved copied interpreter must start independently: a child launched by the
approved Python process inherits that process's network grant and is not a
valid negative test. The wrapper verifies both this executable restriction and
the following boundaries:

- Allowed Python requests reach exactly the listed methods and paths.
- Wrong methods, unlisted paths, an independently launched unapproved binary,
  external hosts, and raw robot
  or Nemotron ports are denied before reaching their targets.
- The adapter rejects malformed JSON, unknown fields, queries, oversize bodies,
  unauthorized requests, and out-of-range controls.
- Host secrets, Docker sockets, GPU, serial, camera, and audio devices are absent.
- Writes to `/app` and `/opt/hermes` fail; writes to `/app/runtime` succeed.
  `/app/policy-read-only-fixture` is owned by the sandbox user with mode `0700`: its
  writes must still fail under policy, separating this check from ordinary Unix
  ownership restrictions.
- The effective policy remains operator-controlled, with no automatic approval
  of new network grants.

After testing, `openshell sandbox stop dnd-policy-check` stops the fixture.
`sudo systemctl stop reachy-dnd-openshell-gateway` stops this transient gateway.
Neither command starts the actual D&D game or robot.

## Sources

- [OpenShell v0.0.116 installation](https://github.com/NVIDIA/OpenShell/blob/v0.0.116/docs/about/installation.mdx)
- [Sandbox lifecycle and CLI flags](https://github.com/NVIDIA/OpenShell/blob/v0.0.116/docs/sandboxes/manage-sandboxes.mdx)
- [Docker driver contract](https://github.com/NVIDIA/OpenShell/blob/v0.0.116/crates/openshell-driver-docker/README.md)
- [Gateway configuration](https://github.com/NVIDIA/OpenShell/blob/v0.0.116/docs/reference/gateway-config.mdx)
- [Policy semantics](https://github.com/NVIDIA/OpenShell/blob/v0.0.116/docs/sandboxes/policies.mdx)
- [Private IP routing](https://github.com/NVIDIA/OpenShell/blob/v0.0.116/examples/private-ip-routing/README.md)
- [Provider profiles and endpoint bindings](https://github.com/NVIDIA/OpenShell/blob/v0.0.116/docs/sandboxes/providers-v2.mdx)
- [Provider CLI and environment credentials](https://github.com/NVIDIA/OpenShell/blob/v0.0.116/docs/sandboxes/manage-providers.mdx)
- [Placeholder format and substitution](https://github.com/NVIDIA/OpenShell/blob/v0.0.116/crates/openshell-core/src/secrets.rs)

The references establish command syntax and policy semantics. Run the isolation
checks for your deployed image and policy; a successful check does not establish
enforcement after unrelated image, policy or runtime changes.
