# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

# CPU-only app/Hermes workload. Nemotron, Kokoro, robot audio and SDK remain on the host.
ARG HERMES_REVISION=b3aa561faffd64f05436e429a6415d175e534ec9
# Static frontend assets are not included in a Hermes source clone. Build them
# separately; only Node and self-contained Chat assets enter the runtime image.
# npm, node_modules and frontend build tools stay in this stage.
FROM node:22.23.3-bookworm-slim@sha256:43ac6c60b8f89723f746e8a92ce91abd5017e627ce1ddfe4238355d3a30b772c AS hermes-dashboard
ARG HERMES_REVISION
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates python3 \
    && rm -rf /var/lib/apt/lists/* \
    && git init /opt/hermes \
    && git -C /opt/hermes remote add origin https://github.com/NousResearch/hermes-agent.git \
    && git -C /opt/hermes fetch --depth 1 origin "$HERMES_REVISION" \
    && git -C /opt/hermes checkout --detach FETCH_HEAD
COPY hermes/scripts/build-dashboard.sh /usr/local/bin/build-hermes-dashboard
COPY hermes/scripts/prepare-native-dashboard.py /usr/local/bin/prepare-native-dashboard.py
RUN DND_HERMES_REVISION="$HERMES_REVISION" bash /usr/local/bin/build-hermes-dashboard --native /opt/hermes

FROM python:3.12-slim-bookworm@sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e
ARG HERMES_REVISION
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates libstdc++6 \
    && rm -rf /var/lib/apt/lists/* \
    && git init /opt/hermes \
    && git -C /opt/hermes remote add origin https://github.com/NousResearch/hermes-agent.git \
    && git -C /opt/hermes fetch --depth 1 origin "$HERMES_REVISION" \
    && git -C /opt/hermes checkout --detach FETCH_HEAD \
    && python -m pip install --no-cache-dir -e '/opt/hermes[web,pty]' \
    && rm -rf /opt/hermes/.git \
    && cd /opt/hermes && python -c 'from run_agent import AIAgent; import fastapi, uvicorn, starlette, python_multipart, ptyprocess'
COPY --from=hermes-dashboard /usr/local/bin/node /usr/local/bin/node
# Node includes licenses for its bundled components in this upstream file.
COPY --from=hermes-dashboard /usr/local/LICENSE /usr/share/doc/node/LICENSE
COPY --from=hermes-dashboard /opt/hermes/hermes_cli/web_dist /opt/hermes/hermes_cli/web_dist
COPY --from=hermes-dashboard /opt/hermes/ui-tui/dist /opt/hermes/ui-tui/dist
RUN node --check /opt/hermes/ui-tui/dist/entry.js
RUN apt-get update && apt-get install -y --no-install-recommends iproute2 nftables \
    && rm -rf /var/lib/apt/lists/*
RUN groupadd --gid 1000 sandbox && useradd --uid 1000 --gid 1000 --create-home sandbox
WORKDIR /app
# Explicit copies exclude host secrets, model weights, runtime and environments.
COPY LICENSE NOTICE THIRD-PARTY-NOTICES.md /usr/share/doc/reachy-dnd/
COPY LICENSES/ /usr/share/doc/reachy-dnd/LICENSES/
COPY app.py engine.py ./
COPY hermes/ ./hermes/
COPY static/ ./static/
COPY guardrails/content.py guardrails/output.py guardrails/client.py guardrails/probe.py guardrails/observer.py guardrails/check-policy.py guardrails/check-demo-prompts.py ./guardrails/
COPY speech/__init__.py speech/client.py speech/audio.py speech/connection.py speech/output.py speech/cues.py ./speech/
# This empty fixture is owner-writable by Unix permissions. The live policy
# check must still deny writes through /app's read-only Landlock rule.
RUN mkdir -p /app/runtime /app/policy-read-only-fixture \
    && chown sandbox:sandbox /app/runtime /app/policy-read-only-fixture \
    && chmod 0700 /app/policy-read-only-fixture
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HERMES_DISABLE_TELEMETRY=1 \
    HOME=/home/sandbox DND_ISOLATION=openshell DND_NARRATOR=hermes \
    DND_HERMES_DIR=/opt/hermes DND_HERMES_PYTHON=/usr/local/bin/python3.12 \
    HERMES_TUI_DIR=/opt/hermes/ui-tui HERMES_SKIP_NODE_BOOTSTRAP=1 \
    DND_BRIDGE_URL=http://host.openshell.internal:8792 \
    DND_MODEL_URL=http://host.openshell.internal:8792/v1 \
    DND_MODEL_NAME=nemotron-3.5-bolt-e4b-q4km DND_SPEECH=1 DND_HERMES_DASHBOARD_PORT=8793 \
    NVIDIA_VISIBLE_DEVICES=void NVIDIA_DRIVER_CAPABILITIES=""
USER sandbox
WORKDIR /home/sandbox
EXPOSE 8790
CMD ["/usr/local/bin/python3.12", "/app/hermes/scripts/run-with-dashboard.py", "--host", "0.0.0.0", "--port", "8790"]
