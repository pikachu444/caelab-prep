"""Compact non-modal 3D viewport microdialog for streamlined CAD meshing workflow."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .design import build_stylesheet, tokens_for_theme
from .widgets.numeric import NumericEdit


class _ViewportOverlayPositioner(QObject):
    """Keep MeshMicroPanel anchored at the top-right inside viewport_frame."""

    def __init__(self, frame: QWidget, panel: QWidget, anchor_widget: QWidget | None = None):
        super().__init__(panel)
        self._frame = frame
        self._panel = panel
        self._anchor = anchor_widget
        frame.installEventFilter(self)

    def reposition(self) -> None:
        if self._frame is None or self._panel is None:
            return
        margin = 10
        top_offset = 64
        if self._anchor is not None and self._anchor.isVisible():
            top_offset = max(top_offset, self._anchor.geometry().bottom() + 8)
        avail_w = max(240, self._frame.width() - 2 * margin)
        target_w = min(304, avail_w)
        self._panel.setFixedWidth(target_w)
        hint_h = self._panel.sizeHint().height()
        max_h = max(180, self._frame.height() - top_offset - margin)
        target_h = min(max(210, hint_h), max_h)
        x = max(margin, self._frame.width() - target_w - margin)
        self._panel.setGeometry(x, top_offset, target_w, target_h)
        self._panel.raise_()

    def eventFilter(self, watched, event):
        if watched is self._frame and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            if self._panel.isVisible():
                self.reposition()
        return False


class MeshMicroPanel(QFrame):
    """Floating non-modal 3D overlay panel controlling core meshing parameters."""

    openParametersRequested = Signal()
    openFullPanelRequested = Signal()
    openQualityRepairRequested = Signal()

    def __init__(
        self,
        host,
        *,
        candidate_panel,
        controls_panel=None,
        language: str | None = None,
        theme_mode: str | None = None,
        parent: QWidget | None = None,
        anchor_widget: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("meshMicroPanel")
        self._host = host
        self._candidate_panel = candidate_panel
        self._controls_panel = controls_panel
        self.ui_language = "ko" if str(language or getattr(host, "ui_language", "en")).strip().lower() == "ko" else "en"
        self.theme_mode = "dark" if str(theme_mode or getattr(host, "theme_mode", "dark")).strip().lower() == "dark" else "light"
        self._syncing = False

        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setFixedWidth(304)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum)

        tokens = tokens_for_theme(self.theme_mode)
        gap = tokens["space_xs"]

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 8)
        root.setSpacing(5)

        # Header strip
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(4)
        self.title_label = QLabel(self)
        self.title_label.setObjectName("groupTitle")
        self.full_panel_button = QToolButton(self)
        self.full_panel_button.setObjectName("microHeaderButton")
        self.full_panel_button.setAutoRaise(True)
        self.close_button = QToolButton(self)
        self.close_button.setObjectName("microCloseButton")
        self.close_button.setText("×")
        self.close_button.setFixedSize(20, 20)
        self.close_button.setAutoRaise(True)
        header.addWidget(self.title_label, 1)
        header.addWidget(self.full_panel_button)
        header.addWidget(self.close_button)
        root.addLayout(header)

        # CAD path row
        cad_row = QHBoxLayout()
        cad_row.setContentsMargins(0, 0, 0, 0)
        cad_row.setSpacing(gap)
        self.cad_path_edit = QLineEdit(self)
        self.cad_path_edit.setMinimumHeight(tokens["control_min_height"])
        self.browse_button = QPushButton(self)
        self.browse_button.setMinimumHeight(tokens["control_min_height"])
        cad_row.addWidget(self.cad_path_edit, 1)
        cad_row.addWidget(self.browse_button)
        root.addLayout(cad_row)

        # Strategy & dimension row
        strat_row = QHBoxLayout()
        strat_row.setContentsMargins(0, 0, 0, 0)
        strat_row.setSpacing(gap)
        self.dimension_combo = QComboBox(self)
        self.dimension_combo.addItem("", 3)
        self.dimension_combo.addItem("", 2)
        self.strategy_combo = QComboBox(self)
        strat_row.addWidget(self.dimension_combo, 2)
        strat_row.addWidget(self.strategy_combo, 3)
        root.addLayout(strat_row)

        # Size h/D & order row
        size_row = QHBoxLayout()
        size_row.setContentsMargins(0, 0, 0, 0)
        size_row.setSpacing(gap)
        self.size_label = QLabel(self)
        self.size_label.setObjectName("propertySubtitle")
        self.h_rel_edit = NumericEdit("0.08", minimum=0, parent=self)
        self.h_rel_edit.setMinimumWidth(58)
        self.order_combo = QComboBox(self)
        self.order_combo.addItem("", 1)
        self.order_combo.addItem("", 2)
        size_row.addWidget(self.size_label)
        size_row.addWidget(self.h_rel_edit, 1)
        size_row.addWidget(self.order_combo, 2)
        root.addLayout(size_row)

        # Local rule summary chip + "상세 옵션…" button
        rules_row = QHBoxLayout()
        rules_row.setContentsMargins(0, 0, 0, 0)
        rules_row.setSpacing(gap)
        self.rules_chip = QLabel(self)
        self.rules_chip.setObjectName("propertySubtitle")
        self.rules_chip.setWordWrap(True)
        self.params_button = QPushButton(self)
        self.params_button.setObjectName("microParamsButton")
        rules_row.addWidget(self.rules_chip, 1)
        rules_row.addWidget(self.params_button)
        root.addLayout(rules_row)

        # Action row: Generate + Adopt
        action_row = QHBoxLayout()
        action_row.setContentsMargins(0, 2, 0, 0)
        action_row.setSpacing(gap)
        self.generate_button = QPushButton(self)
        self.generate_button.setObjectName("primaryAction")
        self.adopt_button = QPushButton(self)
        self.adopt_button.setEnabled(False)
        action_row.addWidget(self.generate_button, 3)
        action_row.addWidget(self.adopt_button, 2)
        root.addLayout(action_row)

        # Progress bar (shown only during active meshing)
        self.progress_bar = QProgressBar(self)
        self.progress_bar.setRange(0, 6)
        self.progress_bar.setValue(0)
        self.progress_bar.setFixedHeight(10)
        self.progress_bar.hide()
        root.addWidget(self.progress_bar)

        # Compact feedback row + quick quality jump
        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 0, 0)
        foot.setSpacing(4)
        self.status_label = QLabel(self)
        self.status_label.setObjectName("propertySubtitle")
        self.status_label.setWordWrap(True)
        self.repair_button = QToolButton(self)
        self.repair_button.setAutoRaise(True)
        foot.addWidget(self.status_label, 1)
        foot.addWidget(self.repair_button)
        root.addLayout(foot)

        self._positioner = (
            _ViewportOverlayPositioner(parent, self, anchor_widget=anchor_widget)
            if parent is not None
            else None
        )

        # Wire interactions
        self.close_button.clicked.connect(self.hide)
        self.params_button.clicked.connect(self._open_params)
        self.full_panel_button.clicked.connect(self._open_full_panel)
        self.repair_button.clicked.connect(self._open_quality_repair)
        self.browse_button.clicked.connect(self._browse_source)
        self.generate_button.clicked.connect(self._run_generate)
        self.adopt_button.clicked.connect(self._run_adopt)

        self.cad_path_edit.textChanged.connect(self._push_to_candidate_panel)
        self.dimension_combo.currentIndexChanged.connect(self._dimension_changed)
        self.strategy_combo.currentIndexChanged.connect(self._push_to_candidate_panel)
        self.h_rel_edit.textChanged.connect(self._push_to_candidate_panel)
        self.order_combo.currentIndexChanged.connect(self._push_to_candidate_panel)

        if self._candidate_panel is not None:
            self._candidate_panel.source.textChanged.connect(self.sync_from_candidate_panel)
            self._candidate_panel.general_dimension.currentIndexChanged.connect(self.sync_from_candidate_panel)
            self._candidate_panel.general_strategy.currentIndexChanged.connect(self.sync_from_candidate_panel)
            self._candidate_panel.general_h_max_rel.textChanged.connect(self.sync_from_candidate_panel)
            self._candidate_panel.general_order.currentIndexChanged.connect(self.sync_from_candidate_panel)
            self._candidate_panel.generationProgress.connect(self._on_progress)
            self._candidate_panel.adopted.connect(lambda *_: self.sync_status())
        if self._controls_panel is not None:
            self._controls_panel.controls_changed.connect(self.refresh_rules_summary)

        self.apply_theme_mode(self.theme_mode)
        self.apply_ui_language(self.ui_language)
        self.sync_from_candidate_panel()
        self.refresh_rules_summary()
        self.hide()

    def _ko(self) -> bool:
        return self.ui_language == "ko"

    def showEvent(self, event):
        super().showEvent(event)
        self.sync_from_candidate_panel()
        self.refresh_rules_summary()
        self.sync_status()
        if self._positioner is not None:
            self._positioner.reposition()

    def reposition(self) -> None:
        if self._positioner is not None:
            self._positioner.reposition()

    def _sync_strategy_choices(self) -> None:
        ko = self._ko()
        dim = int(self.dimension_combo.currentData() or 3)
        prev = self.strategy_combo.currentData()
        choices = (
            (
                ("auto", "자동 (권장)", "Auto (recommended)"),
                ("hex-dominant", "육면체 우선 (스윕·혼합)", "Hex-dominant hybrid"),
                ("tet", "사면체 (범용 3D)", "Tetrahedra (Tet)"),
            )
            if dim == 3
            else (
                ("quad-dominant", "사각형 우선 (Quad)", "Quad-dominant"),
                ("tri", "삼각형 (Tri)", "Triangles (Tri)"),
            )
        )
        with QSignalBlocker(self.strategy_combo):
            self.strategy_combo.clear()
            for key, ko_lbl, en_lbl in choices:
                self.strategy_combo.addItem(ko_lbl if ko else en_lbl, key)
            idx = self.strategy_combo.findData(prev)
            self.strategy_combo.setCurrentIndex(idx if idx >= 0 else 0)

    def _dimension_changed(self) -> None:
        self._sync_strategy_choices()
        self._push_to_candidate_panel()

    def _push_to_candidate_panel(self) -> None:
        if self._syncing or self._candidate_panel is None:
            return
        self._syncing = True
        try:
            cp = self._candidate_panel
            general_idx = cp.source_kind.findData("general_mesher")
            if general_idx >= 0 and cp.source_kind.currentIndex() != general_idx:
                cp.source_kind.setCurrentIndex(general_idx)
            if cp.source.text() != self.cad_path_edit.text():
                cp.source.setText(self.cad_path_edit.text())
            dim_val = self.dimension_combo.currentData()
            d_idx = cp.general_dimension.findData(dim_val)
            if d_idx >= 0 and cp.general_dimension.currentIndex() != d_idx:
                cp.general_dimension.setCurrentIndex(d_idx)
            strat_val = self.strategy_combo.currentData()
            s_idx = cp.general_strategy.findData(strat_val)
            if s_idx >= 0 and cp.general_strategy.currentIndex() != s_idx:
                cp.general_strategy.setCurrentIndex(s_idx)
            h_txt = self.h_rel_edit.text().strip()
            if h_txt and cp.general_h_max_rel.text() != h_txt:
                cp.general_h_max_rel.accept_value(h_txt)
            ord_val = self.order_combo.currentData()
            o_idx = cp.general_order.findData(ord_val)
            if o_idx >= 0 and cp.general_order.currentIndex() != o_idx:
                cp.general_order.setCurrentIndex(o_idx)
        finally:
            self._syncing = False

    def sync_from_candidate_panel(self, *_args) -> None:
        if self._syncing or self._candidate_panel is None:
            return
        self._syncing = True
        try:
            cp = self._candidate_panel
            if self.cad_path_edit.text() != cp.source.text():
                self.cad_path_edit.setText(cp.source.text())
                self.cad_path_edit.setToolTip(cp.source.text())
                self.cad_path_edit.setCursorPosition(0)
            with QSignalBlocker(self.dimension_combo):
                d_idx = self.dimension_combo.findData(cp.general_dimension.currentData())
                if d_idx >= 0:
                    self.dimension_combo.setCurrentIndex(d_idx)
            self._sync_strategy_choices()
            with QSignalBlocker(self.strategy_combo):
                s_idx = self.strategy_combo.findData(cp.general_strategy.currentData())
                if s_idx >= 0:
                    self.strategy_combo.setCurrentIndex(s_idx)
            if cp.general_h_max_rel.text() and self.h_rel_edit.text() != cp.general_h_max_rel.text():
                self.h_rel_edit.accept_value(cp.general_h_max_rel.text())
            with QSignalBlocker(self.order_combo):
                o_idx = self.order_combo.findData(cp.general_order.currentData())
                if o_idx >= 0:
                    self.order_combo.setCurrentIndex(o_idx)
            self.sync_status()
        finally:
            self._syncing = False

    def refresh_rules_summary(self, *_args) -> None:
        ko = self._ko()
        controls = self._controls_panel.current_controls() if self._controls_panel is not None else None
        if controls is None:
            self.rules_chip.setText("전역 기준 크기 사용 (국부 규칙 없음)" if ko else "Global size only (0 local rules)")
            return
        n_rules = (
            len(controls.edge_divisions)
            + len(controls.washers)
            + len(controls.curvature)
            + len(controls.entity_sizing)
            + (1 if controls.protection is not None else 0)
        )
        self.rules_chip.setText(
            f"적용된 국부 크기 규칙 {n_rules}건" if ko else f"{n_rules} local sizing rule(s) active"
        )

    def sync_status(self) -> None:
        ko = self._ko()
        cp = self._candidate_panel
        if cp is None:
            return
        running = bool(getattr(cp, "_running_job", False) or getattr(cp, "_task", None) is not None)
        if not running:
            self.progress_bar.hide()
        self.generate_button.setText(
            ("취소" if ko else "Cancel") if running else ("메시 생성" if ko else "Generate Mesh")
        )
        can_adopt = bool(cp.candidate is not None and cp.adopt_button.isEnabled() and not running)
        self.adopt_button.setEnabled(can_adopt)
        err = cp.error.text().strip()
        if err:
            self.status_label.setText(err)
            return
        cand = cp.candidate
        if cand is None:
            self.status_label.setText(
                "CAD 파일을 지정하고 메시를 생성하세요." if ko else "Select CAD source and generate mesh preview."
            )
            return
        cells = getattr(cand, "cells", ())
        nodes = getattr(cand, "nodes", ())
        self.status_label.setText(
            f"미리보기 준비: 절점 {len(nodes):,} · 요소 {len(cells):,}"
            if ko
            else f"Preview ready: {len(nodes):,} nodes · {len(cells):,} elems"
        )

    def _on_progress(self, _stage: str, completed: int, total: int) -> None:
        self.progress_bar.setRange(0, max(1, int(total)))
        self.progress_bar.setValue(max(0, min(int(completed), int(total))))
        self.progress_bar.show()
        self.generate_button.setText("취소" if self._ko() else "Cancel")

    def _browse_source(self) -> None:
        if self._candidate_panel is not None:
            self._candidate_panel.browse_source()
            self.sync_from_candidate_panel()

    def _run_generate(self) -> None:
        cp = self._candidate_panel
        if cp is None:
            return
        if cp._running_job or cp._task is not None:
            cp._cancel.set()
            return
        self._push_to_candidate_panel()
        cp.generate()
        self.sync_status()

    def _run_adopt(self) -> None:
        cp = self._candidate_panel
        if cp is None:
            return
        cp.adopt()
        self.sync_status()

    def _open_params(self) -> None:
        self.openParametersRequested.emit()
        if self._host is not None and hasattr(self._host, "open_mesh_controls"):
            self._host.open_mesh_controls()

    def _open_full_panel(self) -> None:
        self.openFullPanelRequested.emit()
        if self._host is not None and hasattr(self._host, "open_mesh_candidate_dock"):
            self._host.open_mesh_candidate_dock(source_kind="general_mesher")

    def _open_quality_repair(self) -> None:
        self.openQualityRepairRequested.emit()
        if self._host is not None and hasattr(self._host, "open_quality_repair"):
            self._host.open_quality_repair()

    def apply_theme_mode(self, mode: str) -> None:
        self.theme_mode = "dark" if str(mode).strip().lower() == "dark" else "light"
        tokens = tokens_for_theme(self.theme_mode)
        qss = build_stylesheet(self.theme_mode)
        if self.theme_mode == "light" and self._ko():
            qss += "\nQWidget { font-family: 'Malgun Gothic', 'Segoe UI'; }\n"
        qss += (
            f"\nQFrame#meshMicroPanel {{"
            f" background: {tokens['surface']};"
            f" border: 1px solid {tokens['border']};"
            f" border-radius: 3px;"
            f"}}\n"
        )
        self.setStyleSheet(qss)

    def apply_ui_language(self, lang: str) -> None:
        self.ui_language = "ko" if str(lang).strip().lower() == "ko" else "en"
        ko = self._ko()
        self.title_label.setText("메시 생성 (CAD)" if ko else "Mesh Generate (CAD)")
        self.full_panel_button.setText("후보 비교…" if ko else "Full panel…")
        self.cad_path_edit.setPlaceholderText("CAD / STEP / BREP 경로" if ko else "CAD / STEP / BREP file")
        self.browse_button.setText("찾아보기…" if ko else "Browse…")
        with QSignalBlocker(self.dimension_combo):
            self.dimension_combo.setItemText(0, "3D 솔리드" if ko else "3D Solid")
            self.dimension_combo.setItemText(1, "2D 셸" if ko else "2D Shell")
        self._sync_strategy_choices()
        self.size_label.setText("크기 h/D" if ko else "Size h/D")
        with QSignalBlocker(self.order_combo):
            self.order_combo.setItemText(0, "1차 (선형)" if ko else "1st order")
            self.order_combo.setItemText(1, "2차 (곡면)" if ko else "2nd order")
        self.params_button.setText("상세 옵션…" if ko else "Parameters…")
        self.adopt_button.setText("모델에 적용" if ko else "Apply to model")
        self.repair_button.setText("품질 개선…" if ko else "Quality…")
        self.refresh_rules_summary()
        self.sync_status()
        if self.isVisible() and self._positioner is not None:
            self._positioner.reposition()
