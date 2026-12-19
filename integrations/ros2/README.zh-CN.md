# ROS 2 传感器录制

[English](README.md) · **简体中文**

在仓库根目录执行。使用已安装 rclpy、nav_msgs、sensor_msgs、colcon 和 ament_python 的 ROS 2 环境。以下示例使用 Jazzy，Humble 可替换第一行的发行版名称。

以下步骤验证包注册和本机 DDS 消息传递。测试使用两个节点、三种模拟消息和临时文件，不要求连接传感器。

```bash
source /opt/ros/jazzy/setup.bash
export PYTHONPATH="$PWD:$PYTHONPATH"
colcon build --base-paths integrations/ros2/riemanndb_ros --packages-select riemanndb_ros
source install/setup.bash
ros2 pkg executables riemanndb_ros
ROS_LOCALHOST_ONLY=1 ROS_DOMAIN_ID=71 python3 integrations/ros2/smoke.py
```

在真实设备上先确认录制权限，并按实际板型选择对应的 YAML。以下命令使用明文文件。

```bash
ros2 run riemanndb_ros recorder --ros-args \
  --params-file integrations/ros2/riemanndb_ros/config/jetson.yaml \
  -p database:=robot.db -p robot_id:=rover
```

| ROS 2 | 话题 | 参数 |
| --- | --- | --- |
| nav_msgs/msg/Odometry | `/odom` | `odometry_topic` |
| sensor_msgs/msg/CompressedImage | `/camera/image/compressed` | `image_topic` |
| sensor_msgs/msg/Imu | `/imu/data` | `imu_topic` |

录制前根据实际环境修改 `config/jetson.yaml` 或 `config/raspberry-pi.yaml`。若要加密，请在录制节点使用的解释器中安装 `.[encryption]`，再为节点添加 `-p key_file:=/run/secrets/robot.key`。文件只能由所属用户访问，含 32 字节原始随机密钥。ROS 通信需独立保护。

运行 `python3 -m riemanndb.device --directory . --profile jetson --require-board` 验证 Jetson，树莓派改用 `raspberry-pi`。保留 JSON 输出作为验收记录。CI 中的 ARM64 主机仅验证架构兼容性。板端还需单独检查真实话题、时钟、持续负载、温度和存储寿命。

[参数与容量说明](https://riemannchow.github.io/RiemannDB/zh/#hardware)
