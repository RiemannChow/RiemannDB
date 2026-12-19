"""ROS 2 recorder. Imports ROS only at startup so the base SDK stays standalone."""

from __future__ import annotations

import json
import queue
import threading
from collections import Counter, deque
from pathlib import Path

from .device import DeviceProfile, profile_for, read_key_file
from .events import EventConflictError, EventGoneError
from .model import finite
from .retention import CapacityError

NANO = 1_000_000_000


def _xyz(point):
    return tuple(finite(v, "coordinate") for v in (point.x, point.y, point.z))


def _stamp_ns(message):
    stamp = message.header.stamp
    if (
        type(stamp.sec) is not int
        or type(stamp.nanosec) is not int
        or not 0 <= stamp.nanosec < NANO
    ):
        raise ValueError("invalid sensor timestamp")
    return stamp.sec * NANO + stamp.nanosec


class SensorMapper:
    """Map one robot's sensor stream. Only past poses in the same time window qualify."""

    def __init__(self, robot: str, profile: DeviceProfile, max_pose_age_s: float = 0.25):
        if not robot.strip() or "\x00" in robot:
            raise ValueError("invalid robot ID")
        self.robot = robot
        self.max_bytes = profile.max_image_bytes
        self.max_age_ns = int(finite(max_pose_age_s, "max_pose_age_s") * NANO)
        if self.max_age_ns < 0:
            raise ValueError("negative pose lifetime")
        self.poses = deque(maxlen=128)

    def map(self, kind, topic, message):
        ns = _stamp_ns(message)
        sensor_frame = message.header.frame_id
        meta = {
            "robot": self.robot,
            "topic": topic,
            "stamp_ns": ns,
            "sensor_frame": sensor_frame,
        }
        row = {
            "source": json.dumps([self.robot, kind, topic], separators=(",", ":")),
            "event_id": str(ns),
            "observed_at": ns / NANO,
            "metadata": meta,
            "modality": kind,
        }
        if kind == "odometry":
            if not sensor_frame.strip() or "\x00" in sensor_frame:
                raise ValueError("odometry requires a reference frame")
            position = _xyz(message.pose.pose.position)
            if max(map(abs, position)) > 1e30:
                raise ValueError("position outside R-tree range")
            meta["child_frame"] = message.child_frame_id
            if any(p[0] == ns and p[1:] != (sensor_frame, position) for p in self.poses):
                raise ValueError("conflicting pose at identical timestamp")
            self.poses.append((ns, sensor_frame, position))
            row.update(text="Robot odometry", frame=sensor_frame, position=position)
            return row
        if kind == "image":
            if not 0 < len(message.data) <= self.max_bytes:
                raise ValueError("empty or oversized image")
            meta["format"] = message.format
            row.update(text="Camera frame", payload=bytes(message.data))
        elif kind == "imu":
            meta.update(
                linear_acceleration=_xyz(message.linear_acceleration),
                angular_velocity=_xyz(message.angular_velocity),
            )
            row["text"] = "Inertial measurement"
        else:
            raise ValueError("unsupported sensor kind")
        pose = max(
            (p for p in reversed(self.poses) if 0 <= ns - p[0] <= self.max_age_ns),
            key=lambda p: p[0],
            default=None,
        )
        if pose:
            row.update(frame=pose[1], position=pose[2])
            meta["pose_stamp_ns"] = pose[0]
        return row


