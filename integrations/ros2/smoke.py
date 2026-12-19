"""Exercise ROS 2 serialization, discovery, delivery and persisted spatial recall."""

import tempfile
import time
from pathlib import Path

import rclpy
from nav_msgs.msg import Odometry
from rclpy.parameter import Parameter
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import CompressedImage, Imu

from riemanndb import MemoryDB
from riemanndb.ros2 import configure


def run(root):
    path = root / "bridge.db"
    receiver = rclpy.create_node(
        "riemanndb_recorder", parameter_overrides=[Parameter("database", value=str(path))]
    )
    sender = rclpy.create_node("fixture_publisher")
    recorder = configure(receiver)

    def publish(topic, msg, kind):
        publisher = sender.create_publisher(type(msg), topic, qos_profile_sensor_data)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if publisher.get_subscription_count():
                publisher.publish(msg)
            rclpy.spin_once(receiver, timeout_sec=0.1)
            recorder.check()
            with MemoryDB(path, read_only=True) as reader:
                if reader.search(modality=kind):
                    return
        raise AssertionError(f"message delivery timeout on {topic}")

    try:
        odom = Odometry()
        odom.header.frame_id = "odom"
        odom.child_frame_id = "base_link"
        odom.header.stamp.sec = 100
        odom.pose.pose.position.x = 3.0
        publish("/odom", odom, "odometry")
        image = CompressedImage()
        image.header.frame_id = "optical"
        image.header.stamp.sec = 100
        image.header.stamp.nanosec = 100_000_000
        image.format = "jpeg"
        image.data = [255, 216, 255, 217]
        publish("/camera/image/compressed", image, "image")
        imu = Imu()
        imu.header.frame_id = "imu"
        imu.header.stamp.sec = 101
        imu.linear_acceleration.z = 9.81
        publish("/imu/data", imu, "imu")
        # Drain any outstanding samples before closing the storage worker.
        for _ in range(5):
            rclpy.spin_once(receiver, timeout_sec=0.1)
    finally:
        recorder.close()
        sender.destroy_node()
        receiver.destroy_node()
    with MemoryDB(path, read_only=True) as db:
        assert db.stats()["records"] == 3
        frame = db.search(
            modality="image", near=(3, 0, 0), radius=0, frame="odom", since=100, until=100.2
        )[0]
        assert db.read_payload(frame.id) == bytes(image.data)
        assert frame.metadata["stamp_ns"] == 100100000000
        hit = db.search(modality="imu")[0]
        assert hit.position is None and hit.metadata["linear_acceleration"][2] == 9.81
        print("PASS", db.health_check(), recorder.stats())


if __name__ == "__main__":
    rclpy.init()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(tmp))
    finally:
        rclpy.shutdown()
