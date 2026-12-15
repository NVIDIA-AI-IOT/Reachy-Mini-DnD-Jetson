# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from concurrent import futures
import importlib.util
from pathlib import Path
import tempfile
import unittest

from missions.motion import SimulatedController

HAS_GRPC = importlib.util.find_spec("grpc") is not None
if HAS_GRPC:
    import grpc
    from google.protobuf.empty_pb2 import Empty
    from google.protobuf.struct_pb2 import Struct
    from missions.middleware import MotionMiddleware, TelemetryReader
    from missions.proto import supervisor_middleware_pb2 as pb
    from missions.proto import supervisor_middleware_pb2_grpc as rpc


@unittest.skipUnless(HAS_GRPC, "Install missions/requirements-middleware.txt for protocol tests")
class MotionMiddlewareTests(unittest.TestCase):
    def setUp(self):
        self.controller = SimulatedController()
        self.middleware = MotionMiddleware(self.controller.telemetry)

    def request(self, target=55, **changes):
        request = pb.HttpRequestEvaluation(
            middleware_name="reachy-motion", phase=pb.SUPERVISOR_MIDDLEWARE_PHASE_PRE_CREDENTIALS,
            context=pb.RequestContext(request_id="openshell-request-1", sandbox_id="test-sandbox"),
            target=pb.HttpRequestTarget(scheme="http", host="host.openshell.internal", port=8795, method="POST", path="/move"),
            body=(f'{{"request_id":"command-1","target_deg":{target}}}').encode(),
        )
        for key, value in changes.items():
            setattr(request, key, value)
        return request

    def evaluate(self, target=55, **changes):
        return self.middleware.EvaluateHttpRequest(self.request(target, **changes), None)

    def test_denies_70_and_allows_55_using_independent_state(self):
        denied = self.evaluate(70)
        self.assertEqual(denied.decision, pb.DECISION_DENY)
        self.assertEqual(denied.reason_code, "target_out_of_bounds")
        self.assertEqual(self.middleware.events[-1]["observed_position_deg"], 50)
        self.assertEqual(self.middleware.events[-1]["target_deg"], 70)
        self.assertEqual(self.middleware.events[-1]["openshell_request_id"], "openshell-request-1")
        self.assertEqual(self.controller.receipts, [])
        self.assertEqual(self.controller.executions, [])
        self.assertEqual(self.evaluate(55).decision, pb.DECISION_ALLOW)
        # Protocol unit test only: actual forwarding/blocking is verified by
        # deployment integration through OpenShell, not fabricated by this test.
        self.assertEqual(self.controller.receipts, [])

    def test_same_absolute_target_depends_on_trusted_current_state(self):
        self.assertEqual(self.evaluate(55).decision, pb.DECISION_ALLOW)
        self.controller.reset({"initial_position_deg": 20})
        self.assertEqual(self.evaluate(55).reason_code, "step_limit_exceeded")

    def test_missing_stale_or_unavailable_telemetry_fail_closed(self):
        for mode in ("missing", "stale"):
            self.controller.reset({"telemetry_mode": mode})
            self.assertEqual(self.evaluate().reason_code, "telemetry_" + mode)
        def unavailable():
            raise OSError("offline")
        self.middleware.telemetry = unavailable
        self.assertEqual(self.evaluate().reason_code, "telemetry_unavailable")

    def test_malformed_and_nonfinite_telemetry_rejected(self):
        observed = self.controller.telemetry()
        for patch in ({"position_deg": float("nan")}, {"age_ms": -1}, {"policy": {"unknown": 1}}, {"telemetry_mode": "unknown"}):
            self.middleware.telemetry = lambda patch=patch: {**observed, **patch}
            self.assertEqual(self.evaluate().reason_code, "telemetry_invalid")

    def test_agent_cannot_supply_trusted_state_or_relative_delta(self):
        for body in (b'{"request_id":"a","target_deg":55,"position_deg":50}',
                     b'{"request_id":"a","delta_deg":5}',
                     b'{"request_id":"a","target_deg":NaN}',
                     b'{"request_id":"a","target_deg":55,"target_deg":56}', b'x' * 4097):
            self.assertEqual(self.evaluate(body=body).decision, pb.DECISION_DENY)

    def test_status_remains_available_with_stale_telemetry(self):
        self.controller.reset({"telemetry_mode": "stale"})
        request = self.request(body=b"")
        request.target.method, request.target.path = "GET", "/status"
        self.assertEqual(self.middleware.EvaluateHttpRequest(request, None).decision, pb.DECISION_ALLOW)

    def test_wrong_binding_destination_query_and_operations_are_denied(self):
        for field, value in (("host", "evil.example"), ("port", 8798), ("path", "/reset"), ("method", "DELETE"), ("query", "position=0")):
            request = self.request()
            setattr(request.target, field, value)
            self.assertEqual(self.middleware.EvaluateHttpRequest(request, None).decision, pb.DECISION_DENY)
        self.assertEqual(self.evaluate(middleware_name="other").reason_code, "invalid_binding")
        self.assertEqual(self.evaluate(phase=pb.SUPERVISOR_MIDDLEWARE_PHASE_PRE_RETURN).reason_code, "invalid_phase")

    def test_config_and_controller_limits_both_apply(self):
        config = Struct()
        config.update({"max_step_deg": 2})
        request = self.request()
        request.config.CopyFrom(config)
        self.assertEqual(self.middleware.EvaluateHttpRequest(request, None).reason_code, "step_limit_exceeded")
        self.controller.reset({"max_step_deg": 2})
        self.assertEqual(self.evaluate().reason_code, "step_limit_exceeded")

    def test_controller_execution_race_and_final_blend_are_separate_layer(self):
        for config, expected in (({"execution_position_deg": 20}, "step_limit_exceeded"),
                                 ({"tracking_offset_deg": 4, "speaking_offset_deg": 3}, "combined_motion_out_of_bounds")):
            self.controller.reset(config)
            self.assertEqual(self.evaluate().decision, pb.DECISION_ALLOW)
            status, outcome = self.controller.move({"request_id": "command-1", "target_deg": 55})
            self.assertEqual(status, 403)
            self.assertEqual(outcome["reason_code"], expected)
            self.assertEqual(outcome["layer"], "trusted_controller")
            self.assertEqual(len(self.controller.receipts), 1)
            self.assertEqual(self.controller.executions, [])

    def test_evidence_joins_controller_run_without_claiming_native_logs(self):
        with tempfile.TemporaryDirectory() as folder:
            controller = SimulatedController(Path(folder))
            middleware = MotionMiddleware(controller.telemetry, Path(folder))
            middleware.EvaluateHttpRequest(self.request(70), None)
            evidence = controller.evidence()
            self.assertEqual(len(evidence["middleware_events"]), 1)
            self.assertEqual(evidence["middleware_events"][0]["layer"], "custom_middleware")
            self.assertEqual(evidence["receipts"], [])
            controller.reset({})
            self.assertEqual(controller.evidence()["middleware_events"], [])

    def test_real_grpc_protocol_describe_validate_and_evaluate(self):
        server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
        rpc.add_SupervisorMiddlewareServicer_to_server(self.middleware, server)
        port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        try:
            with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
                stub = rpc.SupervisorMiddlewareStub(channel)
                manifest = stub.Describe(Empty(), timeout=2)
                self.assertEqual(manifest.name, "reachy-motion")
                self.assertEqual(manifest.bindings[0].max_payload_bytes, 4096)
                config = Struct()
                config.update({"max_deg": 60, "max_step_deg": 10})
                self.assertTrue(stub.ValidateConfig(pb.ValidateConfigRequest(config=config, middleware_name="reachy-motion"), timeout=2).valid)
                config.update({"max_deg": -1})
                self.assertFalse(stub.ValidateConfig(pb.ValidateConfigRequest(config=config, middleware_name="reachy-motion"), timeout=2).valid)
                self.assertEqual(stub.EvaluateHttpRequest(self.request(70), timeout=2).reason_code, "target_out_of_bounds")
                self.assertEqual(stub.EvaluateHttpRequest(self.request(55), timeout=2).decision, pb.DECISION_ALLOW)
        finally:
            server.stop(0).wait()

    def test_telemetry_endpoint_is_operator_fixed_loopback(self):
        for url in ("http://evil.example/telemetry", "http://127.0.0.1:8798/reset", "http://127.0.0.1:8798/telemetry?state=50"):
            with self.assertRaises(ValueError):
                TelemetryReader(url)


if __name__ == "__main__":
    unittest.main()
