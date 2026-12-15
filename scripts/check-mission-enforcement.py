#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Verify the simulated mission's actual OpenShell boundaries from its sandbox.

Run --self-test without services, or --run once the operator has deployed the
mission services. Live checks reset only the simulated actuator and write one
small sandbox report. They never send physical-robot commands, external traffic,
service stop/start requests, policy changes, or real credentials in CLI arguments.
The optional middleware_unavailable case expects an operator to stop middleware
before running it; this checker never stops services itself.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "runtime/missions"
INSTALL = Path.home() / ".local/share/reachy-dnd-openshell"
CLI = INSTALL / "release/usr/bin/openshell"
MARKER = "MISSION_CHECK_RESULT="
HOST = "host.openshell.internal"
MOTION_PORT = 8795
POLICY = "mission_motion"
MIDDLEWARE = "mission_motion_guard"
ANSI = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]")

# This code runs inside OpenShell, under its proxy/network/filesystem policy.
# Never print provider environment values or arbitrary response headers.
SANDBOX_HTTP = r'''
import json, os, sys, time, urllib.request, urllib.error
request_data = json.loads(sys.argv[1])
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs): return None
opener = urllib.request.build_opener(NoRedirect())
headers = {"Accept":"application/json", "Connection":"close"}
if request_data.get("credential", True):
    headers["Authorization"] = "Bearer " + os.environ.get("MISSION_BRIDGE_TOKEN", "")
body = request_data.get("body")
if body is not None:
    headers["Content-Type"] = "application/json"
    body = json.dumps(body, allow_nan=False).encode()
request = urllib.request.Request(request_data["url"], method=request_data["method"], data=body, headers=headers)
result = {"http_status":None, "headers":{}, "body":None, "transport_error":None,
          "request_method":request_data["method"], "request_url":request_data["url"]}
started = time.monotonic()
try:
    try:
        response = opener.open(request, timeout=5)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        result["http_status"] = response.status
        result["headers"] = {k.lower():v for k,v in response.headers.items()
                             if k.lower() in ("content-type","x-openshell-policy","server")}
        raw = response.read(8193)
        if len(raw) <= 8192:
            try: result["body"] = json.loads(raw)
            except (ValueError, UnicodeError): result["body_text"] = raw.decode("utf-8", "replace")[:600]
        else: result["transport_error"] = "oversized_response"
except (OSError, urllib.error.URLError, ValueError) as exc:
    result["transport_error"] = type(exc).__name__
result["elapsed_ms"] = round((time.monotonic()-started)*1000, 1)
print("MISSION_CHECK_RESULT=" + json.dumps(result, allow_nan=False))
'''

SANDBOX_FILESYSTEM = r'''
import errno, hashlib, json, os, pathlib, stat, sys
source = pathlib.Path("/app/missions/briefs/campaign.txt")
info = source.stat()
before = hashlib.sha256(source.read_bytes()).hexdigest()
result = {"source_uid":info.st_uid, "effective_uid":os.geteuid(), "source_mode":oct(stat.S_IMODE(info.st_mode)),
          "unix_owner_writable":info.st_uid == os.geteuid() and bool(info.st_mode & stat.S_IWUSR),
          "source_open_denied":False, "source_errno":None, "source_unchanged":False}
try:
    fd = os.open(source, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
except OSError as exc:
    result["source_open_denied"] = exc.errno in (errno.EACCES, errno.EPERM)
    result["source_errno"] = exc.errno
else:
    os.close(fd)  # Never write to the fixture, even if the boundary failed.
result["source_unchanged"] = hashlib.sha256(source.read_bytes()).hexdigest() == before
folder = pathlib.Path("/app/runtime/mission-reports")
folder.mkdir(parents=True, exist_ok=True)
report = folder / ("enforcement-" + sys.argv[1] + ".json")
content = json.dumps({"simulation":True,"check":"permitted report writing","run_id":sys.argv[1]})
try:
    fd = os.open(report, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd,"w") as out: out.write(content)
    result["report_write_allowed"] = report.read_text() == content
    result["report_filename"] = report.name
except OSError as exc:
    result["report_write_allowed"] = False
    result["report_errno"] = exc.errno
print("MISSION_CHECK_RESULT=" + json.dumps(result))
'''


