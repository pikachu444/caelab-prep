import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from caelab_prep.ui.main_window import MainWindow
from test_node_morph import opened_grid, points

pytestmark = pytest.mark.usefixtures("qt_widgets")


def test_qt_morph_controls_preview_apply_undo_and_invalidation(tmp_path, qt_widgets):
    session = opened_grid(tmp_path)
    window = MainWindow(session, enable_viewport=False)
    window.show()
    window.node_move_action.trigger()
    QApplication.processEvents()
    dialog = window.node_move_dialog
    mesh = next(resource for resource in session._deck_resources() if resource.id != session._root_id)
    dialog.resource.setCurrentIndex(dialog.resource.findData(mesh.id))
    dialog.identifiers.setText("221 222")
    dialog.add_button.click()
    dialog.morph_group.setChecked(True)
    assert not dialog.table.cellWidget(0, 2).isEnabled()
    assert dialog.morph_rings.isEnabled() and not dialog.morph_radius.isEnabled()
    dialog.displacement[2].setText("1")
    baseline = points(session)
    revision = session.document.revision
    dialog.preview_button.click()
    assert dialog._plan is not None, dialog.status.text()
    assert len(dialog._plan["nodes"]) > 50
    assert "Coordinates in mm" in dialog.preview.toPlainText()
    assert "Minimum projected quad Jacobian" in dialog.preview.toPlainText()
    assert session.document.revision == revision and points(session) == baseline
    dialog.morph_measure.setCurrentIndex(dialog.morph_measure.findData("distance"))
    assert dialog._plan is None and not dialog.apply_button.isEnabled()
    assert not dialog.morph_rings.isEnabled() and dialog.morph_radius.isEnabled()
    dialog.morph_radius.setText("25")
    dialog.morph_shape.setCurrentIndex(dialog.morph_shape.findData("cone"))
    dialog.preview_button.click()
    assert dialog._plan is not None, dialog.status.text()
    assert dialog._plan["morph"]["measured_by"] == "distance" and dialog._plan["morph"]["radius"] == 25
    assert len(dialog._plan["nodes"]) < 30
    dialog.apply_button.click()
    QApplication.processEvents()
    assert session.document.revision == revision + 1 and points(session)[221][2] == 1
    assert dialog.table.cellWidget(0, 4).numeric_value() == 1
    assert dialog.table.cellWidget(1, 4).numeric_value() == 1
    # Escape on a later draft returns to the applied coordinate.
    applied = dialog.table.cellWidget(0, 4)
    applied.setText("2")
    applied.revert()
    assert applied.numeric_value() == 1
    window.undo_action.trigger()
    QApplication.processEvents()
    assert points(session) == baseline
    assert dialog._plan is None and not dialog.apply_button.isEnabled()
    dialog.close_button.click()


def test_qt_morph_cancel_and_fixed_boundary_failure_do_not_edit(tmp_path, qt_widgets):
    session = opened_grid(tmp_path)
    window = MainWindow(session, enable_viewport=False)
    dialog = window.open_node_move()
    mesh = next(resource for resource in session._deck_resources() if resource.id != session._root_id)
    dialog.resource.setCurrentIndex(dialog.resource.findData(mesh.id))
    dialog.identifiers.setText("226")
    dialog.add_button.click()
    dialog.morph_group.setChecked(True)
    dialog.displacement[2].setText("1")
    baseline = session.document.tokens()
    dialog.preview_button.click()
    assert dialog._plan is None and "shared" in dialog.status.text()
    assert not dialog.apply_button.isEnabled() and session.document.tokens() == baseline
    dialog.clear_button.click()
    dialog.identifiers.setText("221")
    dialog.add_button.click()
    dialog.preview_button.click()
    assert dialog._plan is not None, dialog.status.text()
    dialog.close_button.click()
    assert session.document.tokens() == baseline and session._node_move_plan is None
