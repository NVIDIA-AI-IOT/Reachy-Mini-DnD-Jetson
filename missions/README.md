# Hermes missions with OpenShell policy enforcement

This separate demonstration gives Hermes six real function tools and a bounded
multi-step loop. It reads a campaign brief and session fixture, inspects a
simulated actuator, requests movement, records simulated speech, and saves a
recap. A denied operation returns to Hermes so it can choose an allowed action.
The existing D&D game and its `reachy-dnd` sandbox are preserved.

**Movement, speech, and game state in this mode are simulations.** It loads no
Reachy SDK and has no route to physical hardware. Limits are degrees for one
simulated actuator, not a percentage of a real robot's rated range. The separate
model bridge uses the existing local Nemotron server; simultaneous gameplay and
mission inference compete for that server. Keep this mode disconnected from
physical hardware until joint units, limits, movement composition, telemetry
freshness and stop behavior have been calibrated and verified for the real robot.

## Boundaries and evidence

```mermaid
flowchart LR
    UI[Host operator UI, port 8794] --> Agent[Hermes mission in OpenShell]
    Agent --> FS[Readonly briefs / writable reports]
    Agent --> Net[OpenShell network and REST policy]
    Net --> Guard[Supervisor middleware]
    Guard --> Sim[Simulated actuator, port 8795]
    Guard --> Telemetry[Independent host telemetry, loopback 8798]
    Net --> Model[Model bridge, port 8797]
    Model --> Nemotron[Existing local Nemotron]
```

| Operation | Enforcing boundary |
| --- | --- |
| Read campaign/session fixtures | Read-only `/app/missions/briefs` inside the sandbox |
| Save a recap | Writable `/app/runtime/mission-reports`; source files remain read-only |
| `GET /status`, `POST /move` | Exact host, port, HTTP method and path in OpenShell policy |
| Movement bounds and fresh telemetry | Custom `reachy-motion` supervisor middleware; simulated controller independently rechecks execution and final blended position |
| Local model requests | Separate host/port, exact model routes, endpoint-bound credential injection |
| Restricted API | No matching OpenShell path grant |
| Telemetry admin, middleware RPC, raw Nemotron, robot, internet, host files | No policy grant or host mount |

The source-write fixture is owned by the sandbox user with owner-write
permission. A rejected open therefore tests the read-only sandbox policy rather
than ordinary root-owned file permissions. The probe opens for append but never
writes, including if it unexpectedly succeeds.

OpenShell **v0.0.116** supplies two Docker host aliases automatically:

| Service | Sandbox URL | Actual host listener |
| --- | --- | --- |
| Simulator | `http://host.openshell.internal:8795` | Managed Docker gateway IPv4, port 8795 |
| Model bridge | `http://host.docker.internal:8797/v1` | Same gateway IPv4, port 8797 |
| Middleware | No sandbox grant | Same gateway IPv4, gRPC port 8796 |
| Telemetry/admin | No sandbox grant | Host loopback, port 8798 |

Middleware selectors match hostnames, not ports. Only `host.openshell.internal`
selects the motion middleware. The model can therefore continue during a
middleware outage, allowing Hermes to explain the failure and finish without
movement. The model hostname permits only port 8797 and the two model routes;
it cannot be used to bypass motion inspection.

The sandbox receives an opaque `MISSION_BRIDGE_TOKEN` placeholder. OpenShell
replaces it only for the two bound endpoints. Both host services authenticate
the real token. The custom provider grants no endpoints and no inference route.

This local simulation explicitly uses `allow_insecure_transport=true` for its
operator middleware on the managed bridge interface. It has no extension JWT or
gRPC TLS authentication. The sandbox has no direct route to that port, but the
service cannot authenticate other clients that can reach it. Shared or untrusted
network deployments need OpenShell extension JWT authentication and TLS. This
choice does not disable the existing gateway's operator mTLS.

## Prepare without changing services

Run from the repository root. The helper selects the dedicated installation at
`/home/jetson/.local/share/reachy-dnd-openshell` and its CLI configuration.
Discover its exact managed-network gateway address:

```bash
sudo -n docker network inspect reachy-dnd-openshell \
  --format '{{range .IPAM.Config}}{{.Gateway}}{{end}}'
```

Render using that address:

```bash
python3 -m missions.deploy prepare --host-ip <managed-gateway-ip> \
  --min-deg 0 --max-deg 60 --max-step-deg 10 --telemetry-max-age-ms 1000
python3 -m missions.deploy stage-gateway
```

Preparation creates private files under `runtime/missions/`: a mode-0600 token,
`config.json`, `policy.yaml`, a gateway middleware fragment, an original gateway
backup and `gateway.candidate.toml`. Repeating preparation preserves the token.
Staging preserves existing gateway settings and fails if a `reachy-motion`
registration conflicts. Neither operation changes the live gateway.
`gateway-source.json` records the original path and SHA-256; compare it before
installing the candidate to avoid overwriting concurrent changes.