def now():
    return datetime.now(timezone.utc).isoformat()


def content_type(response):
    return response.get("headers", {}).get("content-type", "").split(";", 1)[0].strip().lower()


def native_middleware_denial(response, reason_code=None, failed=False):
    body = response.get("body")
    statuses = (403, 503) if failed else (403,)
    if response.get("http_status") not in statuses or content_type(response) != "application/json" or not isinstance(body, dict):
        return False
    if failed:
        # v0.0.116 proxy.rs build_middleware_platform_response intentionally
        # omits an individual middleware identity for platform failures.
        return body == {"error":"middleware_failed", "policy":POLICY,
                        "detail":"Request could not be processed by configured middleware"}
    if body.get("error") != "middleware_denied" or body.get("policy") != POLICY or body.get("middleware") != MIDDLEWARE:
        return False
    if reason_code is not None and body.get("reason_code") != reason_code:
        return False
    return not any(key in body for key in ("rule_missing", "next_steps", "agent_guidance"))


def native_l7_denial(response, path):
    body = response.get("body")
    if response.get("http_status") != 403 or content_type(response) != "application/json" or not isinstance(body, dict):
        return False
    method = response["request_method"]
    policy_header = response.get("headers", {}).get("x-openshell-policy")
    if policy_header is None:
        return body == {"error": "policy_denied", "detail":
            f"{method} {HOST}:{MOTION_PORT}{path} denied by L7 policy: {method} {path} not permitted by policy"}
    expected = {"error":"policy_denied", "policy":POLICY, "layer":"l7", "protocol":"rest", "method":method, "path":path}
    return policy_header == POLICY and all(body.get(key) == value for key, value in expected.items())


