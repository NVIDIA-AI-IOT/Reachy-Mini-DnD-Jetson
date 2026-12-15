# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

# Reuse the installed CPU-only Hermes image; build this with missions/deploy.py.
# The helper supplies a minimal build context containing mission source and release notices.
ARG BASE_IMAGE=reachy-dnd-openshell:dev
FROM ${BASE_IMAGE}
USER root
COPY missions/ /app/missions/
COPY LICENSE NOTICE THIRD-PARTY-NOTICES.md /usr/share/doc/reachy-dnd/
COPY LICENSES/ /usr/share/doc/reachy-dnd/LICENSES/
# Older local base images may contain the retired review-evidence directory.
# Published images must also rebuild the base to remove it from inherited layers.
RUN rm -rf /usr/share/doc/reachy-dnd/third_party \
    && mkdir -p /app/runtime/mission-reports /app/runtime/mission-hermes \
    && chown -R sandbox:sandbox /app/runtime/mission-reports /app/runtime/mission-hermes \
    && chown sandbox:sandbox /app/missions/briefs/campaign.txt \
    && chmod 0600 /app/missions/briefs/campaign.txt
# The source-write probe must fail because of Landlock, not Unix ownership.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    HERMES_DISABLE_TELEMETRY=1 HERMES_HOME=/app/runtime/mission-hermes \
    DND_HERMES_DIR=/opt/hermes DND_SPEECH=0 \
    MISSION_MODEL_URL=http://host.docker.internal:8797/v1 \
    MISSION_MOTION_URL=http://host.openshell.internal:8795 \
    MISSION_MODEL_NAME=nemotron-3.5-bolt-e4b-q4km \
    NVIDIA_VISIBLE_DEVICES=void NVIDIA_DRIVER_CAPABILITIES=""
USER sandbox
WORKDIR /home/sandbox
# Mission execution is explicit; creating the sandbox starts no model or robot.
CMD ["/usr/bin/sleep", "infinity"]