class Recorder:
    """Single producer and bounded writer. Flush all accepted items on clean shutdown."""

    def __init__(self, path, profile, *, key=None, robot="robot", max_pose_age_s=0.25):
        self.mapper = SensorMapper(robot, profile, max_pose_age_s)
        self._queue = queue.Queue(maxsize=profile.queue_depth)
        self._closed = threading.Event()
        self._ready = threading.Event()
        self._failure = None
        self._counts = Counter(accepted=0, processed=0, dropped=0, invalid=0, rejected=0)
        self._thread = threading.Thread(
            target=self._run, args=(path, profile, key), name="riemanndb-writer", daemon=True
        )
        self._thread.start()
        self._ready.wait()
        self.check()

    def check(self):
        if self._failure:
            raise RuntimeError("sensor writer failed") from self._failure

    def submit(self, kind, topic, message):
        self.check()
        if self._closed.is_set():
            raise RuntimeError("recorder is closed")
        if self._queue.full():
            self._counts["dropped"] += 1
            return False
        try:
            row = self.mapper.map(kind, topic, message)
            self._queue.put_nowait(row)
        except queue.Full:
            self._counts["dropped"] += 1
            return False
        except (ValueError, OverflowError, TypeError):
            self._counts["invalid"] += 1
            return False
        self._counts["accepted"] += 1
        return True

    def stats(self):
        self.check()
        return {**self._counts, "queued": self._queue.qsize()}

    def _write(self, db, batch):
        try:
            db.remember_many(batch)
            self._counts["processed"] += len(batch)
        except (CapacityError, EventConflictError, EventGoneError):
            # Batch rollback leaves all event IDs retryable. Isolate a single
            # stale/reused timestamp or budget rejection from healthy frames.
            for row in batch:
                try:
                    db.remember(**row)
                    self._counts["processed"] += 1
                except (CapacityError, EventConflictError, EventGoneError):
                    self._counts["rejected"] += 1

    def _run(self, path, profile, key):
        try:
            with profile.open(path, key=key) as db:
                db.start_maintenance()
                self._ready.set()
                while not self._closed.is_set() or not self._queue.empty():
                    try:
                        batch = [self._queue.get(timeout=0.1)]
                    except queue.Empty:
                        continue
                    while len(batch) < min(8, profile.queue_depth):
                        try:
                            batch.append(self._queue.get_nowait())
                        except queue.Empty:
                            break
                    self._write(db, batch)
        except Exception as exc:  # noqa: BLE001 - surface storage failure to the executor
            self._failure = exc
        finally:
            self._ready.set()

    def close(self):
        self._closed.set()
        self._thread.join()
        self.check()


def configure(node):
    from nav_msgs.msg import Odometry
    from rcl_interfaces.msg import ParameterDescriptor
    from rclpy.qos import qos_profile_sensor_data
    from sensor_msgs.msg import CompressedImage, Imu

    def param(name, default):
        return node.declare_parameter(name, default, ParameterDescriptor(read_only=True)).value

    path = Path(param("database", "robot.db")).expanduser()
    key_file = param("key_file", "")
    profile = profile_for(param("profile", "auto"))
    recorder = Recorder(
        path,
        profile,
        key=read_key_file(Path(key_file).expanduser()) if key_file else None,
        robot=param("robot_id", "robot"),
        max_pose_age_s=param("max_pose_age_s", 0.25),
    )

    def make_callback(kind, topic):
        def receive(message):
            recorder.submit(kind, topic, message)

        return receive

    try:
        for kind, cls, default in (
            ("odometry", Odometry, "/odom"),
            ("image", CompressedImage, "/camera/image/compressed"),
            ("imu", Imu, "/imu/data"),
        ):
            topic = param(kind + "_topic", default)
            if topic:
                resolved = node.resolve_topic_name(topic)

                node.create_subscription(
                    cls, topic, make_callback(kind, resolved), qos_profile_sensor_data
                )

        def report():
            node.get_logger().info(json.dumps(recorder.stats()))

        node.create_timer(5.0, report)
        node.get_logger().info(f"Recording locally with {profile.name} limits")
    except BaseException:
        recorder.close()
        raise
    return recorder


def main(args=None):
    try:
        import rclpy
        from rclpy.executors import ExternalShutdownException
    except ImportError as exc:
        raise SystemExit(
            "Source a ROS 2 installation with rclpy before starting the recorder"
        ) from exc
    rclpy.init(args=args)
    node = rclpy.create_node("riemanndb_recorder")
    try:
        recorder = configure(node)
        try:
            rclpy.spin(node)
        except (KeyboardInterrupt, ExternalShutdownException):
            pass
        finally:
            recorder.close()
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
