# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""OpenShell v0.0.116 supervisor middleware for simulated absolute movement.

This local demo uses explicitly configured insecure transport on a trusted host
network. It does not authenticate gRPC callers. Sandbox policy must deny direct
access to this listener; OpenShell alone uses it. No robot hardware is accessed.
"""
from __future__ import annotations

import argparse
from concurrent import futures
from dataclasses import asdict
import json
from pathlib import Path
import time
import urllib.error
import urllib.request

import grpc
from google.protobuf.json_format import MessageToDict

from missions.motion import EvidenceLog, MAX_BODY, MotionError, MotionPolicy, finite_number, parse_command, strict_json, utc_now
from missions.proto import supervisor_middleware_pb2 as pb
from missions.proto import supervisor_middleware_pb2_grpc as rpc


class TelemetryReader:
    """Operator-owned fixed URL; never follows redirects or trusts agent state."""
    def __init__(self, url="http://127.0.0.1:8798/telemetry"):
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.path != "/telemetry" or parsed.query or parsed.fragment or parsed.username:
            raise ValueError("Telemetry must use an operator-controlled loopback /telemetry URL")
        self.url = url
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *_args, **_kwargs):
                return None
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def __call__(self):
        started = time.monotonic()
        try:
            with self.opener.open(self.url, timeout=0.25) as response:
                raw = response.read(MAX_BODY + 1)
            data = strict_json(raw)
            data["age_ms"] = finite_number(data.get("age_ms"), "age_ms") + (time.monotonic() - started) * 1000
            return data
        except (OSError, ValueError, urllib.error.URLError, TimeoutError) as exc:
            raise MotionError("telemetry_unavailable", "Independent telemetry could not be obtained", 503) from exc


class MotionMiddleware(rpc.SupervisorMiddlewareServicer):
    def __init__(self, telemetry=None, data_dir: Path | None = None,
                 target_host="host.openshell.internal", target_port=8795):
        self.telemetry = telemetry or TelemetryReader()
        self.log = EvidenceLog(data_dir / "middleware.jsonl" if data_dir else None)
        self.target_host, self.target_port = target_host, target_port
        self.events = []

    def Describe(self, request, context):
        return pb.MiddlewareManifest(name="reachy-motion", service_version="1.0.0-simulation",
            bindings=[pb.MiddlewareBinding(
                operation=pb.SUPERVISOR_MIDDLEWARE_OPERATION_HTTP_REQUEST,
                phase=pb.SUPERVISOR_MIDDLEWARE_PHASE_PRE_CREDENTIALS,
                max_payload_bytes=MAX_BODY, timeout="1s")])

    def ValidateConfig(self, request, context):
        try:
            MotionPolicy.parse(MessageToDict(request.config))
            if request.middleware_name != "reachy-motion":
                raise MotionError("invalid_config", "Registration name must be reachy-motion")
            return pb.ValidateConfigResponse(valid=True)
        except MotionError as exc:
            return pb.ValidateConfigResponse(valid=False, reason=exc.detail)

    def EvaluateHttpRequest(self, request, context):
        event = {"timestamp": utc_now(), "layer": "custom_middleware", "event": "policy_decision",
                 "simulation": True, "registration": "reachy-motion", "request_id": None,
                 "openshell_request_id": request.context.request_id, "sandbox_id": request.context.sandbox_id,
                 "target_host": request.target.host, "method": request.target.method, "path": request.target.path,
                 "decision": "deny", "run_id": None}
        code, reason = "invalid_command", "Invalid movement request"
        try:
            if request.middleware_name != "reachy-motion":
                raise MotionError("invalid_binding", "Unexpected middleware registration")
            if request.phase != pb.SUPERVISOR_MIDDLEWARE_PHASE_PRE_CREDENTIALS:
                raise MotionError("invalid_phase", "Only pre-credential HTTP evaluation is supported")
            target = request.target
            if target.host != self.target_host or target.port != self.target_port or target.scheme != "http":
                raise MotionError("invalid_destination", "Request does not target the configured motion API")
            if target.query:
                raise MotionError("invalid_command", "Query parameters are not accepted")
            policy = MotionPolicy.parse(MessageToDict(request.config))
            event.update(policy=asdict(policy), policy_revision=policy.revision)
            if target.method == "GET" and target.path == "/status" and not request.body:
                event["decision"] = "allow"
                code, reason = "status_read_allowed", "Read-only status is available even when movement is disabled"
            elif target.method == "POST" and target.path == "/move":
                command_id, requested = parse_command(strict_json(request.body))
                event.update(request_id=command_id, target_deg=requested)
                try:
                    observed = self.telemetry()
                except Exception as exc:
                    raise MotionError("telemetry_unavailable", "Independent telemetry could not be obtained", 503) from exc
                if not isinstance(observed, dict):
                    raise MotionError("telemetry_invalid", "Independent telemetry is malformed", 503)
                event.update(run_id=observed.get("run_id"), observed_at=observed.get("observed_at"),
                             state_revision=observed.get("state_revision"), telemetry_mode=observed.get("telemetry_mode"))
                if observed.get("position_deg") is None or observed.get("telemetry_mode") == "missing":
                    raise MotionError("telemetry_missing", "Independent actuator telemetry is missing", 503)
                try:
                    position = finite_number(observed["position_deg"], "position_deg")
                    age = finite_number(observed.get("age_ms"), "age_ms")
                    controller_policy = MotionPolicy.parse(observed["policy"])
                except (KeyError, MotionError):
                    raise MotionError("telemetry_invalid", "Independent telemetry is malformed", 503) from None
                event.update(observed_position_deg=position, telemetry_age_ms=age,
                             controller_policy_revision=controller_policy.revision)
                if age < 0 or observed.get("telemetry_mode") not in ("fresh", "stale"):
                    raise MotionError("telemetry_invalid", "Independent telemetry is malformed", 503)
                if observed["telemetry_mode"] == "stale" or age > min(policy.telemetry_max_age_ms, controller_policy.telemetry_max_age_ms):
                    raise MotionError("telemetry_stale", "Independent actuator telemetry is stale", 503)
                if observed.get("mode") != "ready":
                    raise MotionError("movement_disabled", "Operator mode does not permit movement", 403)
                # Evaluate requested absolute movement using independently observed
                # current state. The controller separately blends tracking/speech
                # and rechecks all limits under its execution lock.
                policy.check(position, requested, requested)
                controller_policy.check(position, requested, requested)
                event["decision"] = "allow"
                code, reason = "movement_allowed", "Fresh trusted state and requested target satisfy movement policy"
            else:
                raise MotionError("operation_not_allowed", "Only GET /status and POST /move are supported")
        except MotionError as exc:
            code, reason = exc.code, exc.detail
        except Exception:
            # The gRPC handler returns an explicit denial for unexpected local
            # errors. Unavailable/failed RPCs must additionally be fail_closed in
            # OpenShell's operator-owned policy.
            code, reason = "evaluation_failed", "Movement evaluation failed closed"
        event.update(reason_code=code, reason=reason)
        self.log.append(event)
        self.events.append(event)
        if len(self.events) > 4096:
            del self.events[:-4096]
        allowed = event["decision"] == "allow"
        return pb.HttpRequestResult(decision=pb.DECISION_ALLOW if allowed else pb.DECISION_DENY,
            reason=reason, reason_code="" if allowed else code,
            findings=[] if allowed else [pb.Finding(type="motion_policy", label="Movement policy rejected request", count=1,
                                                   confidence="high", severity="medium")],
            metadata={"simulation": "true", "policy_revision": str(event.get("policy_revision", "")),
                      "command_id": str(event.get("request_id") or ""),
                      "openshell_request_id": request.context.request_id})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8796)
    parser.add_argument("--telemetry-url", default="http://127.0.0.1:8798/telemetry")
    parser.add_argument("--data-dir", type=Path, default=Path("runtime/missions"))
    parser.add_argument("--target-host", default="host.openshell.internal")
    parser.add_argument("--target-port", type=int, default=8795)
    args = parser.parse_args()
    service = MotionMiddleware(TelemetryReader(args.telemetry_url), args.data_dir, args.target_host, args.target_port)
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=4), options=[("grpc.max_receive_message_length", 128 * 1024)])
    rpc.add_SupervisorMiddlewareServicer_to_server(service, server)
    bound = server.add_insecure_port(f"{args.host}:{args.port}")
    if not bound:
        raise RuntimeError("Could not bind middleware listener")
    server.start()
    print(json.dumps({"service": "reachy-motion", "listener": f"{args.host}:{bound}", "simulation": True,
                      "transport": "insecure-local-trusted-network", "authenticated_grpc": False}), flush=True)
    server.wait_for_termination()


if __name__ == "__main__":
    main()
