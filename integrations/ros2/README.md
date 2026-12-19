# ROS 2 sensor recorder

**English** · [简体中文](README.zh-CN.md)

Run from the checkout with rclpy, nav_msgs, sensor_msgs, colcon and ament_python installed. The example uses Jazzy. Substitute humble in the first line for a Humble environment.

These steps check the installed package registration and local DDS delivery using two nodes, three synthetic message types and a temporary database. No sensors are required.

```bash
source /opt/ros/jazzy/setup.bash
export PYTHONPATH="$PWD:$PYTHONPATH"
colcon build --base-paths integrations/ros2/riemanndb_ros --packages-select riemanndb_ros
source install/setup.bash
ros2 pkg executables riemanndb_ros
ROS_LOCALHOST_ONLY=1 ROS_DOMAIN_ID=71 python3 integrations/ros2/smoke.py
```

Confirm permission to record on the device and choose the appropriate board YAML. This example writes a plaintext database.

```bash
ros2 run riemanndb_ros recorder --ros-args \
  --params-file integrations/ros2/riemanndb_ros/config/jetson.yaml \
  -p database:=robot.db -p robot_id:=rover
```

| ROS 2 | Topic | Parameter |
| --- | --- | --- |
| nav_msgs/msg/Odometry | `/odom` | `odometry_topic` |
| sensor_msgs/msg/CompressedImage | `/camera/image/compressed` | `image_topic` |
| sensor_msgs/msg/Imu | `/imu/data` | `imu_topic` |

Adapt `config/jetson.yaml` or `config/raspberry-pi.yaml` before recording. For encryption, install `.[encryption]` into the interpreter used by the node and append `-p key_file:=/run/secrets/robot.key`. The file must be owner-only with exactly 32 raw random bytes. Protect ROS communications separately.

Run `python3 -m riemanndb.device --directory . --profile jetson --require-board` for Jetson, substituting `raspberry-pi` on a Pi. Save the JSON as your acceptance record. ARM64 CI tests architecture compatibility. Check real topics, clock synchronization, sustained load, temperature and storage endurance on the target board.

[Parameters and budgets](https://riemannchow.github.io/RiemannDB/#hardware)
