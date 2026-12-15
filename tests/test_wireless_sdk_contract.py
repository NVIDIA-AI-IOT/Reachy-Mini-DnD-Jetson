# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Real pinned SDK checks against loopback, never a robot.

Run in the isolated Wireless Python environment. Lightweight environments skip
these tests without importing the SDK or installing anything.
"""
from datetime import datetime
from importlib import metadata
import threading
from types import SimpleNamespace
import unittest

from speech import wireless_control


try:
    PINNED_SDK = metadata.version('reachy-mini') in wireless_control.SDK_VERSIONS
except metadata.PackageNotFoundError:
    PINNED_SDK = False

HEAD = [[1., 0., 0., 0.], [0., 1., 0., 0.], [0., 0., 1., 0.], [0., 0., 0., 1.]]


@unittest.skipUnless(PINNED_SDK, 'Requires isolated reachy-mini==1.9.0 or 1.11.0 environment')
class WirelessSDKContractTests(unittest.TestCase):
    def setUp(self):
        from reachy_mini.io import protocol
        from websockets.sync.server import serve
        from websockets.exceptions import ConnectionClosed
        self.protocol = protocol
        self.messages = []
        self.errors = []
        self.volume = 20
        self.task_error = None
        self.wireless = True
        self.closed = threading.Event()

        def handler(socket):
            try:
                self.assertEqual(socket.request.path, '/ws/sdk')
                status = protocol.DaemonStatus(
                    robot_name='loopback-fixture', state='running',
                    wireless_version=self.wireless, desktop_app_daemon=False,
                    version=metadata.version('reachy-mini'),
                    simulation_enabled=False, mockup_sim_enabled=False,
                    backend_status=None,
                )
                joints = protocol.JointPositionsMsg(
                    head_joint_positions=[0.] * 7, antennas_joint_positions=[0., 0.],
                )
                pose = protocol.HeadPoseMsg(head_pose=HEAD)
                for message in (status, joints, pose):
                    socket.send(message.model_dump_json())
                while True:
                    try:
                        raw = socket.recv(timeout=.1)
                    except TimeoutError:
                        socket.send(pose.model_dump_json())
                        continue
                    message = protocol.message_adapter.validate_json(raw)
                    self.messages.append(message)
                    if isinstance(message, protocol.TaskRequest):
                        socket.send(protocol.TaskProgress(
                            uuid=message.uuid, finished=True, error=self.task_error,
                            timestamp=datetime.now(),
                        ).model_dump_json())
                    elif isinstance(message, protocol.SetVolumeCmd):
                        self.volume = message.volume
            except ConnectionClosed:
                pass
            except BaseException as exc:
                self.errors.append(exc)
            finally:
                self.closed.set()

        self.server = serve(handler, '127.0.0.1', 0, close_timeout=.5)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.connection = SimpleNamespace(
            mode='wireless', host='127.0.0.1', port=self.server.socket.getsockname()[1],
            request=self.readback,
        )
        self.robot = None

    def readback(self, method, path, **kwargs):
        self.assertEqual((method, path), ('GET', '/api/volume/current'))
        return {'volume': self.volume}

    def tearDown(self):
        if self.robot:
            self.robot.close()
        self.server.shutdown()
        self.thread.join(timeout=2)
        self.assertFalse(self.thread.is_alive())
        self.assertEqual(self.errors, [])

    def test_actual_sdk_serializes_motion_and_waits_for_task_uuid(self):
        self.robot = wireless_control.WirelessRobot(self.connection, timeout=1)
        self.robot.enable_motors()
        self.robot.set_target(head=HEAD, antennas=[-.1, .1])
        self.robot.goto_target(head=HEAD, antennas=[-.2, .2], duration=.1)
        self.robot.close()
        self.assertTrue(self.closed.wait(1))
        self.assertEqual([message.type for message in self.messages],
                         ['set_automatic_body_yaw', 'set_torque', 'set_full_target', 'task'])
        target = self.messages[2]
        self.assertEqual(target.head, sum(HEAD, []))
        self.assertEqual(target.antennas, [-.1, .1])
        self.assertIsNone(target.body_yaw)
        task = self.messages[3]
        self.assertEqual(task.req.method.value, 'minjerk')
        self.assertEqual(task.req.head, sum(HEAD, []))
        self.assertEqual(task.req.antennas, [-.2, .2])

    def test_actual_sdk_volume_has_no_torque_motion_or_media_command(self):
        self.assertEqual(wireless_control.set_volume(self.connection, 73), 73)
        self.assertTrue(self.closed.wait(1))
        self.assertEqual([message.type for message in self.messages], ['set_volume'])
        self.assertEqual(self.volume, 73)

    def test_actual_lite_status_is_rejected_without_commands(self):
        self.wireless = False
        with self.assertRaisesRegex(RuntimeError, 'not a Reachy Mini Wireless'):
            wireless_control.WirelessRobot(self.connection, timeout=1)
        self.assertTrue(self.closed.wait(1))
        self.assertEqual(self.messages, [])

    def test_actual_task_error_reaches_worker_instead_of_false_completion(self):
        self.task_error = 'Fixture rejected movement'
        self.robot = wireless_control.WirelessRobot(self.connection, timeout=1)
        with self.assertRaisesRegex(Exception, 'Fixture rejected movement'):
            self.robot.goto_target(head=HEAD, duration=.1)


if __name__ == '__main__':
    unittest.main()
