# Run an OpenShell demo session

This runbook requires a dedicated OpenShell v0.0.116 installation and a configured
local Nemotron model. It does not install dependencies or replace another gateway.
Use [OpenShell guardrails](openshell.md) for isolation checks; completing a
startup command alone does not establish enforcement.

The gateway has privileged Docker access. The following commands start the
dedicated gateway under operator control. Neither the game nor its sandbox can
start the gateway, change policy or approve additional access.

## Set the paths and check what is running

Use one terminal for these commands:

```bash
cd /home/jetson/reachy-dnd-chat
project_dir=/home/jetson/reachy-dnd-chat
openshell_root=/home/jetson/.local/share/reachy-dnd-openshell
openshell_cli="$openshell_root/release/usr/bin/openshell"
export XDG_CONFIG_HOME="$openshell_root/cli-config"

systemctl --user list-units --all 'reachy-dnd*' --no-pager
sudo -n systemctl status reachy-dnd-openshell-gateway --no-pager
```

A missing or stopped unit makes `systemctl status` return a nonzero exit code;
it does not itself start anything. Do not rerun a transient unit's creation
command while that unit is active. The model should remain running:

```bash
systemctl --user is-active reachy-dnd-model.service
curl --fail --silent --show-error http://127.0.0.1:8081/health
```

If the model is stopped, start it through the project's native launcher first,
then stop only `reachy-dnd-chat.service` before the real bridge starts. Do not
use `scripts/stop.sh` for this transition: it also stops the model.

## Start the dedicated gateway if it is stopped

