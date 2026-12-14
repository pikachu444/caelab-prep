"""PR-05 (#92) UX tests: non-truncated model tree names and high-contrast selection highlight."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QApplication

from caelab_prep.application import PrepSession
from caelab_prep.ui.main_window import MainWindow
from caelab_prep.ui.viewport import MeshViewport, _selection_highlight_rgb


pytestmark = pytest.mark.usefixtures("qt_widgets")


def _cleanup(widget) -> None:
    widget.close()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def _node_line(nid: int, x: float, y: float, z: float) -> str:
    return f"{nid:10d}{x:20.12g}{y:20.12g}{z:20.12g}\n"


def _brick_line(eid: int, nids: tuple[int, ...]) -> str:
    return "".join(f"{v:10d}" for v in (eid, *nids)) + "\n"


def _write_crashbox_rad(path: Path) -> Path:
    parts = [
        (1, "Crashbox Left", 0.0),
        (2, "Crashbox Right", 60.0),
        (3, "Impactor Rigid Wall", 120.0),
    ]
    nodes_lines = []
    brick_blocks = []
    for pid, title, x0 in parts:
        base = pid * 100
        dx = 20.0
        coords = [
            (x0, 0.0, 0.0),
            (x0 + dx, 0.0, 0.0),
            (x0 + dx, dx, 0.0),
            (x0, dx, 0.0),
            (x0, 0.0, dx),
            (x0 + dx, 0.0, dx),
            (x0 + dx, dx, dx),
            (x0, dx, dx),
        ]
        for off, (x, y, z) in enumerate(coords, start=1):
            nodes_lines.append(_node_line(base + off, x, y, z))
        nids = tuple(base + off for off in range(1, 9))
        brick_blocks.append(f"/PART/{pid}\n{title}\n         1         1         0\n/BRICK/{pid}\n{_brick_line(pid, nids)}")

    text = (
        "#RADIOSS STARTER\n"
        "/BEGIN\n"
        "Crashbox Multi-Part Assembly\n"
        "      2021         0\n"
        "                  Mg                  mm                   s\n"
        "                  Mg                  mm                   s\n"
        "/MAT/LAW1/1\n"
        "DP600 Steel\n"
        "               7.85e-9\n"
        "              210000.0                 0.3\n"
        "/PROP/SOLID/1\n"
        "Solid Brick\n"
        "         0         0         0         0         0\n"
        "/NODE\n"
        + "".join(nodes_lines)
        + "".join(brick_blocks)
        + "/END\n"
    )
    path.write_text(text, encoding="utf-8")
    return path


def test_crashbox_tree_names_not_truncated_at_fhd_and_tooltips_helpful(tmp_path):
    can_use_vtk = importlib.util.find_spec("vtkmodules") is not None and not (
        sys.platform == "linux" and not os.environ.get("DISPLAY")
    )
    rad_path = _write_crashbox_rad(tmp_path / "crashbox_0000.rad")
    session = PrepSession()
    session.open_rad(str(rad_path))
    window = MainWindow(session, enable_viewport=can_use_vtk, presentation="beidprep")
    window._allow_close = True
    try:
        window.resize(1920, 1080)
        window.show()
        QApplication.processEvents()

        assert window.model_dock.width() >= 250
        tree = window.model_tree
        name_col_w = tree.columnWidth(0)
        assert name_col_w >= 170

        metrics = QFontMetrics(tree.font())
        model = tree.model()
        found_labels = {}
        for row in range(model.rowCount()):
            group = model.item(row, 0)
            for child_row in range(group.rowCount()):
                item0 = group.child(child_row, 0)
                item1 = group.child(child_row, 1)
                text = item0.text()
                found_labels[text] = (item0.toolTip(), item1.toolTip())

        for target in ("Crashbox Left", "Crashbox Right", "Impactor Rigid Wall"):
            assert target in found_labels
            rendered = metrics.elidedText(target, Qt.TextElideMode.ElideRight, max(20, name_col_w - 36))
            assert "..." not in rendered and "\u2026" not in rendered
            tip0, tip1 = found_labels[target]
            assert target in tip0 and tip0 == tip1
    finally:
        _cleanup(window)


def test_selection_highlight_contrast_avoids_orange_and_adapts_to_theme():
    light_rgb = _selection_highlight_rgb("light")
    dark_rgb = _selection_highlight_rgb("dark")
    # Distinct from legacy orange (0.95, 0.52, 0.12) and Part 3 brown (197/255, 159/255, 112/255)
    assert light_rgb != dark_rgb
    assert sum(abs(a - b) for a, b in zip(light_rgb, (0.95, 0.52, 0.12))) > 0.5
    assert sum(abs(a - b) for a, b in zip(light_rgb, (197 / 255.0, 159 / 255.0, 112 / 255.0))) > 0.6

    if sys.platform == "linux" and not os.environ.get("DISPLAY"):
        return
    if importlib.util.find_spec("vtkmodules") is None:
        return

    vp = MeshViewport()
    try:
        proj = {
            "document_id": "d1",
            "document_epoch": "e1",
            "revision": 0,
            "projection_revision": 1,
            "resource_revisions": {"r1": 0},
            "node_ids": [1, 2, 3, 4],
            "node_resources": {1: ["r1"], 2: ["r1"], 3: ["r1"], 4: ["r1"]},
            "points": [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (0.0, 1.0, 0.0)],
            "cells": [{"id": 10, "type": "quad", "nodes": [1, 2, 3, 4], "part_id": 3, "resource_id": "r1"}],
        }
        vp.set_mesh(proj, reset_camera=False)
        vp.set_selection({
            "document_id": "d1",
            "document_epoch": "e1",
            "revision": 0,
            "projection_revision": 1,
            "kind": "element",
            "ids": [10],
            "refs": [{"resource_id": "r1", "entity_kind": "element", "local_id": 10}],
        })
        assert vp._highlight.GetProperty().GetColor() == pytest.approx(light_rgb)
        assert vp._highlight.GetProperty().GetLineWidth() >= 2.0
        vp.set_theme_mode("dark")
        assert vp._highlight.GetProperty().GetColor() == pytest.approx(dark_rgb)
    finally:
        vp.shutdown()
        _cleanup(vp)
