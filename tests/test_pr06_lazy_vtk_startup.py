"""PR-06 (#93) startup tests: lazy VTK lifecycle and selective vtkmodules imports."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest


ROOT = Path(__file__).resolve().parents[1]
VIEWPORT_PATH = ROOT / "src" / "caelab_prep" / "ui" / "viewport.py"


def test_viewport_does_not_import_monolithic_vtk():
    tree = ast.parse(VIEWPORT_PATH.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name != "vtk", "viewport.py must use selective vtkmodules.* instead of `import vtk`"
        elif isinstance(node, ast.ImportFrom):
            assert node.module != "vtk", "viewport.py must use selective vtkmodules.* instead of `from vtk import ...`"


def test_empty_mainwindow_startup_defers_vtkmodules_until_nonempty_mesh():
    if importlib.util.find_spec("vtkmodules") is None:
        return
    if sys.platform == "linux" and not os.environ.get("DISPLAY"):
        return

    script = """
import json, os, sys
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from caelab_prep.application import PrepSession
from caelab_prep.ui.main_window import MainWindow

app = QApplication([])
session = PrepSession()
session.new_document("Empty startup", {"mass": "Mg", "length": "mm", "time": "s"})
win = MainWindow(session)
win._allow_close = True
win.show()
app.processEvents()

before_mods = sorted(m for m in sys.modules if m == "vtk" or m.startswith("vtkmodules"))
before_ready = bool(win.viewport._vtk_ready) if win.viewport is not None else False

if win.viewport is not None:
    win.viewport.set_mesh({
        "document_id": "d1",
        "document_epoch": "e1",
        "revision": 0,
        "projection_revision": 1,
        "resource_revisions": {"r1": 0},
        "node_ids": [1, 2, 3, 4],
        "node_resources": {1: ["r1"], 2: ["r1"], 3: ["r1"], 4: ["r1"]},
        "points": [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (0.0, 1.0, 0.0)],
        "cells": [{"id": 1, "type": "quad", "nodes": [1, 2, 3, 4], "part_id": 1, "resource_id": "r1"}],
    }, reset_camera=False)

after_ready = bool(win.viewport._vtk_ready) if win.viewport is not None else False
has_full_vtk = "vtk" in sys.modules
has_core = "vtkmodules.vtkCommonCore" in sys.modules
win.close()
print(json.dumps({
    "before_mods": before_mods,
    "before_ready": before_ready,
    "after_ready": after_ready,
    "has_full_vtk": has_full_vtk,
    "has_core": has_core,
}))
"""
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONPATH": str(ROOT / "src")}
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert payload["before_mods"] == []
    assert payload["before_ready"] is False
    assert payload["after_ready"] is True
    assert payload["has_full_vtk"] is False
    assert payload["has_core"] is True