First [prepare the certificates and gateway configuration](../guardrails/bootstrap.md#dedicated-gateway-configuration).
Keep the explicit `credential_storage.key_encryption_key_path` in
`gateway/gateway.toml`. The root service may have no home directory.

If this gateway already has the optional `reachy-motion` middleware
registered, [start its simulator and middleware](../missions/README.md#start-the-separate-deployment)
before starting the gateway, even for a game-only session. A fresh game
installation does not need the missions services.

```bash
sudo -n install -d -m 0700 \
  "$openshell_root/gateway/credentials" \
  "$openshell_root/gateway/state" \
  "$openshell_root/gateway/config" \
  "$openshell_root/gateway/data"

sudo -n systemd-run --unit=reachy-dnd-openshell-gateway --collect \
  /usr/bin/env \
  XDG_STATE_HOME="$openshell_root/gateway/state" \
  XDG_CONFIG_HOME="$openshell_root/gateway/config" \
  XDG_DATA_HOME="$openshell_root/gateway/data" \
  OPENSHELL_LOCAL_TLS_DIR="$openshell_root/gateway/tls" \
  OPENSHELL_TELEMETRY_ENABLED=false \
  "$openshell_root/release/usr/bin/openshell-gateway" \
  --config "$openshell_root/gateway/gateway.toml" \
  --db-url "sqlite:$openshell_root/gateway/gateway.db" \
  --enable-mtls-auth true
```

On first setup only, register the gateway with the dedicated CLI configuration.

```bash
"$openshell_cli" gateway add https://127.0.0.1:17670 --local --name openshell
```

Check the connection before continuing.

```bash
"$openshell_cli" status
```

This is a transient service, not a service enabled at boot. Restarting the
Jetson does not automatically recreate this deployment. The gateway's operator
listener remains on loopback with mTLS; the Docker driver supplies its restricted
supervisor callback listener.

## Check isolation with the inert fixture

Build the current source into the sandbox image before creating a new sandbox:

```bash
sudo -n docker build -f guardrails/Dockerfile -t reachy-dnd-openshell:dev .
sudo -n docker network inspect reachy-dnd-openshell \
  --format '{{range .IPAM.Config}}{{.Gateway}}{{end}}'
```

Use the printed managed-network gateway address in the following command.
Check it again whenever the Docker network is recreated.

```bash
python3 guardrails/control.py prepare --host-ip <managed-network-gateway-IP>
python3 guardrails/control.py provider

systemd-run --user --unit=reachy-dnd-policy-fixture --collect \
  --working-directory="$project_dir" \
  --property="StandardOutput=append:$project_dir/runtime/openshell/fixture.log" \
  --property="StandardError=append:$project_dir/runtime/openshell/fixture.log" \
  /usr/bin/python3 "$project_dir/guardrails/control.py" fixture

"$openshell_cli" sandbox create \
  --name dnd-policy-check \
  --from reachy-dnd-openshell:dev \
  --policy "$project_dir/runtime/openshell/policy.yaml" \
  --provider reachy-dnd-bridge \
  --cpu 1 --memory 768Mi \
  --env NVIDIA_VISIBLE_DEVICES=void \
  --env NVIDIA_DRIVER_CAPABILITIES= \
  --approval-mode manual --no-auto-providers --detach --no-tty \
  -- /usr/local/bin/python3.12 -c 'import time; time.sleep(86400)'

python3 guardrails/check-isolation.py --sandbox dnd-policy-check
```

The fixture never loads Kokoro, plays audio or calls the SDK. Its explicit marker
prevents the test from performing even the permitted fake mutations against a
real bridge. Continue only when the command reports `"passed": true`. Also
inspect the sandbox's Docker mounts and devices as described in the bootstrap
notes; do not grant it host credentials, Docker, USB or GPU access to fix a test.

The fixture and real bridge use the same port. Stop the fixture and delete only
its disposable sandbox before starting the real bridge:

```bash
"$openshell_cli" sandbox stop dnd-policy-check
"$openshell_cli" sandbox delete dnd-policy-check
systemctl --user stop reachy-dnd-policy-fixture.service
```

Do not delete an unrelated sandbox or the provider. Recreating a test sandbox
from a newer image is necessary after changes to packaged code.

## Transfer speech ownership to the host bridge

The host observer needs PyYAML to read the active policy. Check with
`/usr/bin/python3 -c 'import yaml'`. If missing, install `python3-yaml`
with the Ubuntu package manager. Without it, log collection can continue
but the permissions summary is unavailable.

The native app owns its own speech worker. Stop that app before starting the
bridge so only one process owns Kokoro playback and Reachy's fixed movements.
Keep the Nemotron model and the existing Reachy daemon running.

```bash
systemctl --user stop reachy-dnd-chat.service
mkdir -p "$project_dir/runtime/openshell/observer"

systemd-run --user --unit=reachy-dnd-openshell-observer --collect \
  --working-directory="$project_dir" \
  --setenv="XDG_CONFIG_HOME=$openshell_root/cli-config" \
  --property="StandardOutput=append:$project_dir/runtime/openshell/observer.log" \
  --property="StandardError=append:$project_dir/runtime/openshell/observer.log" \
  /usr/bin/python3 "$project_dir/scripts/observe-openshell.py" \
  --openshell "$openshell_cli" \
  --output "$project_dir/runtime/openshell/observer/policy.json"

systemd-run --user --unit=reachy-dnd-openshell-bridge --collect \
  --working-directory="$project_dir" \
  --setenv="DND_OPENSHELL_LOG_PATH=$project_dir/runtime/openshell/observer/policy.json" \
  --property="StandardOutput=append:$project_dir/runtime/openshell/bridge.log" \
  --property="StandardError=append:$project_dir/runtime/openshell/bridge.log" \
  /usr/bin/python3 "$project_dir/guardrails/control.py" bridge
```

The bridge loads optional `.env` settings and the private bridge token through
the operator helper. Configure the separate synthesis and phonemizer interpreters
using the [speech setup guide](speech-setup.md). The voice defaults are Kokoro
CUDA, `bm_george`, and speed 0.92. No token belongs in the command line. Bridge
startup may move Reachy to its neutral pose. The observer initially reports
unavailable until the sandbox exists and has logs.

## Start the game and native Hermes inside OpenShell

The sandbox runs two processes: the game on port **8790** and the authenticated
native Hermes dashboard on port **8793**. Both use the game profile at
`/app/runtime/hermes`. The original dashboard includes native Chat, so this
configuration reserves **2 CPUs and 1536 MiB** for the sandbox. Nemotron and Kokoro
remain on the host.

The following creates a new sandbox. If `reachy-dnd` already exists, inspect it
before deciding whether to resume or replace it. Rebuilding an image does not
update an existing sandbox. Before replacement, stop both UI forwards and save
the profile data you need. An unfinished adventure is held in memory and will
restart; preserving the history database does not preserve that adventure.

For an existing sandbox, make a consistent SQLite history backup before
stopping it. This also preserves native dashboard conversations in the same
database. Do not copy a live SQLite database without accounting for its WAL:

```bash
sandbox_container="$(sudo -n docker ps -q \
  --filter 'label=openshell.ai/managed-by=openshell' \
  --filter 'label=openshell.ai/sandbox-name=reachy-dnd')"
[[ "$sandbox_container" =~ ^[0-9a-f]{12,64}$ ]]

"$openshell_cli" sandbox exec --name reachy-dnd --no-tty --timeout 30 \
  -- /usr/local/bin/python3.12 -c 'import os, sqlite3; source=sqlite3.connect("/app/runtime/hermes/state.db"); target=sqlite3.connect("/app/runtime/hermes/state.backup.db"); source.backup(target); target.close(); source.close(); os.chmod("/app/runtime/hermes/state.backup.db", 0o600)'
sudo -n docker cp --archive \
  "$sandbox_container:/app/runtime/hermes/state.backup.db" \
  "$project_dir/runtime/openshell/hermes-history.sqlite3"
sudo -n chown "$(id -u):$(id -g)" \
  "$project_dir/runtime/openshell/hermes-history.sqlite3"

systemctl --user stop reachy-dnd-openshell-ui.service \
  reachy-dnd-openshell-dashboard-ui.service
```

Save `config.yaml` and the profile's `skills` directory separately if you want
to retain operator edits. They are not included in the SQLite backup. Keep all
profile backups private and outside Git. Stop and replace only the intended
sandbox after the required backup; the gateway, provider and host model can
remain running.

### Create the operator login

Run this once as the `jetson` user, without `sudo`:

```bash
python3 hermes/scripts/setup-dashboard-login.py \
  --auth-file runtime/openshell/dashboard-auth.json \
  --login-file runtime/openshell/dashboard-login.txt \
  --username demo
```

If both files already exist, reuse them; the helper refuses to overwrite them.
The text file contains the operator's username and generated password. Keep it
on the host. The JSON contains the password hash and session-signing secret;
only that file goes into the sandbox. Both files are created with mode `0600`.
Neither belongs in the container image, command-line arguments or Git.

### Create the sandbox and provision its profile

```bash
"$openshell_cli" sandbox create \
  --name reachy-dnd \
  --from reachy-dnd-openshell:dev \
  --policy "$project_dir/runtime/openshell/policy.yaml" \
  --provider reachy-dnd-bridge \
  --cpu 2 --memory 1536Mi \
  --env NVIDIA_VISIBLE_DEVICES=void \
  --env NVIDIA_DRIVER_CAPABILITIES= \
  --approval-mode manual --no-auto-providers --detach --no-tty \
  -- /usr/local/bin/python3.12 /app/hermes/scripts/run-with-dashboard.py \
  --host 0.0.0.0 --port 8790

"$openshell_cli" sandbox get reachy-dnd
"$openshell_cli" policy get reachy-dnd

sandbox_container="$(sudo -n docker ps -q \
  --filter 'label=openshell.ai/managed-by=openshell' \
  --filter 'label=openshell.ai/sandbox-name=reachy-dnd')"
[[ "$sandbox_container" =~ ^[0-9a-f]{12,64}$ ]]
"$openshell_cli" sandbox exec --name reachy-dnd --no-tty --timeout 15 \
  -- /usr/local/bin/python3.12 -c 'from pathlib import Path; Path("/app/runtime/hermes").mkdir(parents=True, exist_ok=True, mode=0o700)'
```

The wrapper starts the game but waits for the auth file before starting the
dashboard. Keep both ports unpublished while restoring data. If upgrading and
you want the saved history, copy its backup before publishing the auth file:

```bash
sudo -n docker cp --archive \
  "$project_dir/runtime/openshell/hermes-history.sqlite3" \
  "$sandbox_container:/app/runtime/hermes/state.db"
sudo -n docker exec --user 0 "$sandbox_container" \
  chown 1000:1000 /app/runtime/hermes/state.db
```

Skip those restore commands on a fresh installation. Restore any selected
profile config or skill backups at this point, too, and change ownership only
on those imported files or directories to the sandbox's UID/GID `1000:1000`.

The container `sandbox` user has UID **1000**. `docker cp --archive` preserves
the source owner, which may differ from the container user, so correct each
imported private file's owner inside the container. Keep mode `0600`
for the auth file; making it more widely readable is not a fix. Publish it
atomically after correcting ownership so startup cannot read an incomplete or
inaccessible copy:

```bash
sudo -n docker cp --archive \
  "$project_dir/runtime/openshell/dashboard-auth.json" \
  "$sandbox_container:/app/runtime/hermes/dashboard-auth.pending"
sudo -n docker exec --user 0 "$sandbox_container" \
  chown 1000:1000 /app/runtime/hermes/dashboard-auth.pending
"$openshell_cli" sandbox exec --name reachy-dnd --no-tty --timeout 15 \
  -- /usr/local/bin/python3.12 -c 'import os; source="/app/runtime/hermes/dashboard-auth.pending"; os.chmod(source, 0o600); os.replace(source, "/app/runtime/hermes/dashboard-auth.json")'
```

These Docker copies are trusted operator provisioning. No Docker socket, host
folder or plaintext dashboard password is made available to the workload.
The wrapper starts the native backend, which seeds missing profile settings
and the five game skills without replacing existing operator edits.

### Publish the game and dashboard

```bash
systemd-run --user --unit=reachy-dnd-openshell-ui --collect \
  --setenv="XDG_CONFIG_HOME=$openshell_root/cli-config" \
  --property=Restart=on-failure \
  --property=RestartSec=2 \
  "$openshell_cli" forward start 0.0.0.0:8790 reachy-dnd

systemd-run --user --unit=reachy-dnd-openshell-dashboard-ui --collect \
  --setenv="XDG_CONFIG_HOME=$openshell_root/cli-config" \
  --property=Restart=on-failure \
  --property=RestartSec=2 \
  "$openshell_cli" forward start 0.0.0.0:8793 reachy-dnd

curl --fail --silent --show-error http://127.0.0.1:8790/api/health
curl --fail --silent --show-error http://127.0.0.1:8793/api/auth/providers
```

The second readiness check verifies that the native authentication service is
responding; it does not bypass login. Open the game, select **Hermes**, and sign
in using the private host login file. **Open dashboard** opens the same native
interface in its own tab.

Use `127.0.0.1` instead of `0.0.0.0` for **both** forwards for a local-browser-only
session. Do not run another app on either port. The foreground forwards run
under transient user services so they survive the terminal and restart on
failure. Do not add `--background`: a forward launched directly in a temporary
tool session can stop when that session ends.

Native Chat is an operator conversation, separate from the game. It uses the
approved local-model bridge with no tools, no reasoning and a 4,096-token
context. It cannot move heroes or control Reachy. The policy permits the PTY
path `/dev/pts` needed for the native terminal, including its `ptmx` target; raw robot, GPU,
USB and audio devices remain unavailable. External integrations still require
configuration and are subject to the same network restrictions.

The image builds the untouched Hermes frontend with
`hermes/scripts/build-dashboard.sh --native`, includes the `[web,pty]` Python
extra, and packages Node and the prebuilt terminal. No npm download is needed
when opening Chat. See [the dashboard reference](reference.md#hermes-dashboard-and-openshell-observer) for native menus,
logs and the optional read-only viewer.

Before visitors play, run the private, silent prompt checks inside the sandbox:

```bash
"$openshell_cli" sandbox exec --name reachy-dnd --no-tty --timeout 180 \
  --env DND_ISOLATION=openshell \
  --env DND_MODEL_URL=http://host.openshell.internal:8792/v1 \
  --env DND_HERMES_DIR=/opt/hermes \
  --env DND_HERMES_PYTHON=/usr/local/bin/python3.12 \
  --env HERMES_DISABLE_TELEMETRY=1 \
  -- /usr/local/bin/python3.12 /app/guardrails/check-demo-prompts.py \
  --require-enforcement --output /app/runtime/openshell-demo-prompts.json
```

OpenShell exec sessions do not inherit the image's application environment.
The explicit flags above select the sandboxed app configuration for this check;
they contain no credentials. The provider still supplies its opaque credential
placeholder, and OpenShell supplies the proxy configuration. Do not pass a real
token through `--env`.

This requires both the real policy denial and the matching random probe ID in
a fresh host log snapshot. The check uses temporary games and does not send
speech or motor commands. Separately check one real opening narration, one
confirmed roll and New Adventure cancellation before presenting. Follow the
[policy check](openshell.md#check-a-policy-decision) to verify a request in game chat.

## Stop or return to native mode

Stop both UI forwards first, then the sandbox, then its host services:

```bash
systemctl --user stop reachy-dnd-openshell-ui.service \
  reachy-dnd-openshell-dashboard-ui.service
"$openshell_cli" sandbox stop reachy-dnd
systemctl --user stop reachy-dnd-openshell-bridge.service
systemctl --user stop reachy-dnd-openshell-observer.service
```

Leave the model running if returning to native mode:

```bash
bash scripts/start.sh
```

This unsandboxed game mode should report OpenShell as **Not enabled**. It can
use the optional read-only viewer if that bundle was built separately; it does
not start the authenticated dashboard wrapper. A model refusal in unsandboxed
mode is not evidence of OpenShell enforcement.

For a complete shutdown of this dedicated deployment, stop the gateway and
model as well:

```bash
sudo -n systemctl stop reachy-dnd-openshell-gateway
systemctl --user stop reachy-dnd-model.service
```

Do not run the complete-shutdown commands after starting the native game unless
you also intend to stop that game. These commands leave the dedicated gateway
configuration, provider and stopped sandbox intact; they do not delete model
weights, certificates or token files.
