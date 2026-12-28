"""Build a searchable reference without loading optional model packages."""

import argparse
import inspect
import sys
import tomllib
from contextlib import redirect_stdout
from html import escape
from importlib import import_module
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import riemanndb as sdk


def entry(name, obj):
    try:
        signature = str(inspect.signature(obj)) if callable(obj) else ""
    except ValueError:
        signature = ""
    doc = inspect.getdoc(obj) or ""
    return f'<details id="{name}"><summary>{name}</summary><pre>{escape(name + signature)}</pre><p>{escape(doc)}</p></details>'


def build():
    entries = []
    for name in sorted(sdk.__all__):
        obj = getattr(sdk, name)
        if not inspect.isclass(obj):
            entries.append(f"<p>{name} = {obj}</p>")
            continue
        entries.append(entry(name, obj))
        for key, value in inspect.getmembers(obj):
            if not key.startswith("_") and (
                inspect.ismethod(value)
                or inspect.isfunction(value)
                or isinstance(value, property)
            ):
                entries.append(entry(name + "." + key, value))
    for name, obj in inspect.getmembers(import_module("riemanndb.connectors")):
        if getattr(obj, "__module__", None) == "riemanndb.connectors" and not name.startswith(
            "_"
        ):
            entries.append(entry("connectors." + name, obj))
    entries.append('<h2 id="cli">CLI</h2>')
    scripts = tomllib.loads(Path("pyproject.toml").read_text())["project"]["scripts"]
    for name, spec in scripts.items():
        module = import_module(spec.split(":")[0])
        if name == "riemanndb-ros2":
            text = (
                "riemanndb-ros2 --ros-args -p database:=robot.db -p robot_id:=robot\n"
                + inspect.getsource(module.configure)
            )
        elif name == "riemanndb-admin":
            parser = module._parser()
            text = parser.format_help()
            for action in parser._actions:
                if isinstance(action, argparse._SubParsersAction):
                    text += "".join("\n" + sub.format_help() for sub in action.choices.values())
        else:
            out = StringIO()
            with patch.object(sys, "argv", [name, "--help"]), redirect_stdout(out):
                try:
                    module.main()
                except SystemExit as e:
                    if e.code:
                        raise
            text = out.getvalue()
        entries.append(f"<details><summary>{name}</summary><pre>{escape(text)}</pre></details>")
    for zh in (False, True):
        folder = Path("docs/zh" if zh else "docs")
        title = "API 与命令行参考" if zh else "API and command reference"
        tip = (
            "搜索方法名或命令。展开查看原始英文签名、参数与帮助。查询默认强化记忆，检查时传入 reinforce=False。"
            if zh
            else "Filter by method or command. Expand to inspect arguments and help. Pass reinforce=False when inspecting memories."
        )
        html = f"""<!doctype html><html lang="{"zh-CN" if zh else "en"}">
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · RiemannDB</title><link rel="stylesheet" href="{"../" if zh else ""}style.css">
<style>main{{padding:3rem 0}}pre{{white-space:pre-wrap;background:#eff0e9}}summary{{cursor:pointer;font-family:monospace}}input{{padding:12px;width:100%}}</style>
<main class="wrap"><a href="index.html">← RiemannDB</a> · <a href="#cli">CLI</a>
<h2>{title}</h2><p>{tip}</p><input type="search" aria-label="{title}" placeholder="MemoryDB.search">
{chr(10).join(entries)}</main>
<script>document.querySelector('input').oninput=e=>document.querySelectorAll('details').forEach(d=>d.hidden=!d.querySelector('summary').textContent.toLowerCase().includes(e.target.value.toLowerCase()))</script></html>"""
        (folder / "reference.html").write_text(html)


if __name__ == "__main__":
    build()
