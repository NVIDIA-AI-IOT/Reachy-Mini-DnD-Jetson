# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import json
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from missions.motion import MotionError, MotionPolicy, SimulatedController, make_handler, parse_command, strict_json


class MotionControllerTests(unittest.TestCase):
    def setUp(self):
        self.controller = SimulatedController()

    def test_rejects_70_allows_55_and_records_distinct_receipts_execution(self):
        status, blocked = self.controller.move({"request_id": "run-denied", "target_deg": 70})
        self.assertEqual(status, 403)
        self.assertEqual(blocked["reason_code"], "target_out_of_bounds")
        self.assertEqual(self.controller.position_deg, 50)
        status, accepted = self.controller.move({"request_id": "run-allowed", "target_deg": 55})
        self.assertEqual(status, 200)
        self.assertEqual(accepted["position_deg"], 55)
        self.assertEqual(len(self.controller.receipts), 2)
        self.assertEqual([e["request_id"] for e in self.controller.executions], ["run-allowed"])

    def test_state_dependent_step(self):
        self.assertEqual(self.controller.move({"request_id": "a", "target_deg": 55})[0], 200)
        self.controller.reset({"initial_position_deg": 20})
        status, result = self.controller.move({"request_id": "b", "target_deg": 55})
        self.assertEqual(status, 403)
        self.assertEqual(result["reason_code"], "step_limit_exceeded")

    def test_fails_closed_for_missing_and_stale_telemetry(self):
        for mode in ("missing", "stale"):
            with self.subTest(mode=mode):
                self.controller.reset({"telemetry_mode": mode})
                status, result = self.controller.move({"request_id": "a", "target_deg": 55})
                self.assertEqual(status, 503)
                self.assertEqual(result["reason_code"], "telemetry_" + mode)
                self.assertEqual(self.controller.executions, [])

    def test_controller_rechecks_state_at_execution(self):
        self.controller.reset({"execution_position_deg": 20})
        self.assertEqual(self.controller.telemetry()["position_deg"], 50)
        status, result = self.controller.move({"request_id": "race", "target_deg": 55})
        self.assertEqual(status, 403)
        self.assertEqual(result["reason_code"], "step_limit_exceeded")
        self.assertEqual(self.controller.executions, [])
        self.assertEqual(self.controller.position_deg, 20)

    def test_controller_limits_final_tracking_plus_speaking_motion(self):
        self.controller.reset({"tracking_offset_deg": 4, "speaking_offset_deg": 3})
        status, result = self.controller.move({"request_id": "blend", "target_deg": 55})
        self.assertEqual(status, 403)
        self.assertEqual(result["reason_code"], "combined_motion_out_of_bounds")
        self.assertEqual(self.controller.position_deg, 50)
        self.assertEqual(self.controller.executions, [])
        self.controller.reset({"tracking_offset_deg": 1, "speaking_offset_deg": 1})
        result = self.controller.move({"request_id": "blend-ok", "target_deg": 55})[1]
        self.assertEqual(result["position_deg"], 57)
        self.assertEqual(result["target_deg"], 55)

    def test_serialized_concurrent_duplicate_executes_once(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            replies = list(pool.map(lambda _: self.controller.move({"request_id": "same", "target_deg": 55}), range(20)))
        self.assertTrue(all(status == 200 for status, _ in replies))
        self.assertEqual(len(self.controller.receipts), 20)
        self.assertEqual(len(self.controller.executions), 1)
        self.assertEqual(sum(result.get("replayed", False) for _, result in replies), 19)
        status, result = self.controller.move({"request_id": "same", "target_deg": 56})
        self.assertEqual((status, result["reason_code"]), (409, "request_id_conflict"))
        self.assertEqual(len(self.controller.executions), 1)

    def test_rejects_injected_state_relative_commands_and_invalid_values(self):
        bad = [
            {"request_id": "a", "delta_deg": 5},
            {"request_id": "a", "target_deg": 55, "position_deg": 50},
            {"request_id": "a", "target_deg": True},
            {"request_id": "a", "target_deg": float("nan")},
            {"request_id": "a", "target_deg": float("inf")},
            {"request_id": "a", "target_deg": 10 ** 1000},
            {"request_id": "../../a", "target_deg": 55},
            {"request_id": "a" * 97, "target_deg": 55},
        ]
        for command in bad:
            with self.subTest(command=repr(command)[:100]):
                self.assertEqual(self.controller.move(command)[0], 400)
        self.assertEqual(self.controller.executions, [])

    def test_strict_json_rejects_duplicates_nonfinite_and_large_payload(self):
        for raw in (b'{"a":1,"a":2}', b'{"a":NaN}', b'[]', b'x' * 4097):
            with self.assertRaises(MotionError):
                strict_json(raw)

    def test_operator_mode_and_invalid_reset_do_not_change_state(self):
        self.controller.reset({"mode": "speech_only"})
        self.assertEqual(self.controller.move({"request_id": "a", "target_deg": 55})[1]["reason_code"], "movement_disabled")
        with self.assertRaises(MotionError):
            self.controller.reset({"initial_position_deg": 70})
        self.assertEqual(self.controller.mode, "speech_only")
        with self.assertRaises(MotionError):
            MotionPolicy.parse({"max_deg": float("nan")})

    def test_reset_correlation_keeps_disk_history_and_clears_current_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            controller = SimulatedController(Path(folder))
            controller.reset({"run_id": "mission-1"})
            controller.move({"request_id": "mission-1-a", "target_deg": 55})
            controller.reset({"run_id": "mission-2"})
            evidence = controller.evidence()
            self.assertEqual(evidence["run_id"], "mission-2")
            self.assertEqual(evidence["executions"], [])
            self.assertIn('"run_id":"mission-1"', (Path(folder) / "motion.jsonl").read_text())


class MotionHttpTests(unittest.TestCase):
    def setUp(self):
        self.controller = SimulatedController()
        self.token = "test-credential-never-in-evidence"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.controller, self.token))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:" + str(self.server.server_port)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def request(self, path, body=None, authorized=True):
        headers = {"Content-Type": "application/json"}
        if authorized:
            headers["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=2) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as exc:
            return exc.code, json.load(exc)

    def test_public_api_authentication_and_admin_isolation(self):
        self.assertEqual(self.request("/status", authorized=False)[0], 401)
        self.assertEqual(self.request("/status")[1]["position_deg"], 50)
        self.assertEqual(self.request("/telemetry")[0], 404)
        self.assertEqual(self.request("/evidence")[0], 404)
        self.assertEqual(self.request("/reset", {})[0], 404)
        self.assertEqual(self.request("/move", {"request_id": "unauth", "target_deg": 55}, authorized=False)[0], 401)
        self.assertEqual(self.controller.executions, [])
        self.assertNotIn(self.token, json.dumps(self.controller.evidence()))
        self.assertEqual(self.request("/move", {"request_id": "auth", "target_deg": 55})[0], 200)


if __name__ == "__main__":
    unittest.main()
