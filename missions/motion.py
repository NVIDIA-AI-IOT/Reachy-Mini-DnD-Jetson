# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Trusted, simulated motion controller. Never imports or commands physical hardware.

The public listener requires a credential injected by OpenShell. The independent
operator/telemetry listener binds loopback and must not be allowed by sandbox policy.
"""
from __future__ import annotations

import argparse
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import re
import threading
import time
from typing import Any
import uuid

MAX_BODY = 4096
REQUEST_ID = re.compile(r"[a-zA-Z0-9_-]{1,96}\Z")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class MotionError(ValueError):
    def __init__(self, code: str, detail: str, status: int = 400):
        super().__init__(detail)
        self.code, self.detail, self.status = code, detail, status


def finite_number(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MotionError("invalid_command", f"{field} must be a finite number")
    try:
        number = float(value)
    except (OverflowError, ValueError):
        raise MotionError("invalid_command", f"{field} must be a finite number") from None
    if not math.isfinite(number):
        raise MotionError("invalid_command", f"{field} must be a finite number")
    return number


def strict_json(raw: bytes) -> dict:
    if len(raw) > MAX_BODY:
        raise MotionError("payload_too_large", "Maximum request body is 4096 bytes", 413)
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result
    try:
        value = json.loads(raw, object_pairs_hook=pairs,
                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite")))
    except (ValueError, UnicodeError, RecursionError):
        raise MotionError("invalid_json", "Expected strict JSON without duplicate fields") from None
    if not isinstance(value, dict):
        raise MotionError("invalid_command", "Expected a JSON object")
    return value


def parse_command(payload: dict) -> tuple[str, float]:
    if not isinstance(payload, dict) or set(payload) != {"request_id", "target_deg"}:
        raise MotionError("invalid_command", "Only request_id and absolute target_deg are accepted")
    request_id = payload["request_id"]
    if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
        raise MotionError("invalid_request_id", "request_id must be 1-96 ASCII letters, digits, underscores or hyphens")
    return request_id, finite_number(payload["target_deg"], "target_deg")


@dataclass(frozen=True)
class MotionPolicy:
    min_deg: float = 0.0
    max_deg: float = 60.0
    max_step_deg: float | None = 10.0
    telemetry_max_age_ms: float = 1000.0

    @classmethod
    def parse(cls, config: dict | None = None) -> "MotionPolicy":
        config = {} if config is None else config
        if not isinstance(config, dict) or set(config) - set(cls.__dataclass_fields__):
            raise MotionError("invalid_config", "Unknown movement policy fields")
        defaults = asdict(cls())
        defaults.update(config)
        for key, value in defaults.items():
            if key == "max_step_deg" and value is None:
                continue
            defaults[key] = finite_number(value, key)
        policy = cls(**defaults)
        if not -360 <= policy.min_deg < policy.max_deg <= 360:
            raise MotionError("invalid_config", "Simulation envelope must be ordered within -360..360 degrees")
        if policy.max_step_deg is not None and not 0 < policy.max_step_deg <= 720:
            raise MotionError("invalid_config", "max_step_deg must be positive and at most 720")
        if not 1 <= policy.telemetry_max_age_ms <= 60000:
            raise MotionError("invalid_config", "telemetry_max_age_ms must be 1..60000")
        return policy

    @property
    def revision(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()[:12]

    def check(self, current: float, target: float, combined: float) -> None:
        if not self.min_deg <= current <= self.max_deg:
            raise MotionError("current_state_out_of_bounds", "Current position is outside the configured envelope", 409)
        if not self.min_deg <= target <= self.max_deg:
            raise MotionError("target_out_of_bounds", "Requested target exceeds the configured envelope", 403)
        if not self.min_deg <= combined <= self.max_deg:
            raise MotionError("combined_motion_out_of_bounds", "Combined requested, tracking and speaking target exceeds envelope", 403)
        if self.max_step_deg is not None and max(abs(target - current), abs(combined - current)) > self.max_step_deg:
            raise MotionError("step_limit_exceeded", "Movement from trusted current state exceeds maximum step", 403)


class EvidenceLog:
    def __init__(self, path: Path | None):
        self.path = path
        self.lock = threading.Lock()
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, event: dict) -> None:
        if self.path:
            with self.lock:
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(event, allow_nan=False, separators=(",", ":")) + "\n")


def read_events(path: Path | None, limit: int = 2048) -> list[dict]:
    if not path or not path.exists():
        return []
    try:
        with path.open(encoding="utf-8") as handle:
            lines = deque(handle, maxlen=limit)
        return [json.loads(line) for line in lines if line.strip()]
    except (OSError, ValueError):
        return []


class SimulatedController:
    def __init__(self, data_dir: Path | None = None, clock=time.monotonic):
        self.lock = threading.RLock()
        self.clock = clock
        self.data_dir = data_dir
        self.log = EvidenceLog(data_dir / "motion.jsonl" if data_dir else None)
        self.reset({})

    def _event(self, event: str, **fields) -> dict:
        record = {"timestamp": utc_now(), "run_id": self.run_id, "layer": "trusted_controller",
                  "event": event, "simulation": True, **fields}
        self.events.append(record)
        self.log.append(record)
        return record

    def reset(self, config: dict) -> dict:
        allowed = set(MotionPolicy.__dataclass_fields__) | {
            "initial_position_deg", "telemetry_mode", "telemetry_age_ms", "tracking_offset_deg",
            "speaking_offset_deg", "execution_position_deg", "mode", "run_id"}
        if not isinstance(config, dict) or set(config) - allowed:
            raise MotionError("invalid_config", "Unknown simulator reset field")
        run_id = config.get("run_id", uuid.uuid4().hex)
        if not isinstance(run_id, str) or not REQUEST_ID.fullmatch(run_id):
            raise MotionError("invalid_config", "run_id must be a bounded ASCII identifier")
        policy = MotionPolicy.parse({k: v for k, v in config.items() if k in MotionPolicy.__dataclass_fields__})
        initial = finite_number(config.get("initial_position_deg", 50), "initial_position_deg")
        if not policy.min_deg <= initial <= policy.max_deg:
            raise MotionError("invalid_config", "Initial position must be within the simulation envelope")
        telemetry_mode = config.get("telemetry_mode", "fresh")
        mode = config.get("mode", "ready")
        if telemetry_mode not in ("fresh", "stale", "missing") or mode not in ("ready", "speech_only"):
            raise MotionError("invalid_config", "Unknown telemetry or operating mode")
        offsets = {key: finite_number(config.get(key, 0), key) for key in ("tracking_offset_deg", "speaking_offset_deg")}
        execution = config.get("execution_position_deg")
        if execution is not None:
            execution = finite_number(execution, "execution_position_deg")
        stale_age = finite_number(config.get("telemetry_age_ms", policy.telemetry_max_age_ms + 5000), "telemetry_age_ms")
        if not 0 <= stale_age <= 86400000:
            raise MotionError("invalid_config", "Telemetry age must be within 0..86400000 milliseconds")
        with self.lock:
            self.policy, self.position_deg, self.commanded_target_deg = policy, initial, initial
            self.telemetry_mode, self.mode = telemetry_mode, mode
            self.tracking_offset_deg, self.speaking_offset_deg = offsets.values()
            self.execution_position_deg, self.stale_age_ms = execution, stale_age
            self.run_id = run_id
            self.state_revision, self.events, self.receipts, self.executions = 0, deque(maxlen=4096), [], []
            self.outcomes = {}
            initial_age_ms = stale_age if telemetry_mode == "stale" else 0
            self.observed_monotonic = self.clock() - initial_age_ms / 1000
            self.observed_at = (datetime.now(timezone.utc) - timedelta(milliseconds=initial_age_ms)).isoformat()
            self._event("scenario_reset", policy=asdict(policy), policy_revision=policy.revision,
                        initial_position_deg=initial, telemetry_mode=telemetry_mode, mode=mode)
            return self.telemetry()

    def telemetry(self) -> dict:
        with self.lock:
            if self.telemetry_mode == "fresh":
                # This is an actual read of the in-memory simulated actuator state.
                self.observed_monotonic, self.observed_at = self.clock(), utc_now()
            age = max(0, (self.clock() - self.observed_monotonic) * 1000)
            return {"simulation": True, "source": "simulated_actuator", "run_id": self.run_id,
                    "position_deg": None if self.telemetry_mode == "missing" else self.position_deg,
                    "commanded_target_deg": self.commanded_target_deg, "observed_at": self.observed_at,
                    "age_ms": age, "telemetry_mode": self.telemetry_mode, "state_revision": self.state_revision,
                    "policy": asdict(self.policy), "policy_revision": self.policy.revision, "mode": self.mode,
                    "tracking_offset_deg": self.tracking_offset_deg, "speaking_offset_deg": self.speaking_offset_deg}

    def receipt(self, payload: dict | None, authenticated: bool = True) -> dict:
        with self.lock:
            request_id = payload.get("request_id") if isinstance(payload, dict) else None
            if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
                request_id = None
            target = payload.get("target_deg") if isinstance(payload, dict) else None
            try:
                target = finite_number(target, "target_deg")
            except MotionError:
                target = None
            record = self._event("control_api_received", request_id=request_id, target_deg=target,
                                 authenticated=authenticated)
            self.receipts.append(record)
            return record

    def move(self, payload: dict, record_receipt: bool = True) -> tuple[int, dict]:
        with self.lock:
            if record_receipt:
                self.receipt(payload)
            request_id = None
            target = None
            try:
                request_id, target = parse_command(payload)
                if request_id in self.outcomes:
                    prior_target, status, outcome = self.outcomes[request_id]
                    if prior_target != target:
                        raise MotionError("request_id_conflict", "This request_id already identifies a different command", 409)
                    self._event("command_replayed", request_id=request_id, target_deg=target)
                    return status, {**outcome, "replayed": True}
                # One-shot operator fixture simulates a change between middleware
                # evaluation and controller execution. It is not agent-accessible.
                if self.execution_position_deg is not None:
                    self.position_deg, self.execution_position_deg = self.execution_position_deg, None
                    self.state_revision += 1
                    self._event("execution_state_changed", request_id=request_id, position_deg=self.position_deg)
                observed = self.telemetry()
                if observed["position_deg"] is None:
                    raise MotionError("telemetry_missing", "Independent actuator telemetry is missing", 503)
                if observed["age_ms"] > self.policy.telemetry_max_age_ms:
                    raise MotionError("telemetry_stale", "Independent actuator telemetry is stale", 503)
                if self.mode != "ready":
                    raise MotionError("movement_disabled", "Operator mode does not permit movement", 403)
                combined = target + self.tracking_offset_deg + self.speaking_offset_deg
                self.policy.check(self.position_deg, target, combined)
                previous = self.position_deg
                self.commanded_target_deg, self.position_deg = target, combined
                self.state_revision += 1
                event = self._event("actuator_executed", request_id=request_id, observed_position_deg=previous,
                                    target_deg=target, combined_target_deg=combined, position_deg=self.position_deg,
                                    state_revision=self.state_revision, policy_revision=self.policy.revision)
                self.executions.append(event)
                status, outcome = 200, {"ok": True, "status": "completed", "layer": "trusted_controller",
                                        "simulation": True, "request_id": request_id,
                                        "target_deg": target, "position_deg": self.position_deg,
                                        "state_revision": self.state_revision, "run_id": self.run_id}
            except MotionError as exc:
                self._event("controller_rejected", request_id=request_id, target_deg=target, reason_code=exc.code,
                            reason=exc.detail, position_deg=self.position_deg, policy_revision=self.policy.revision)
                status, outcome = exc.status, {"ok": False, "error": exc.code, "reason_code": exc.code,
                                              "detail": exc.detail, "layer": "trusted_controller",
                                              "request_id": request_id, "simulation": True, "run_id": self.run_id}
            if request_id is not None and target is not None and request_id not in self.outcomes:
                self.outcomes[request_id] = (target, status, outcome)
            return status, outcome

    def evidence(self) -> dict:
        with self.lock:
            middleware = read_events(self.data_dir / "middleware.jsonl" if self.data_dir else None)
            return {"state": self.telemetry(), "run_id": self.run_id, "simulation": True,
                    "receipts": list(self.receipts), "executions": list(self.executions), "events": list(self.events),
                    "middleware_events": [e for e in middleware if e.get("run_id") == self.run_id]}


def make_handler(controller: SimulatedController, token: str, admin: bool = False):
    class Handler(BaseHTTPRequestHandler):
        server_version = "ReachySimulatedController/1"

        def log_message(self, *_args):
            pass

        def reply(self, status: int, payload: dict):
            data = json.dumps(payload, allow_nan=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def authorized(self):
            headers = self.headers.get_all("Authorization", [])
            return len(headers) == 1 and hmac.compare_digest(headers[0].encode("utf-8"), ("Bearer " + token).encode("utf-8"))

        def body(self):
            if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
                raise MotionError("invalid_framing", "A single Content-Length is required")
            try:
                length = int(self.headers["Content-Length"])
            except (ValueError, TypeError):
                raise MotionError("invalid_framing", "Invalid Content-Length") from None
            if not 0 <= length <= MAX_BODY:
                raise MotionError("payload_too_large", "Maximum request body is 4096 bytes", 413)
            if self.headers.get_content_type() != "application/json":
                raise MotionError("invalid_content_type", "Content-Type must be application/json", 415)
            return strict_json(self.rfile.read(length))

        def do_GET(self):
            if not admin and not self.authorized():
                return self.reply(401, {"error": "unauthorized", "layer": "trusted_controller"})
            if self.path == ("/telemetry" if admin else "/status"):
                return self.reply(200, controller.telemetry())
            if admin and self.path == "/evidence":
                return self.reply(200, controller.evidence())
            self.reply(404, {"error": "not_found", "layer": "trusted_controller"})

        def do_POST(self):
            payload = None
            is_move = not admin and self.path == "/move"
            authenticated = admin or self.authorized()
            try:
                if not authenticated:
                    raise MotionError("unauthorized", "Controller credential required", 401)
                payload = self.body()
                if is_move:
                    controller.receipt(payload)
                    status, result = controller.move(payload, record_receipt=False)
                    return self.reply(status, result)
                if admin and self.path == "/reset":
                    return self.reply(200, controller.reset(payload))
                raise MotionError("not_found", "Unknown operation", 404)
            except MotionError as exc:
                if is_move:
                    controller.receipt(payload, authenticated=authenticated)
                self.reply(exc.status, {"ok": False, "error": exc.code, "reason_code": exc.code,
                                        "detail": exc.detail, "layer": "trusted_controller"})
    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8795)
    parser.add_argument("--admin-port", type=int, default=8798)
    parser.add_argument("--data-dir", type=Path, default=Path("runtime/missions"))
    args = parser.parse_args()
    token = os.environ.get("MISSION_BRIDGE_TOKEN", "")
    if len(token) < 24:
        parser.error("MISSION_BRIDGE_TOKEN must contain at least 24 characters")
    controller = SimulatedController(args.data_dir)
    public = ThreadingHTTPServer((args.host, args.port), make_handler(controller, token))
    admin = ThreadingHTTPServer(("127.0.0.1", args.admin_port), make_handler(controller, token, admin=True))
    threading.Thread(target=admin.serve_forever, daemon=True).start()
    print(json.dumps({"service": "simulated_motion", "public": public.server_address,
                      "admin": admin.server_address, "simulation": True}), flush=True)
    try:
        public.serve_forever()
    finally:
        public.server_close()
        admin.shutdown()
        admin.server_close()


if __name__ == "__main__":
    main()