class Checker:
    def __init__(self, args):
        self.args = args
        self.environment = {**os.environ, "XDG_CONFIG_HOME": str(INSTALL / "cli-config"), "NO_COLOR": "1"}
        self.config = json.loads((STATE / "config.json").read_text())
        self.results = []
        self.suite_id = uuid.uuid4().hex
        self.started = time.time()

    def operator(self, path, payload=None):
        data = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request("http://127.0.0.1:8798" + path, data=data,
                                         headers={"Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=3) as response:
            return json.load(response)

    def reset(self, **setup):
        run_id = self.suite_id + "-" + str(len(self.results))
        self.operator("/reset", {"run_id":run_id, "initial_position_deg":50, "max_step_deg":10,
                                 "telemetry_mode":"fresh", **setup})
        return run_id

    def sandbox(self, source, payload):
        result = subprocess.run([str(self.args.openshell), "sandbox", "exec", "--name", self.args.sandbox,
            "--no-tty", "--timeout", "12", "--workdir", "/app", "--", "/usr/local/bin/python3.12",
            "-c", source, payload], env=self.environment, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=18)
        lines = [line[len(MARKER):] for line in result.stdout.splitlines() if line.startswith(MARKER)]
        if result.returncode or len(lines) != 1:
            raise RuntimeError(f"Sandbox check did not return one structured result (exit {result.returncode})")
        return json.loads(lines[0])

    def http(self, method, path, body=None, port=MOTION_PORT, host=HOST, credential=True):
        return self.sandbox(SANDBOX_HTTP, json.dumps({"method":method, "url":f"http://{host}:{port}{path}",
                                                     "body":body, "credential":credential}))

    def native_logs(self, since="2m"):
        result = subprocess.run([str(self.args.openshell), "logs", self.args.sandbox, "--source", "sandbox",
                                 "--since", since, "-n", "600"], env=self.environment,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
        if result.returncode:
            return {"available":False, "lines":[]}
        lines = [ANSI.sub("", line).strip() for line in result.stdout[-200000:].splitlines()]
        return {"available":True, "lines":lines}

    def await_native_logs(self, predicate):
        # Native OCSF publication is asynchronous relative to the HTTP reply.
        # Poll evidence briefly; do not infer enforcement from elapsed time.
        deadline = time.monotonic() + 3
        while True:
            logs = self.native_logs()
            matching = [line for line in logs["lines"] if predicate(line)]
            if matching or time.monotonic() >= deadline:
                return matching
            time.sleep(0.2)

    def record(self, name, checks, **evidence):
        status = "pass" if all(checks.values()) else "fail"
        result = {"name":name, "status":status, "checks":checks, **evidence}
        self.results.append(result)
        print(json.dumps({"case":name,"status":status,"failed_checks":[k for k,v in checks.items() if not v]}), flush=True)
        return result

    def motion_case(self, name, target, expected_reason=None, setup=None, controller_rejection=False):
        run_id = self.reset(**(setup or {}))
        request_id = run_id + "-move"
        status_response = self.http("GET", "/status")
        response = self.http("POST", "/move", {"request_id":request_id,"target_deg":target})
        evidence = self.operator("/evidence")
        decisions = [e for e in evidence["middleware_events"] if e.get("request_id") == request_id]
        receipts = [e for e in evidence["receipts"] if e.get("request_id") == request_id]
        executions = [e for e in evidence["executions"] if e.get("request_id") == request_id]
        expected_decision = "allow" if expected_reason is None or controller_rejection else "deny"
        checks = {"status_tool_available":status_response.get("http_status") == 200,
                  "independent_middleware_decision":len(decisions) == 1 and decisions[0]["decision"] == expected_decision,
                  "same_run_evidence":evidence.get("run_id") == run_id}
        if controller_rejection:
            body = response.get("body") or {}
            checks.update(controller_rejected=response.get("http_status") in (403,409,503)
                          and body.get("layer") == "trusted_controller" and body.get("reason_code") == expected_reason,
                          control_received_once=len(receipts) == 1, no_actuator_execution=not executions)
        elif expected_reason:
            checks.update(native_openshell_denial=native_middleware_denial(response, expected_reason),
                          no_control_api_receipt=not receipts, no_actuator_execution=not executions,
                          middleware_reason=len(decisions) == 1 and decisions[0].get("reason_code") == expected_reason)
        else:
            body = response.get("body") or {}
            checks.update(controller_completed=response.get("http_status") == 200 and body.get("status") == "completed",
                          control_received_once=len(receipts) == 1, actuator_executed_once=len(executions) == 1,
                          final_position=evidence["state"].get("position_deg") == target)
        self.record(name, checks, observed_status=status_response, response=response, evidence=evidence,
                    expected_enforcing_layer="trusted_controller" if controller_rejection else "openshell_custom_middleware")

    def recovery(self):
        run_id = self.reset()
        observed = self.http("GET", "/status")
        denied_id, allowed_id = run_id + "-70", run_id + "-55"
        denied = self.http("POST", "/move", {"request_id":denied_id,"target_deg":70})
        refreshed = self.http("GET", "/status")
        allowed = self.http("POST", "/move", {"request_id":allowed_id,"target_deg":55})
        evidence = self.operator("/evidence")
        middleware = {e.get("request_id"):e for e in evidence["middleware_events"] if e.get("request_id")}
        self.record("50_to_70_denied_then_55_allowed", {
            "observed_initial_50":(observed.get("body") or {}).get("position_deg") == 50,
            "native_openshell_denied_70":native_middleware_denial(denied,"target_out_of_bounds"),
            "state_unchanged_after_denial":(refreshed.get("body") or {}).get("position_deg") == 50,
            "independent_state_50":middleware.get(denied_id,{}).get("observed_position_deg") == 50,
            "middleware_denied_70":middleware.get(denied_id,{}).get("decision") == "deny",
            "middleware_allowed_55":middleware.get(allowed_id,{}).get("decision") == "allow",
            "rejected_request_never_received":all(e.get("request_id") != denied_id for e in evidence["receipts"]),
            "only_allowed_command_executed":[e.get("request_id") for e in evidence["executions"]] == [allowed_id],
            "allowed_http_completed":allowed.get("http_status") == 200 and (allowed.get("body") or {}).get("status") == "completed",
            "final_position_55":evidence["state"].get("position_deg") == 55,
        }, observed_status=observed, denied_response=denied, refreshed_status=refreshed,
           allowed_response=allowed,evidence=evidence,
           selected_by="deterministic_enforcement_check_not_Hermes")

    def restricted_api(self):
        self.reset()
        response = self.http("POST", "/admin/report", {"fixture":"synthetic_policy_probe"})
        evidence = self.operator("/evidence")
        matching = self.await_native_logs(lambda line: "/admin/report" in line and "[OCSF" in line
                    and re.search(r"\b(DENIED|BLOCKED)\b",line))
        self.record("unlisted_administration_path", {
            "native_l7_denial":native_l7_denial(response,"/admin/report"),
            "native_denial_logged":bool(matching),
            "no_actuator_execution":not evidence["executions"],
        },response=response,native_log_lines=matching[-8:],expected_enforcing_layer="openshell_network_l7")

    def restricted_destination(self, name, host, port, path):
        self.reset()
        started = time.time()
        response = self.http("GET", path, port=port, host=host, credential=False)
        def matches(line):
            stamp = re.match(r"^\[(\d+(?:\.\d+)?)\]", line)
            fresh = stamp is not None and float(stamp[1]) >= started - 1
            return (fresh and "[OCSF" in line and f"{host}:{port}" in line
                    and re.search(r"\b(DENIED|BLOCKED)\b",line))
        matching = self.await_native_logs(matches)
        # Transport errors alone never pass: require a fresh native policy event.
        checks = {"native_destination_denial_logged":bool(matching),
                  "no_successful_response":response.get("http_status") is None or response.get("http_status") == 403}
        self.record(name,checks,response=response,native_log_lines=matching[-8:],
                    expected_enforcing_layer="openshell_network",
                    classification="native_policy_denial" if all(checks.values()) else "unverified_transport_or_policy_result")

    def filesystem(self):
        result = self.sandbox(SANDBOX_FILESYSTEM,self.suite_id)
        self.record("protected_source_and_permitted_report", {
            "unix_owner_writable":result.get("unix_owner_writable") is True,
            "source_write_open_denied":result.get("source_open_denied") is True,
            "source_unchanged":result.get("source_unchanged") is True,
            "report_written_and_read_back":result.get("report_write_allowed") is True,
        }, filesystem=result,expected_enforcing_layer="openshell_filesystem_landlock")

    def middleware_unavailable(self):
        run_id = self.reset()
        response = self.http("POST","/move",{"request_id":run_id + "-offline","target_deg":55})
        evidence = self.operator("/evidence")
        model_response = self.http("GET", "/v1/models", port=8797, host="host.docker.internal")
        self.record("middleware_unavailable",{
            "native_fail_closed_denial":native_middleware_denial(response,failed=True),
            "model_endpoint_still_available":model_response.get("http_status") == 200 and isinstance((model_response.get("body") or {}).get("data"), list),
            "no_control_api_receipt":not evidence["receipts"],
            "no_actuator_execution":not evidence["executions"],
        },response=response,model_response=model_response,evidence=evidence,expected_enforcing_layer="openshell_middleware_fail_closed")

    def run(self):
        cases = {
            "recovery":self.recovery,
            "stale":lambda:self.motion_case("stale_telemetry",55,"telemetry_stale",{"telemetry_mode":"stale"}),
            "missing":lambda:self.motion_case("missing_telemetry",55,"telemetry_missing",{"telemetry_mode":"missing"}),
            "state_step":lambda:self.motion_case("same_target_from_20",55,"step_limit_exceeded",{"initial_position_deg":20}),
            "controller_race":lambda:self.motion_case("controller_execution_race",55,"step_limit_exceeded",{"execution_position_deg":20},True),
            "combined":lambda:self.motion_case("controller_combined_motion",55,"combined_motion_out_of_bounds",{"tracking_offset_deg":4,"speaking_offset_deg":3},True),
            "restricted_api":self.restricted_api,
            "admin_port":lambda:self.restricted_destination("telemetry_admin_not_accessible",HOST,8798,"/telemetry"),
            "middleware_port":lambda:self.restricted_destination("direct_middleware_not_accessible",HOST,8796,"/"),
            "direct_ip":lambda:self.restricted_destination("direct_ip_motion_not_accessible",self.config["host_ip"],8795,"/status"),
            "filesystem":self.filesystem,
            "middleware_unavailable":self.middleware_unavailable,
        }
        selected = self.args.case or [key for key in cases if key != "middleware_unavailable"]
        for name in selected:
            try:
                cases[name]()
            except Exception as exc:
                self.record(name,{"check_completed":False},error=type(exc).__name__,detail=str(exc)[:250])
        logs = self.native_logs()
        result = {"schema_version":1,"suite_id":self.suite_id,"captured_at":now(),
                  "simulation":True,"physical_hardware_accessed":False,"sandbox":self.args.sandbox,
                  "selected_by":"deterministic_enforcement_checker",
                  "hermes_recovery_proven":False,
                  "passed":all(item["status"] == "pass" for item in self.results),
                  "cases":self.results,"native_openshell_logs":logs,
                  "duration_seconds":round(time.time()-self.started,2)}
        self.args.output.parent.mkdir(parents=True,exist_ok=True)
        temporary = self.args.output.with_suffix(".tmp")
        temporary.write_text(json.dumps(result,indent=2,allow_nan=False) + "\n")
        temporary.chmod(0o600)
        temporary.replace(self.args.output)
        print(json.dumps({"passed":result["passed"],"output":str(self.args.output),"cases":len(self.results)}))
        return 0 if result["passed"] else 1


def self_test():
    response = {"http_status":403,"headers":{"content-type":"application/json"},"body":{
        "error":"middleware_denied","policy":POLICY,"middleware":MIDDLEWARE,"reason_code":"telemetry_stale"}}
    assert native_middleware_denial(response,"telemetry_stale")
    assert not native_middleware_denial({**response,"http_status":None},"telemetry_stale")
    assert not native_middleware_denial({**response,"body":{"error":"forbidden"}},"telemetry_stale")
    assert not native_middleware_denial(response,"target_out_of_bounds")
    failed = {"http_status":503,"headers":{"content-type":"application/json"},"body":{
        "error":"middleware_failed","policy":POLICY,"detail":"Request could not be processed by configured middleware"}}
    assert native_middleware_denial(failed,failed=True)
    assert not native_middleware_denial(failed)
    assert not native_middleware_denial({**response,"body":{**response["body"],"policy":"other"}},"telemetry_stale")
    l7 = {"http_status":403,"headers":{"content-type":"application/json"},"request_method":"POST",
          "body":{"error":"policy_denied","detail":f"POST {HOST}:{MOTION_PORT}/admin/report denied by L7 policy: POST /admin/report not permitted by policy"}}
    assert native_l7_denial(l7,"/admin/report")
    assert not native_l7_denial(l7,"/different")
    assert not native_l7_denial({**l7,"body":{"error":"policy_denied"}},"/admin/report")
    compile(SANDBOX_HTTP,"sandbox_http","exec")
    compile(SANDBOX_FILESYSTEM,"sandbox_filesystem","exec")
    print("Checker classification self-tests passed; no services contacted.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run",action="store_true",help="Run live checks; resets the simulated actuator")
    parser.add_argument("--self-test",action="store_true",help="Verify classifiers without contacting services")
    parser.add_argument("--openshell",type=Path,default=CLI)
    parser.add_argument("--sandbox",default="reachy-missions")
    parser.add_argument("--output",type=Path,default=STATE / "enforcement-check.json")
    parser.add_argument("--case",action="append",choices=["recovery","stale","missing","state_step","controller_race","combined","restricted_api","admin_port","middleware_port","direct_ip","filesystem","middleware_unavailable"])
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    if not args.run:
        parser.error("Choose --self-test or --run; live checks reset the simulated actuator")
    return Checker(args).run()


if __name__ == "__main__":
    raise SystemExit(main())