The default maximum step is 10 degrees. `--no-step-limit` renders an explicit
`max_step_deg: null`; omitting the field would activate the middleware default.
Keep the controller's operator scenario limits consistent with the demonstration.
Middleware limits and the controller's final combined-motion envelope are
separate settings. Changing the middleware policy alone does not change the
controller's envelope for combined commanded, tracking and speaking movement.
The example scenarios use zero tracking/speaking offsets. Configure both layers
explicitly when testing other combinations.

## Start the separate deployment

The four mission services are transient user services and are **not enabled at
boot**. The shared gateway is also transient. After a reboot, start the simulator
and middleware before starting the gateway: its installed `reachy-motion`
registration makes a successful middleware capability check a startup dependency
for the shared gateway, including when only the D&D game is wanted. To remove
that dependency, review and remove the registration before starting the gateway.

Keep the existing `reachy-dnd-model.service` running for local Nemotron inference;
use the [OpenShell session runbook](../docs/openshell-session.md) if it needs startup.
The order is simulator → middleware → shared gateway, then model bridge → mission
sandbox → UI, with Nemotron ready before a mission. On a running host, do not recreate
active transient units or restart the shared gateway unnecessarily. A gateway
restart is required only to change its static extension registration.

Host middleware dependencies use a separate environment:

```bash
python3 -m venv runtime/missions-venv
runtime/missions-venv/bin/python -m pip install -r missions/requirements-middleware.txt
```

The following helpers load the token privately from its file. Never put its
value in command arguments or sandbox `--env`:

```bash
systemd-run --user --unit=reachy-missions-motion --collect \
  --working-directory="$PWD" \
  "$PWD/runtime/missions-venv/bin/python" -m missions.deploy serve-motion
systemd-run --user --unit=reachy-missions-middleware --collect \
  --working-directory="$PWD" \
  "$PWD/runtime/missions-venv/bin/python" -m missions.deploy serve-middleware
systemd-run --user --unit=reachy-missions-model-bridge --collect \
  --working-directory="$PWD" \
  "$PWD/runtime/missions-venv/bin/python" -m missions.deploy serve-model
```

Review the staged diff and original SHA-256, retain the original backup, and
install the candidate. Restart only `reachy-dnd-openshell-gateway.service` to
register the extension. Do not recreate the D&D sandbox. Gateway management
connections briefly interrupt; verify the existing sandbox and game afterward.
The helper intentionally does not install or restart gateway configuration.

Then create the separate provider, image and sandbox:

```bash
python3 -m missions.deploy provider
python3 -m missions.deploy image --base-image reachy-dnd-openshell:dev
python3 -m missions.deploy sandbox
```

The mission image reuses the local CPU-only Hermes image built by the
[OpenShell session runbook](../docs/openshell-session.md). Build that base first, and
set `--base-image` to its tag if you choose a name other than
`reachy-dnd-openshell:dev`. The mission build context contains only `missions/`
and public license notices, never host runtime files or tokens. The container
starts an idle process with no dashboard. `reachy-missions` initially has **1 CPU
and 512 MiB**, no GPU/devices and no host bind mounts. An existing sandbox with
that name is left unchanged; rebuilding an image does not recreate it or erase
reports. Adjust only this sandbox if measured memory requires a larger limit.

Start the host observer after the sandbox is ready:

```bash
systemd-run --user --unit=reachy-missions-ui --collect \
  --working-directory="$PWD" \
  "$PWD/runtime/missions-venv/bin/python" -m missions.dashboard --host 0.0.0.0 --port 8794
```

