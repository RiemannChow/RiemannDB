import os
import secrets
import tempfile
import threading
import unittest
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace as Message
from unittest.mock import patch

from riemanndb import MemoryDB
from riemanndb.device import PROFILES, detect_board, probe, profile_for, read_key_file
from riemanndb.ros2 import Recorder, SensorMapper


def sample(sec=10, ns=0):
    header = Message(frame_id="optical", stamp=Message(sec=sec, nanosec=ns))
    return Message(
        header=header,
        format="jpeg",
        data=bytearray(b"picture"),
        angular_velocity=Message(x=1, y=2, z=3),
        linear_acceleration=Message(x=0, y=0, z=9.8),
    )


def pose(sec, x):
    msg = sample(sec)
    msg.header.frame_id = "odom"
    msg.child_frame_id = "base"
    msg.pose = Message(pose=Message(position=Message(x=x, y=0, z=0)))
    return msg


class DeviceTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.path = self.root / "memory.db"
        self.profile = profile_for("raspberry-pi")

    def test_board_detection_and_probe(self):
        model = self.root / "model"
        self.assertEqual(detect_board(model), "generic")
        for text, name in [
            (b"NVIDIA Jetson Orin Nano\x00", "jetson"),
            (b"Raspberry Pi 5 Model B Rev 1.0\x00", "raspberry-pi"),
        ]:
            model.write_bytes(text)
            self.assertEqual(detect_board(model), name)
        with patch("riemanndb.device.detect_board", return_value="generic"):
            self.assertFalse(probe(self.root, "jetson")["board_matched"])
            with self.assertRaisesRegex(RuntimeError, "ARM64"):
                probe(self.root, "jetson", require_board=True)
        self.assertEqual(list(self.root.iterdir()), [model])
        with self.assertRaises(ValueError):
            profile_for("other")

    def test_timestamp_and_pose_filter(self):
        m = SensorMapper("robot", self.profile)
        m.map("odometry", "/odom", pose(11, 11))
        self.assertNotIn("position", m.map("image", "/image", sample(10)))
        m.map("odometry", "/odom", pose(10, 10))
        matched = m.map("image", "/image", sample(10, 250_000_000))
        self.assertEqual(matched["frame"], "odom")
        self.assertEqual(matched["position"], (10, 0, 0))
        self.assertEqual(matched["metadata"]["sensor_frame"], "optical")
        self.assertEqual(matched["event_id"], "10250000000")
        self.assertNotIn("position", m.map("imu", "/imu", sample(10, 250_000_001)))
        with self.assertRaises(ValueError):
            m.map("odometry", "/odom", pose(10, 999))
        with self.assertRaises(ValueError):
            m.map("image", "/image", sample(10, 10**9))

    def test_rejected_pose_never_tags_image_or_imu_after_restart(self):
        for x in (2, 99):
            recorder = Recorder(self.path, self.profile)
            try:
                recorder.submit("odometry", "/odom", pose(10, x))
                if x == 99:
                    recorder.submit("image", "/camera", sample(ns=1))
                    recorder.submit("imu", "/imu", sample(ns=2))
            finally:
                recorder.close()
        self.assertEqual(recorder.stats()["rejected"], 1)
        self.assertEqual(recorder.stats()["processed"], 2)
        with MemoryDB(self.path, read_only=True) as db:
            self.assertEqual(db.search(modality="odometry")[0].position, (2, 0, 0))
            for kind in ("image", "imu"):
                record = db.search(modality=kind)[0]
                self.assertIsNone(record.position)
                self.assertNotIn("pose_stamp_ns", record.metadata)

    def test_flush_replay_and_spatial_query(self):
        for _ in range(2):
            r = Recorder(self.path, self.profile)
            try:
                frame = sample(ns=100)
                r.submit("odometry", "/odom", pose(10, 2))
                r.submit("image", "/camera", frame)
                frame.data.clear()
                self.assertFalse(r.submit("image", "/camera", frame))
                r.submit("imu", "/imu", sample(ns=200))
                frame.data.extend(b"conflicting")
                r.submit("image", "/camera", frame)
            finally:
                r.close()
            self.assertEqual(r.stats()["processed"], 3)
            self.assertEqual(r.stats()["invalid"], 1)
            self.assertEqual(r.stats()["rejected"], 1)
        with MemoryDB(self.path, read_only=True) as db:
            self.assertEqual(db.stats()["records"], 3)
            frame = db.search(modality="image", frame="odom", near=(2, 0, 0), radius=0)[0]
            self.assertEqual(db.read_payload(frame.id), b"picture")
            imu = db.search(modality="imu")[0]
            self.assertEqual(imu.metadata["angular_velocity"], [1, 2, 3])
            self.assertEqual(db.policy.budget_bytes, 96 * 1024**2)

    def test_queue_overflow_and_invalid_messages(self):
        active = threading.Event()
        release = threading.Event()

        def stall(*args):
            active.set()
            if not release.wait(5):
                raise TimeoutError

        with patch.object(Recorder, "_write", side_effect=stall):
            r = Recorder(self.path, replace(self.profile, queue_depth=1, max_image_bytes=8))
            try:
                invalid = sample()
                invalid.data.extend(b"too long")
                self.assertFalse(r.submit("image", "cam", invalid))
                invalid.angular_velocity.z = float("nan")
                self.assertFalse(r.submit("imu", "imu", invalid))
                self.assertTrue(r.submit("image", "cam", sample()))
                self.assertTrue(active.wait(5))
                self.assertTrue(r.submit("image", "cam", sample(11)))
                self.assertFalse(r.submit("image", "cam", sample(12)))
                self.assertEqual(r.stats()["dropped"], 1)
            finally:
                release.set()
                r.close()

    def test_priority_and_bounded_backpressure(self):
        active = threading.Event()
        release = threading.Event()
        seen = []

        def stall(db, batch):
            active.set()
            if not release.wait(5):
                raise TimeoutError
            seen.extend(row["modality"] for row in batch)

        with patch.object(Recorder, "_write", side_effect=stall):
            r = Recorder(self.path, replace(self.profile, queue_depth=4))
            try:
                r.submit("image", "cam", sample())
                self.assertTrue(active.wait(5))
                for kind, msg in [
                    ("imu", sample()),
                    ("image", sample()),
                    ("odometry", pose(10, 1)),
                    ("imu", sample(11)),
                ]:
                    self.assertTrue(r.submit(kind, kind, msg))
                self.assertFalse(r.submit("imu", "imu", sample(12), timeout_s=0.001))
                self.assertEqual(r.stats()["backpressure"], 1)
                self.assertEqual(r.stats()["dropped_imu"], 1)
                with self.assertRaises(ValueError):
                    r.submit("image", "cam", sample(), timeout_s=-1)
            finally:
                release.set()
                r.close()
        self.assertEqual(seen, ["image", "odometry", "image", "imu", "imu"])
        self.assertEqual(r.stats()["largest_batch"], 4)

    def test_worker_errors_propagate(self):
        with self.assertRaises(RuntimeError):
            Recorder(self.root / "absent" / "missing.db", self.profile)
        with patch.object(MemoryDB, "remember_many", side_effect=OSError("disk error")):
            r = Recorder(self.path, self.profile)
            r.submit("image", "camera", sample())
            with self.assertRaises(RuntimeError) as caught:
                r.close()
            self.assertIsInstance(caught.exception.__cause__, OSError)

    @unittest.skipUnless(find_spec("sqlcipher3"), "requires SQLCipher")
    def test_encrypted_jetson_profile(self):
        file = self.root / "key"
        file.write_bytes(secrets.token_bytes(32))
        file.chmod(0o600)
        key = read_key_file(file)
        r = Recorder(self.path, PROFILES["jetson"], key=key)
        r.submit("image", "camera", sample())
        r.close()
        self.assertNotIn(b"picture", self.path.read_bytes())
        with MemoryDB(self.path, key=key, read_only=True) as db:
            self.assertEqual(db.read_payload(1), b"picture")
        file.write_bytes(b"short")
        with self.assertRaises(ValueError):
            read_key_file(file)
        if os.name == "posix":
            file.chmod(0o644)
            with self.assertRaises(PermissionError):
                read_key_file(file)
