"""Thin ROS 2 wrapper. Install the RiemannDB SDK into the same Python first."""

from glob import glob

from setuptools import setup

setup(
    name="riemanndb_ros",
    version="1.5.0",
    packages=[],
    data_files=[
        ("share/ament_index/resource_index/packages", ["resource/riemanndb_ros"]),
        ("share/riemanndb_ros", ["package.xml"]),
        ("share/riemanndb_ros/config", glob("config/*.yaml")),
    ],
    install_requires=["setuptools"],
    entry_points={"console_scripts": ["recorder = riemanndb.ros2:main"]},
)
