"""ROS 2 recorder. Imports ROS only at startup so the base SDK stays standalone."""

from __future__ import annotations

import json
import queue
import threading
import time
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
        """Map an ordered stream directly, without the recorder's commit barrier."""
        row = self.decode(kind, topic, message)
        return self.associate(row, self.poses)

    def decode(self, kind, topic, message):
        """Copy the message before returning from the sensor callback."""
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
        return row

    def associate(self, row, poses):
        """Bind against a writer-owned pose history, leaving queued input untouched."""
        ns = row["metadata"]["stamp_ns"]
        if row["modality"] == "odometry":
            pose = (ns, row["frame"], row["position"])
            if any(p[0] == ns and p != pose for p in poses):
                raise ValueError("conflicting pose at identical timestamp")
            poses.append(pose)
            return row
        pose = max(
            (p for p in reversed(poses) if 0 <= ns - p[0] <= self.max_age_ns),
            key=lambda p: p[0],
            default=None,
        )
        if pose:
            return {
                **row,
                "frame": pose[1],
                "position": pose[2],
                "metadata": {**row["metadata"], "pose_stamp_ns": pose[0]},
            }
        return row


class Recorder:
    """Single producer and bounded writer. Flush all accepted items on clean shutdown."""

    def __init__(self, path, profile, *, key=None, robot="robot", max_pose_age_s=0.25):
        self.mapper = SensorMapper(robot, profile, max_pose_age_s)
        self._queue = queue.PriorityQueue(maxsize=profile.queue_depth)
        self._sequence = 0
        self._media_ready = threading.Condition()
        self._media_limit = profile.max_image_bytes * min(16, profile.queue_depth * 2)
        self._media_bytes = 0
        self._batch_target = min(4, profile.queue_depth)
        self._delay = 0.004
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

    def submit(self, kind, topic, message, *, timeout_s=0):
        """Wait up to timeout_s for admission. Accepted messages are never displaced."""
        timeout_s = finite(timeout_s, "timeout_s")
        if not 0 <= timeout_s <= 60:
            raise ValueError("timeout_s must be between 0 and 60")
        self.check()
        if self._closed.is_set():
            raise RuntimeError("recorder is closed")
        try:
            row = self.mapper.decode(kind, topic, message)
            # Limit priority reordering to one window to prevent starvation.
            seq = self._sequence
            priority = {"odometry": 0, "image": 1, "imu": 2}[kind]
            deadline = time.monotonic() + timeout_s
            size = len(row.get("payload", b""))
            with self._media_ready:
                if timeout_s and (
                    self._queue.full() or self._media_bytes + size > self._media_limit
                ):
                    self._counts["backpressure"] += 1
                if not self._media_ready.wait_for(
                    lambda: self._media_bytes + size <= self._media_limit, timeout_s
                ):
                    raise queue.Full
                self._media_bytes += size
            try:
                self._queue.put(
                    (seq // self._queue.maxsize, priority, seq, row),
                    timeout=max(0, deadline - time.monotonic()),
                )
            except queue.Full:
                with self._media_ready:
                    self._media_bytes -= size
                raise
            self._sequence += 1
        except queue.Full:
            self._counts["dropped"] += 1
            self._counts["dropped_" + kind] += 1
            return False
        except (ValueError, OverflowError, TypeError):
            self._counts["invalid"] += 1
            return False
        self._counts["accepted"] += 1
        return True

    def stats(self):
        self.check()
        return {
            **self._counts,
            "queued": self._queue.qsize(),
            "batch_target": self._batch_target,
            "pending_media_bytes": self._media_bytes,
        }

    def _write(self, db, batch):
        # A pose becomes visible to later batches only if its write commits.
        staged = self.mapper.poses.copy()
        try:
            mapped = [self.mapper.associate(row, staged) for row in batch]
        except ValueError:
            pass  # Isolate a conflicting timestamp in the ordered retry below.
        else:
            try:
                db.remember_many(mapped)
            except (CapacityError, EventConflictError, EventGoneError):
                pass
            else:
                self.mapper.poses = staged
                self._counts["processed"] += len(batch)
                return

        # Recompute each association from the last committed state on rollback.
        for row in batch:
            staged = self.mapper.poses.copy()
            try:
                mapped_row = self.mapper.associate(row, staged)
            except ValueError:
                self._counts["invalid"] += 1
                continue
            try:
                db.remember(**mapped_row)
            except (CapacityError, EventConflictError, EventGoneError):
                self._counts["rejected"] += 1
            else:
                self.mapper.poses = staged
                self._counts["processed"] += 1

    def _run(self, path, profile, key):
        try:
            with profile.open(path, key=key) as db:
                db.start_maintenance()
                self._ready.set()
                while not self._closed.is_set() or not self._queue.empty():
                    try:
                        batch = [self._queue.get(timeout=0.1)[-1]]
                    except queue.Empty:
                        continue
                    end = time.monotonic() + self._delay
                    while len(batch) < self._batch_target:
                        wait = 0 if self._closed.is_set() else max(0, end - time.monotonic())
                        try:
                            batch.append(self._queue.get(timeout=wait)[-1])
                        except queue.Empty:
                            break
                    started = time.monotonic()
                    try:
                        self._write(db, batch)
                    finally:
                        with self._media_ready:
                            self._media_bytes -= sum(
                                len(row.get("payload", b"")) for row in batch
                            )
                            self._media_ready.notify_all()
                    elapsed = time.monotonic() - started
                    self._counts["batches"] += 1
                    self._counts["largest_batch"] = max(
                        self._counts["largest_batch"], len(batch)
                    )
                    if self._queue.qsize() or len(batch) == self._batch_target:
                        self._batch_target = min(
                            profile.queue_depth, max(2, self._batch_target * 2)
                        )
                        self._delay = min(0.020, max(0.004, elapsed))
                    else:
                        self._batch_target = max(
                            min(2, profile.queue_depth), self._batch_target // 2
                        )
                        self._delay = max(0.002, self._delay / 2)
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

    timeout = param("submit_timeout_s", 0.0)

    def make_callback(kind, topic):
        def receive(message):
            recorder.submit(kind, topic, message, timeout_s=timeout)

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