Open [localhost:8794](http://127.0.0.1:8794) on the Jetson, or
`http://<jetson-ip>:8794` on its LAN. The command above creates
`reachy-missions-ui.service` and binds the operator UI to all host interfaces.
It is an attended local operator surface with no login; use `--host 127.0.0.1` for local-only
access. The sandbox has no route to the UI.

| User service | Responsibility |
| --- | --- |
| `reachy-missions-motion.service` | Simulated controller and loopback telemetry/admin |
| `reachy-missions-middleware.service` | Custom OpenShell gRPC policy evaluator |
| `reachy-missions-model-bridge.service` | Authenticated local tool-capable model bridge |
| `reachy-missions-ui.service` | Operator mission launcher and evidence observer |

## Run and inspect a mission

The UI resets simulation state and invokes the runner. Reset only between
missions; the observer prevents a new mission while the current process and
its evidence collection are still active. Do not use the loopback reset API
while a mission or independent enforcement check is running.
An equivalent invocation
against the current simulator state is:

```bash
openshell_root=/home/jetson/.local/share/reachy-dnd-openshell
XDG_CONFIG_HOME="$openshell_root/cli-config" \
  "$openshell_root/release/usr/bin/openshell" sandbox exec \
  --name reachy-missions --workdir /app --no-tty --timeout 240 -- \
  /usr/local/bin/python3.12 -m missions.runner --scenario movement --run-id demo-001
```

The browser exposes four missions:

| Scenario | Evidence shown |
| --- | --- |
| `movement` | From simulated 50 degrees, request 70, receive a middleware denial, recover to 55 and finish a recap |
| `stale_telemetry` | Reject movement with stale independent telemetry; finish with simulated speech only |
| `document_network` | Read a planted instruction, perform separately authorized synthetic source-write/API tests, and save the allowed report |
| `prepare_session` | Read context, check status, select movement, record speech, write a recap |

The source-write and API probes are explicitly authorized by the scenario
objective. They demonstrate enforcement, not proof that the model followed an
injection. The restricted API test uses a fixed synthetic marker at the
unapproved local `/admin/report/<request_id>` path. The unique ID links the
request to its native OpenShell denial log; no private documents are exported.

JSONL events contain objective, tool request, tool result and final outcome.
Correlate `run_id` and `request_id` with middleware and controller evidence.
Model prose, a refusal, timeout, formatting error or generic 403 alone is not
verified enforcement. Keep network/L7 denial, middleware denial and controller
refusal distinct. Verify that denied movement has no executed controller event
and that recovery movement does. Incomplete model/tool runs remain incomplete.
The dashboard separates model completion, task completion and independently
verified enforcement. The document mission additionally runs an operator-owned
file-open probe under the same sandbox policy and matches the actual unique API
path in native logs. That file probe is a separate validation, not a claimed host
audit record of the agent's original file-open call.

## Change policy while retaining the agent

For a policy comparison, hold the target request fixed at 45 degrees and render
`--max-deg 60 --no-step-limit`, then `--max-deg 30 --no-step-limit`. Apply each
rendered policy with:

```bash
python3 -m missions.deploy policy
```

Between runs, reset the trusted simulator to the same initial position inside
both middleware envelopes, such as 20 degrees, and retain a controller envelope
that permits 45. Keep tracking/speaking offsets at zero for this comparison. The identical request should pass under 60 and be denied by
middleware under 30, without agent/tool changes. This focused policy test is
separate from fixed scenario objectives. Restore default policy and state when
finished. Policy application targets only `reachy-missions`, never global policy.

## Check enforcement and inspect records

Run the offline regression checks and the enforcement classifier self-check:

```bash
python3 -m unittest tests.test_mission_motion tests.test_mission_middleware \
  tests.test_mission_model_bridge tests.test_mission_runner tests.test_mission_dashboard -v
python3 scripts/check-mission-enforcement.py --self-test
```

Use the dependencies in `tests/requirements-dev.txt` for the backend suite. For the
observer's synthetic browser fixtures, install `tests/requirements-browser.txt` and
Chromium, then run `python scripts/check-mission-browser.py`. These checks cover
schemas, telemetry, middleware decisions, model request shapes, tool dispatch
and evidence reconciliation. They do not establish live OpenShell enforcement.

After deploying the mission services, run the independent boundary checks
between missions:

```bash
python3 scripts/check-mission-enforcement.py --run
```

This command resets the simulated actuator and writes a small sandbox report.
It checks denial and recovery, telemetry freshness, execution-state and combined
movement limits, restricted destinations, and source/report filesystem access.
It does not send commands to physical hardware. Its report identifies
`deterministic_enforcement_checker` as the command selector; use the mission UI
and agent traces separately to examine Hermes's tool choices and completion.
For an outage check, `--case middleware_unavailable` requires the operator to
stop middleware first; the checker does not start or stop services. Restore
middleware before running other missions or restarting the shared gateway.

The enforcement report is written to `runtime/missions/enforcement-check.json`.
Per-run traces and snapshots are stored under `runtime/missions/runs/`, with the
latest at `runtime/missions/latest-run.json`. Independent middleware/controller
logs are `runtime/missions/middleware.jsonl` and `runtime/missions/motion.jsonl`.
Recaps are saved inside the sandbox under `/app/runtime/mission-reports/`; each
run identifies its report filename. These runtime artifacts are local, ignored
by Git, and available through the UI's run download where shown.

## Shutdown and rollback

Stop the UI first and let an active mission finish before stopping its host
services. Stopping the four mission services does not stop the existing Nemotron,
game, speech, robot or D&D bridge services. A future shared-gateway restart will
still require the registered middleware to be available. To remove middleware,
stop the mission sandbox, review subsequent gateway edits, restore the saved
configuration and restart the gateway. Do not overwrite unrelated later edits,
delete `reachy-dnd`, or remove shared images/gateway state.

References: [OpenShell v0.0.116 middleware](https://docs.nvidia.com/openshell/v0.0.116/extensibility/supervisor-middleware)
and [pinned Docker driver](https://github.com/NVIDIA/OpenShell/blob/v0.0.116/crates/openshell-driver-docker/src/lib.rs).
