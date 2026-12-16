"""Dockable MeshControls editor wrapping caelab_mesher.reconstruction.mesh_controls."""
from __future__ import annotations

import re

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDockWidget,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTabBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .design import build_stylesheet, tokens_for_theme
from .widgets.numeric import NumericEdit


def parse_tag_list(text: str) -> tuple[int, ...]:
    """Parse positive CAD tags from comma/space/range text such as '1, 2, 5-8'."""
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("Enter at least one positive CAD tag (e.g. 1, 2, 5-8).")
    tags: list[int] = []
    seen: set[int] = set()
    for token in re.split(r"[\s,;]+", raw):
        if not token:
            continue
        if "-" in token:
            parts = token.split("-")
            if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
                raise ValueError(f"Invalid tag range '{token}'. Use positive integers like 5-8.")
            start, end = int(parts[0]), int(parts[1])
            if start < 1 or end < start:
                raise ValueError(f"Invalid tag range '{token}'. Start must be >= 1 and <= end.")
            for val in range(start, end + 1):
                if val in seen:
                    raise ValueError(f"Duplicate CAD tag: {val}")
                seen.add(val)
                tags.append(val)
        else:
            if not token.isdigit():
                raise ValueError(f"Invalid CAD tag '{token}'. Expected a positive integer.")
            val = int(token)
            if val < 1:
                raise ValueError(f"CAD tag must be >= 1 (got {val}).")
            if val in seen:
                raise ValueError(f"Duplicate CAD tag: {val}")
            seen.add(val)
            tags.append(val)
    if not tags:
        raise ValueError("Enter at least one positive CAD tag.")
    return tuple(tags)


def parse_locked_entities(text: str) -> tuple[tuple[int, int], ...]:
    """Parse locked (dim, tag) pairs from '1:5, 2:3' or '(1, 5), (2, 3)'."""
    raw = str(text or "").strip()
    if not raw:
        return ()
    pairs: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    # Split either by tuple syntax '(d, t)' or comma/semicolon-separated 'd:t'
    tuple_matches = list(re.finditer(r"\(\s*([^)]+)\s*\)", raw))
    if tuple_matches:
        remainder = re.sub(r"\(\s*[^)]+\s*\)", "", raw).strip(" ,;")
        if remainder:
            raise ValueError(f"Invalid locked entity syntax near '{remainder}'. Use 'dim:tag' or '(dim, tag)'.")
        tokens = [m.group(1) for m in tuple_matches]
        sep = r"[\s,:/]+"
    else:
        tokens = [t for t in re.split(r"[\s,;]+", raw) if t]
        sep = r"[:/]"
    for token in tokens:
        parts = [p.strip() for p in re.split(sep, token.strip()) if p.strip()]
        if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
            raise ValueError(f"Invalid locked entity '{token}'. Expected 'dim:tag' (e.g. 1:5 or 2:3).")
        dim, tag = int(parts[0]), int(parts[1])
        if dim not in (0, 1, 2):
            raise ValueError(f"Locked entity dimension must be 0, 1, or 2 (got {dim}).")
        if tag < 1:
            raise ValueError(f"Locked entity tag must be >= 1 (got {tag}).")
        key = (dim, tag)
        if key in seen:
            raise ValueError(f"Duplicate locked entity: ({dim}, {tag})")
        seen.add(key)
        pairs.append(key)
    return tuple(pairs)


def _optional_float(edit: NumericEdit, field_label: str) -> float | None:
    text = edit.text().strip()
    if not text:
        edit.set_error("")
        return None
    try:
        return float(edit.numeric_value())
    except ValueError as exc:
        raise ValueError(f"{field_label}: {exc}") from exc


def _optional_int(edit: NumericEdit, field_label: str) -> int | None:
    text = edit.text().strip()
    if not text:
        edit.set_error("")
        return None
    try:
        return int(edit.numeric_value())
    except ValueError as exc:
        raise ValueError(f"{field_label}: {exc}") from exc


class MeshControlsPanel(QWidget):
    """Panel configuring caelab_mesher.reconstruction.mesh_controls rules."""

    controls_changed = Signal(object)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        language: str | None = None,
        theme_mode: str | None = None,
        layout_mode: str = "compact",
    ):
        super().__init__(parent)
        self.setObjectName("meshControlsPanel")
        self.ui_language = "ko" if str(language or getattr(parent, "ui_language", "en")).strip().lower() == "ko" else "en"
        self.theme_mode = "dark" if str(theme_mode or getattr(parent, "theme_mode", "dark")).strip().lower() == "dark" else "light"
        self._layout_mode = "dialog" if layout_mode == "dialog" else "compact"

        self._edge_divisions: list = []
        self._washers: list = []
        self._curvature: list = []
        self._entity_sizing: list = []
        self._protection = None
        self._rule_index: list[tuple[str, int]] = []

        root = QVBoxLayout(self)
        tokens = tokens_for_theme(self.theme_mode)
        pad = tokens["space_sm"]
        gap = tokens["space_xs"]
        root.setContentsMargins(pad, pad, pad, pad)
        root.setSpacing(gap)

        # Header status card
        header = QFrame(self)
        header.setObjectName("meshControlsHeader")
        hdr_layout = QHBoxLayout(header)
        hdr_layout.setContentsMargins(tokens["space_sm"], gap, tokens["space_sm"], gap)
        hdr_layout.setSpacing(gap)
        self.status_badge = QLabel(header)
        self.status_badge.setObjectName("groupTitle")
        self.status_badge.setWordWrap(True)
        hdr_layout.addWidget(self.status_badge, 1)
        self.clear_all_button = QPushButton(header)
        self.clear_all_button.setMinimumHeight(tokens["control_min_height"])
        self.clear_all_button.clicked.connect(self.clear_all)
        hdr_layout.addWidget(self.clear_all_button)
        root.addWidget(header)

        if self._layout_mode == "dialog":
            body_split = QSplitter(Qt.Orientation.Horizontal, self)
            body_split.setObjectName("meshControlsBodySplit")
            left_col = QWidget(body_split)
            left_lay = QVBoxLayout(left_col)
            left_lay.setContentsMargins(0, 0, gap, 0)
            left_lay.setSpacing(gap)
            right_col = QWidget(body_split)
            right_lay = QVBoxLayout(right_col)
            right_lay.setContentsMargins(gap, 0, 0, 0)
            right_lay.setSpacing(gap)
            body_split.addWidget(left_col)
            body_split.addWidget(right_col)
            body_split.setStretchFactor(0, 5)
            body_split.setStretchFactor(1, 4)
            body_split.setSizes([430, 330])
            root.addWidget(body_split, 1)
            form_container = left_lay
            table_container = right_lay
        else:
            form_container = root
            table_container = root

        # Rule category tabs
        self.rule_tabs = QTabBar(self)
        self.rule_tabs.setObjectName("meshModeTabs")
        self.rule_tabs.setExpanding(False)
        self.rule_tabs.setUsesScrollButtons(True)
        for _ in range(5):
            self.rule_tabs.addTab("")
        form_container.addWidget(self.rule_tabs)

        self.rule_stack = QStackedWidget(self)
        self.rule_stack.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        form_container.addWidget(self.rule_stack)
        if self._layout_mode == "dialog":
            form_container.addStretch(1)

        # --- Page 0: EdgeDivisionControl ---
        edge_page = QWidget(self.rule_stack)
        edge_form = QFormLayout(edge_page)
        edge_form.setContentsMargins(0, gap, 0, gap)
        edge_form.setHorizontalSpacing(tokens["form_column_gap"])
        edge_form.setVerticalSpacing(tokens["form_spacing"])
        self.edge_tags_edit = QLineEdit(edge_page)
        self.edge_mode_combo = QComboBox(edge_page)
        self.edge_mode_combo.addItem("", "divisions")
        self.edge_mode_combo.addItem("", "h_rel")
        self.edge_divisions_edit = NumericEdit("8", integer=True, minimum=1, parent=edge_page)
        self.edge_divisions_edit.setMinimumWidth(52)
        self.edge_h_rel_edit = NumericEdit("0.05", minimum=0, parent=edge_page)
        self.edge_h_rel_edit.setMinimumWidth(52)
        self.edge_distribution_combo = QComboBox(edge_page)
        for dist in ("uniform", "progression", "bump"):
            self.edge_distribution_combo.addItem(dist, dist)
        self.edge_bias_edit = NumericEdit("1.0", minimum=0, parent=edge_page)
        self.edge_bias_edit.setMinimumWidth(52)
        self.add_edge_button = QPushButton(edge_page)
        self.add_edge_button.setObjectName("primaryAction")

        self._edge_tags_lbl = QLabel(edge_page)
        edge_form.addRow(self._edge_tags_lbl, self.edge_tags_edit)
        self._edge_mode_lbl = QLabel(edge_page)
        edge_form.addRow(self._edge_mode_lbl, self.edge_mode_combo)
        self._edge_divs_lbl = QLabel(edge_page)
        edge_form.addRow(self._edge_divs_lbl, self.edge_divisions_edit)
        self._edge_hrel_lbl = QLabel(edge_page)
        edge_form.addRow(self._edge_hrel_lbl, self.edge_h_rel_edit)
        self._edge_dist_lbl = QLabel(edge_page)
        edge_form.addRow(self._edge_dist_lbl, self.edge_distribution_combo)
        self._edge_bias_lbl = QLabel(edge_page)
        edge_form.addRow(self._edge_bias_lbl, self.edge_bias_edit)
        edge_form.addRow(self.add_edge_button)
        self.rule_stack.addWidget(edge_page)

        # --- Page 1: WasherControl ---
        washer_page = QWidget(self.rule_stack)
        washer_form = QFormLayout(washer_page)
        washer_form.setContentsMargins(0, gap, 0, gap)
        washer_form.setHorizontalSpacing(tokens["form_column_gap"])
        washer_form.setVerticalSpacing(tokens["form_spacing"])
        self.washer_edge_tags_edit = QLineEdit(washer_page)
        self.washer_radius_row = QWidget(washer_page)
        rad_lay = QHBoxLayout(self.washer_radius_row)
        rad_lay.setContentsMargins(0, 0, 0, 0)
        rad_lay.setSpacing(gap)
        self.washer_min_r_edit = NumericEdit(minimum=0, parent=self.washer_radius_row)
        self.washer_min_r_edit.setMinimumWidth(48)
        self.washer_max_r_edit = NumericEdit(minimum=0, parent=self.washer_radius_row)
        self.washer_max_r_edit.setMinimumWidth(48)
        rad_lay.addWidget(self.washer_min_r_edit, 1)
        rad_lay.addWidget(self.washer_max_r_edit, 1)

        self.washer_circ_divs_edit = NumericEdit(integer=True, minimum=6, parent=washer_page)
        self.washer_circ_divs_edit.setMinimumWidth(52)
        self.washer_layers_edit = NumericEdit("2", integer=True, minimum=1, parent=washer_page)
        self.washer_layers_edit.setMinimumWidth(52)
        self.washer_width_ratio_edit = NumericEdit("0.5", minimum=0, parent=washer_page)
        self.washer_width_ratio_edit.setMinimumWidth(52)
        self.add_washer_button = QPushButton(washer_page)
        self.add_washer_button.setObjectName("primaryAction")

        self._washer_tags_lbl = QLabel(washer_page)
        washer_form.addRow(self._washer_tags_lbl, self.washer_edge_tags_edit)
        self._washer_rad_lbl = QLabel(washer_page)
        washer_form.addRow(self._washer_rad_lbl, self.washer_radius_row)
        self._washer_circ_lbl = QLabel(washer_page)
        washer_form.addRow(self._washer_circ_lbl, self.washer_circ_divs_edit)
        self._washer_layers_lbl = QLabel(washer_page)
        washer_form.addRow(self._washer_layers_lbl, self.washer_layers_edit)
        self._washer_width_lbl = QLabel(washer_page)
        washer_form.addRow(self._washer_width_lbl, self.washer_width_ratio_edit)
        washer_form.addRow(self.add_washer_button)
        self.rule_stack.addWidget(washer_page)

        # --- Page 2: CurvatureControl ---
        curv_page = QWidget(self.rule_stack)
        curv_form = QFormLayout(curv_page)
        curv_form.setContentsMargins(0, gap, 0, gap)
        curv_form.setHorizontalSpacing(tokens["form_column_gap"])
        curv_form.setVerticalSpacing(tokens["form_spacing"])
        self.curv_scope_combo = QComboBox(curv_page)
        self.curv_scope_combo.addItem("", None)
        self.curv_scope_combo.addItem("", 1)
        self.curv_scope_combo.addItem("", 2)
        self.curv_tags_edit = QLineEdit(curv_page)
        self.curv_max_angle_edit = NumericEdit("15.0", minimum=0, maximum=90, parent=curv_page)
        self.curv_max_angle_edit.setMinimumWidth(52)
        self.curv_min_elems_edit = NumericEdit("16", integer=True, minimum=3, parent=curv_page)
        self.curv_min_elems_edit.setMinimumWidth(52)
        self.curv_chord_over_h_edit = NumericEdit(minimum=0, parent=curv_page)
        self.curv_chord_over_h_edit.setMinimumWidth(52)
        self.add_curv_button = QPushButton(curv_page)
        self.add_curv_button.setObjectName("primaryAction")

        self._curv_scope_lbl = QLabel(curv_page)
        curv_form.addRow(self._curv_scope_lbl, self.curv_scope_combo)
        self._curv_tags_lbl = QLabel(curv_page)
        curv_form.addRow(self._curv_tags_lbl, self.curv_tags_edit)
        self._curv_angle_lbl = QLabel(curv_page)
        curv_form.addRow(self._curv_angle_lbl, self.curv_max_angle_edit)
        self._curv_elems_lbl = QLabel(curv_page)
        curv_form.addRow(self._curv_elems_lbl, self.curv_min_elems_edit)
        self._curv_chord_lbl = QLabel(curv_page)
        curv_form.addRow(self._curv_chord_lbl, self.curv_chord_over_h_edit)
        curv_form.addRow(self.add_curv_button)
        self.rule_stack.addWidget(curv_page)

        # --- Page 3: EntitySizingControl ---
        ent_page = QWidget(self.rule_stack)
        ent_form = QFormLayout(ent_page)
        ent_form.setContentsMargins(0, gap, 0, gap)
        ent_form.setHorizontalSpacing(tokens["form_column_gap"])
        ent_form.setVerticalSpacing(tokens["form_spacing"])
        self.entity_dim_combo = QComboBox(ent_page)
        self.entity_dim_combo.addItem("", 2)
        self.entity_dim_combo.addItem("", 3)
        self.entity_tags_edit = QLineEdit(ent_page)
        self.entity_h_max_edit = NumericEdit("0.04", minimum=0, parent=ent_page)
        self.entity_h_max_edit.setMinimumWidth(52)
        self.entity_h_min_edit = NumericEdit(minimum=0, parent=ent_page)
        self.entity_h_min_edit.setMinimumWidth(52)
        self.entity_gradation_edit = NumericEdit(minimum=0, parent=ent_page)
        self.entity_gradation_edit.setMinimumWidth(52)
        self.add_entity_button = QPushButton(ent_page)
        self.add_entity_button.setObjectName("primaryAction")

        self._ent_dim_lbl = QLabel(ent_page)
        ent_form.addRow(self._ent_dim_lbl, self.entity_dim_combo)
        self._ent_tags_lbl = QLabel(ent_page)
        ent_form.addRow(self._ent_tags_lbl, self.entity_tags_edit)
        self._ent_hmax_lbl = QLabel(ent_page)
        ent_form.addRow(self._ent_hmax_lbl, self.entity_h_max_edit)
        self._ent_hmin_lbl = QLabel(ent_page)
        ent_form.addRow(self._ent_hmin_lbl, self.entity_h_min_edit)
        self._ent_grad_lbl = QLabel(ent_page)
        ent_form.addRow(self._ent_grad_lbl, self.entity_gradation_edit)
        ent_form.addRow(self.add_entity_button)
        self.rule_stack.addWidget(ent_page)

        # --- Page 4: FeatureProtectionControl ---
        prot_page = QWidget(self.rule_stack)
        prot_form = QFormLayout(prot_page)
        prot_form.setContentsMargins(0, gap, 0, gap)
        prot_form.setHorizontalSpacing(tokens["form_column_gap"])
        prot_form.setVerticalSpacing(tokens["form_spacing"])
        self.protection_enabled = QCheckBox(prot_page)
        self.protection_angle_edit = NumericEdit("30.0", minimum=0, parent=prot_page)
        self.protection_angle_edit.setMinimumWidth(52)
        self.protection_locked_edit = QLineEdit(prot_page)
        prot_btns = QHBoxLayout()
        prot_btns.setSpacing(gap)
        self.apply_protection_button = QPushButton(prot_page)
        self.apply_protection_button.setObjectName("primaryAction")
        self.clear_protection_button = QPushButton(prot_page)
        prot_btns.addWidget(self.apply_protection_button, 1)
        prot_btns.addWidget(self.clear_protection_button)

        prot_form.addRow(self.protection_enabled)
        self._prot_angle_lbl = QLabel(prot_page)
        prot_form.addRow(self._prot_angle_lbl, self.protection_angle_edit)
        self._prot_locked_lbl = QLabel(prot_page)
        prot_form.addRow(self._prot_locked_lbl, self.protection_locked_edit)
        prot_form.addRow(prot_btns)
        self.rule_stack.addWidget(prot_page)

        # Active rules table
        self.rules_label = QLabel(self)
        self.rules_label.setObjectName("groupTitle")
        table_container.addWidget(self.rules_label)

        self.rules_table = QTableWidget(0, 3, self)
        self.rules_table.verticalHeader().hide()
        self.rules_table.verticalHeader().setDefaultSectionSize(tokens["row_height"])
        self.rules_table.horizontalHeader().setStretchLastSection(True)
        self.rules_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.rules_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.rules_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.rules_table.setAlternatingRowColors(True)
        table_container.addWidget(self.rules_table, 1)

        table_btns = QHBoxLayout()
        table_btns.setSpacing(gap)
        self.remove_selected_button = QPushButton(self)
        self.remove_selected_button.setEnabled(False)
        table_btns.addStretch(1)
        table_btns.addWidget(self.remove_selected_button)
        table_container.addLayout(table_btns)

        self.error_label = QLabel(self)
        self.error_label.setObjectName("inputError")
        self.error_label.setWordWrap(True)
        root.addWidget(self.error_label)

        # Connections
        self.rule_tabs.currentChanged.connect(self.rule_stack.setCurrentIndex)
        self.edge_mode_combo.currentIndexChanged.connect(self._sync_edge_inputs)
        self.edge_distribution_combo.currentIndexChanged.connect(self._sync_edge_inputs)
        self.curv_scope_combo.currentIndexChanged.connect(self._sync_curvature_inputs)
        self.add_edge_button.clicked.connect(self.add_edge_division)
        self.add_washer_button.clicked.connect(self.add_washer)
        self.add_curv_button.clicked.connect(self.add_curvature)
        self.add_entity_button.clicked.connect(self.add_entity_sizing)
        self.apply_protection_button.clicked.connect(self.apply_protection)
        self.clear_protection_button.clicked.connect(self.clear_protection)
        self.remove_selected_button.clicked.connect(self.remove_selected_rule)
        self.rules_table.itemSelectionChanged.connect(self._sync_table_buttons)

        self._sync_edge_inputs()
        self._sync_curvature_inputs()
        self.apply_theme_mode(self.theme_mode)
        self.apply_ui_language(self.ui_language)
        self._refresh_table()

    def _ko(self) -> bool:
        return self.ui_language == "ko"

    def _sync_edge_inputs(self) -> None:
        use_divs = self.edge_mode_combo.currentData() == "divisions"
        self.edge_divisions_edit.setEnabled(use_divs)
        self.edge_h_rel_edit.setEnabled(not use_divs)
        dist = self.edge_distribution_combo.currentData()
        uniform = dist == "uniform"
        if uniform:
            self.edge_bias_edit.accept_value("1.0")
        self.edge_bias_edit.setEnabled(not uniform)

    def _sync_curvature_inputs(self) -> None:
        is_global = self.curv_scope_combo.currentData() is None
        self.curv_tags_edit.setEnabled(not is_global)
        if is_global:
            self.curv_tags_edit.clear()

    def _sync_table_buttons(self) -> None:
        self.remove_selected_button.setEnabled(self.rules_table.currentRow() >= 0)

    def _build_validated_controls(
        self,
        *,
        edge_divisions=None,
        washers=None,
        curvature=None,
        entity_sizing=None,
        protection=...,
    ):
        from caelab_mesher.reconstruction.mesh_controls import MeshControls

        ed = tuple(self._edge_divisions if edge_divisions is None else edge_divisions)
        wa = tuple(self._washers if washers is None else washers)
        cu = tuple(self._curvature if curvature is None else curvature)
        es = tuple(self._entity_sizing if entity_sizing is None else entity_sizing)
        pr = self._protection if protection is ... else protection

        if not ed and not wa and not cu and not es and pr is None:
            return None
        controls = MeshControls(
            edge_divisions=ed,
            entity_sizing=es,
            curvature=cu,
            washers=wa,
            protection=pr,
        )
        controls.to_dict()
        return controls

    def current_controls(self):
        """Return validated MeshControls or None when no rules are configured."""
        return self._build_validated_controls()

    def to_dict(self) -> dict | None:
        controls = self.current_controls()
        return controls.to_dict() if controls is not None else None

    def set_controls(self, controls) -> None:
        if controls is None:
            self._edge_divisions = []
            self._washers = []
            self._curvature = []
            self._entity_sizing = []
            self._protection = None
        else:
            controls.to_dict()
            self._edge_divisions = list(controls.edge_divisions)
            self._washers = list(controls.washers)
            self._curvature = list(controls.curvature)
            self._entity_sizing = list(controls.entity_sizing)
            self._protection = controls.protection
        self.error_label.clear()
        self._refresh_table()
        self.controls_changed.emit(self.current_controls())

    def add_edge_division(self) -> bool:
        from caelab_mesher.reconstruction.mesh_controls import EdgeDivisionControl

        try:
            tags = parse_tag_list(self.edge_tags_edit.text())
            use_divs = self.edge_mode_combo.currentData() == "divisions"
            divisions = int(self.edge_divisions_edit.numeric_value()) if use_divs else None
            h_rel = None if use_divs else float(self.edge_h_rel_edit.numeric_value())
            dist = str(self.edge_distribution_combo.currentData() or "uniform")
            bias = 1.0 if dist == "uniform" else float(self.edge_bias_edit.numeric_value())
            ctrl = EdgeDivisionControl(
                edge_tags=tags,
                divisions=divisions,
                h_rel=h_rel,
                distribution=dist,
                bias=bias,
            )
            candidate = [*self._edge_divisions, ctrl]
            validated = self._build_validated_controls(edge_divisions=candidate)
        except Exception as exc:
            self.error_label.setText(str(exc))
            return False
        self._edge_divisions = candidate
        self.error_label.clear()
        self._refresh_table()
        self.controls_changed.emit(validated)
        return True

    def add_washer(self) -> bool:
        from caelab_mesher.reconstruction.mesh_controls import WasherControl

        try:
            raw_tags = self.washer_edge_tags_edit.text().strip()
            tags = parse_tag_list(raw_tags) if raw_tags else None
            min_r = _optional_float(self.washer_min_r_edit, "Min radius ratio")
            max_r = _optional_float(self.washer_max_r_edit, "Max radius ratio")
            circ = _optional_int(self.washer_circ_divs_edit, "Circumferential divisions")
            layers = int(self.washer_layers_edit.numeric_value())
            width_r = float(self.washer_width_ratio_edit.numeric_value())
            ctrl = WasherControl(
                edge_tags=tags,
                min_radius_rel=min_r,
                max_radius_rel=max_r,
                circumferential_divisions=circ,
                layers=layers,
                width_over_radius=width_r,
            )
            candidate = [*self._washers, ctrl]
            validated = self._build_validated_controls(washers=candidate)
        except Exception as exc:
            self.error_label.setText(str(exc))
            return False
        self._washers = candidate
        self.error_label.clear()
        self._refresh_table()
        self.controls_changed.emit(validated)
        return True

    def add_curvature(self) -> bool:
        from caelab_mesher.reconstruction.mesh_controls import CurvatureControl

        try:
            dim = self.curv_scope_combo.currentData()
            tags = parse_tag_list(self.curv_tags_edit.text()) if dim is not None else None
            max_ang = _optional_float(self.curv_max_angle_edit, "Max angle")
            min_elems = _optional_int(self.curv_min_elems_edit, "Min elements/circle")
            chord_h = _optional_float(self.curv_chord_over_h_edit, "Chord / h")
            ctrl = CurvatureControl(
                entity_tags=tags,
                dimension=dim,
                max_angle_deg=max_ang,
                min_elements_per_circle=min_elems,
                chord_over_h=chord_h,
            )
            candidate = [*self._curvature, ctrl]
            validated = self._build_validated_controls(curvature=candidate)
        except Exception as exc:
            self.error_label.setText(str(exc))
            return False
        self._curvature = candidate
        self.error_label.clear()
        self._refresh_table()
        self.controls_changed.emit(validated)
        return True

    def add_entity_sizing(self) -> bool:
        from caelab_mesher.reconstruction.mesh_controls import EntitySizingControl

        try:
            dim = int(self.entity_dim_combo.currentData() or 2)
            tags = parse_tag_list(self.entity_tags_edit.text())
            h_max = float(self.entity_h_max_edit.numeric_value())
            h_min = _optional_float(self.entity_h_min_edit, "h_min_rel")
            grad = _optional_float(self.entity_gradation_edit, "Gradation")
            ctrl = EntitySizingControl(
                dimension=dim,
                entity_tags=tags,
                h_max_rel=h_max,
                h_min_rel=h_min,
                gradation=grad,
            )
            candidate = [*self._entity_sizing, ctrl]
            validated = self._build_validated_controls(entity_sizing=candidate)
        except Exception as exc:
            self.error_label.setText(str(exc))
            return False
        self._entity_sizing = candidate
        self.error_label.clear()
        self._refresh_table()
        self.controls_changed.emit(validated)
        return True

    def apply_protection(self) -> bool:
        from caelab_mesher.reconstruction.mesh_controls import FeatureProtectionControl

        if not self.protection_enabled.isChecked():
            self.protection_enabled.setChecked(True)
        try:
            angle = float(self.protection_angle_edit.numeric_value())
            locked = parse_locked_entities(self.protection_locked_edit.text())
            ctrl = FeatureProtectionControl(
                feature_angle_deg=angle,
                locked_entities=locked,
            )
            validated = self._build_validated_controls(protection=ctrl)
        except Exception as exc:
            self.error_label.setText(str(exc))
            return False
        self._protection = ctrl
        self.error_label.clear()
        self._refresh_table()
        self.controls_changed.emit(validated)
        return True

    def clear_protection(self) -> None:
        self._protection = None
        self.protection_enabled.setChecked(False)
        self.error_label.clear()
        self._refresh_table()
        self.controls_changed.emit(self.current_controls())

    def remove_selected_rule(self) -> bool:
        row = self.rules_table.currentRow()
        if row < 0 or row >= len(self._rule_index):
            return False
        kind, idx = self._rule_index[row]
        if kind == "edge":
            self._edge_divisions.pop(idx)
        elif kind == "washer":
            self._washers.pop(idx)
        elif kind == "curvature":
            self._curvature.pop(idx)
        elif kind == "entity":
            self._entity_sizing.pop(idx)
        elif kind == "protection":
            self._protection = None
            self.protection_enabled.setChecked(False)
        self.error_label.clear()
        self._refresh_table()
        self.controls_changed.emit(self.current_controls())
        return True

    def clear_all(self) -> None:
        self._edge_divisions.clear()
        self._washers.clear()
        self._curvature.clear()
        self._entity_sizing.clear()
        self._protection = None
        self.protection_enabled.setChecked(False)
        self.error_label.clear()
        self._refresh_table()
        self.controls_changed.emit(None)

    def _refresh_table(self) -> None:
        ko = self._ko()
        rows: list[tuple[str, str, str, str, int]] = []
        for idx, c in enumerate(self._edge_divisions):
            tgt = f"E[{','.join(str(t) for t in c.edge_tags)}]"
            sz = f"n={c.divisions}" if c.divisions is not None else f"h/D={c.h_rel:.4g}"
            param = f"{sz}, {c.distribution}" + (f" (bias={c.bias:.3g})" if c.distribution != "uniform" else "")
            rows.append(("edge", idx, "모서리 분할" if ko else "Edge Split", tgt, param))
        for idx, c in enumerate(self._washers):
            if c.edge_tags is not None:
                tgt = f"E[{','.join(str(t) for t in c.edge_tags)}]"
            else:
                r0 = f"{c.min_radius_rel:.3g}" if c.min_radius_rel is not None else "*"
                r1 = f"{c.max_radius_rel:.3g}" if c.max_radius_rel is not None else "*"
                tgt = f"r/D=[{r0},{r1}]"
            circ = f"n={c.circumferential_divisions}" if c.circumferential_divisions is not None else ("자동" if ko else "auto")
            param = f"{circ}, L={c.layers}, w/R={c.width_over_radius:.3g}"
            rows.append(("washer", idx, "홀 동심층" if ko else "Hole Washer", tgt, param))
        for idx, c in enumerate(self._curvature):
            if c.entity_tags is None:
                tgt = "전체 모델" if ko else "Global"
            else:
                pfx = "E" if c.dimension == 1 else "F"
                tgt = f"{pfx}[{','.join(str(t) for t in c.entity_tags)}]"
            parts = []
            if c.max_angle_deg is not None:
                parts.append(f"θ≤{c.max_angle_deg:.3g}°")
            if c.min_elements_per_circle is not None:
                parts.append(f"N≥{c.min_elements_per_circle}")
            if c.chord_over_h is not None:
                parts.append(f"δ/h≤{c.chord_over_h:.3g}")
            rows.append(("curvature", idx, "곡률 세분화" if ko else "Curvature", tgt, ", ".join(parts)))
        for idx, c in enumerate(self._entity_sizing):
            pfx = "F" if c.dimension == 2 else "V"
            tgt = f"{pfx}[{','.join(str(t) for t in c.entity_tags)}]"
            parts = [f"hmax={c.h_max_rel:.4g}"]
            if c.h_min_rel is not None:
                parts.append(f"hmin={c.h_min_rel:.4g}")
            if c.gradation is not None:
                parts.append(f"grad={c.gradation:.3g}")
            rows.append(("entity", idx, "파트·면 크기" if ko else "Local Size", tgt, ", ".join(parts)))
        if self._protection is not None:
            p = self._protection
            tgt = f"고정 {len(p.locked_entities)}개" if ko else f"{len(p.locked_entities)} locked"
            param = f"angle={p.feature_angle_deg:.3g}°"
            if p.locked_entities:
                param += " · " + ",".join(f"{d}:{t}" for d, t in p.locked_entities)
            rows.append(("protection", 0, "형상 보존" if ko else "Feature Guard", tgt, param))

        self._rule_index = [(k, i) for k, i, *_ in rows]
        self.rules_table.setRowCount(len(rows))
        for r_idx, (_k, _i, kind_txt, tgt_txt, param_txt) in enumerate(rows):
            for c_idx, val in enumerate((kind_txt, tgt_txt, param_txt)):
                item = QTableWidgetItem(val)
                item.setToolTip(val)
                self.rules_table.setItem(r_idx, c_idx, item)
        self.rules_table.resizeColumnsToContents()
        self._sync_table_buttons()

        count = len(rows)
        if ko:
            self.status_badge.setText(
                f"적용된 국부 크기 규칙 {count}건 · 검증 완료" if count else "국부 규칙 없음 (전역 기준 크기 사용)"
            )
        else:
            self.status_badge.setText(
                f"{count} local sizing rule(s) applied · valid" if count else "No local rules (global default sizing)"
            )
        self.clear_all_button.setEnabled(count > 0)

    def apply_theme_mode(self, mode: str) -> None:
        self.theme_mode = "dark" if str(mode).strip().lower() == "dark" else "light"
        qss = build_stylesheet(self.theme_mode)
        if self.theme_mode == "light" and self._ko():
            qss += "\nQWidget { font-family: 'Malgun Gothic', 'Segoe UI'; }\n"
        self.setStyleSheet(qss)

    def apply_ui_language(self, lang: str) -> None:
        self.ui_language = "ko" if str(lang).strip().lower() == "ko" else "en"
        ko = self._ko()

        tab_names = (
            ("모서리 분할", "홀 동심층", "곡률 세분화", "파트·면 크기", "형상 보존")
            if ko
            else ("Edge Split", "Hole Washer", "Curvature", "Local Size", "Feature Guard")
        )
        with QSignalBlocker(self.rule_tabs):
            for i, txt in enumerate(tab_names):
                self.rule_tabs.setTabText(i, txt)

        self.clear_all_button.setText("전체 초기화" if ko else "Clear all")

        # Edge Division
        self._edge_tags_lbl.setText("모서리 ID" if ko else "Edge IDs")
        self.edge_tags_edit.setPlaceholderText("예: 1, 2, 5-8" if ko else "e.g. 1, 2, 5-8")
        self._edge_mode_lbl.setText("지정 방식" if ko else "Sizing mode")
        with QSignalBlocker(self.edge_mode_combo):
            self.edge_mode_combo.setItemText(0, "분할 수 (divisions)" if ko else "Division count")
            self.edge_mode_combo.setItemText(1, "상대 요소 크기 (h/D)" if ko else "Relative size (h/D)")
        self._edge_divs_lbl.setText("분할 수" if ko else "Divisions")
        self._edge_hrel_lbl.setText("상대 크기 h/D" if ko else "Rel size h/D")
        self._edge_dist_lbl.setText("간격 분포" if ko else "Distribution")
        with QSignalBlocker(self.edge_distribution_combo):
            self.edge_distribution_combo.setItemText(0, "균일 (Uniform)" if ko else "Uniform")
            self.edge_distribution_combo.setItemText(1, "단방향 점증 (Progression)" if ko else "Progression")
            self.edge_distribution_combo.setItemText(2, "양끝 조밀 (Bump)" if ko else "Bump")
        self._edge_bias_lbl.setText("크기 구배비 (Bias)" if ko else "Bias ratio")
        self.add_edge_button.setText("모서리 분할 규칙 추가" if ko else "Add Edge Split")

        # Washer
        self._washer_tags_lbl.setText("홀 경계 모서리 ID" if ko else "Hole edge IDs")
        self.washer_edge_tags_edit.setPlaceholderText("비우면 반경 범위 사용 (예: 3, 4)" if ko else "Optional if radius set (e.g. 3, 4)")
        self._washer_rad_lbl.setText("반경비 r/D (최소·최대)" if ko else "Radius r/D (min·max)")
        self.washer_min_r_edit.setPlaceholderText("최소" if ko else "Min r/D")
        self.washer_max_r_edit.setPlaceholderText("최대" if ko else "Max r/D")
        self._washer_circ_lbl.setText("원주 방향 분할 수 (≥6)" if ko else "Circ. divs (≥6)")
        self.washer_circ_divs_edit.setPlaceholderText("비우면 자동" if ko else "Blank = auto")
        self._washer_layers_lbl.setText("동심층 (와셔) 층수" if ko else "Washer layers")
        self._washer_width_lbl.setText("폭 비율 (반지름 대비)" if ko else "Width / radius")
        self.add_washer_button.setText("홀 동심층 규칙 추가" if ko else "Add Hole Washer")

        # Curvature
        self._curv_scope_lbl.setText("적용 범위" if ko else "Scope")
        with QSignalBlocker(self.curv_scope_combo):
            self.curv_scope_combo.setItemText(0, "전체 모델 (Global)" if ko else "Global (all)")
            self.curv_scope_combo.setItemText(1, "지정 모서리 (Dim 1)" if ko else "Edges (Dim 1)")
            self.curv_scope_combo.setItemText(2, "대상 면 (Dim 2)" if ko else "Faces (Dim 2)")
        self._curv_tags_lbl.setText("대상 면 ID (비우면 전체)" if ko else "Target IDs (blank = all)")
        self.curv_tags_edit.setPlaceholderText("예: 1, 2-4" if ko else "e.g. 1, 2-4")
        self._curv_angle_lbl.setText("최대 허용 각도 (°)" if ko else "Max angle (°)")
        self._curv_elems_lbl.setText("원주 최소 요소 수" if ko else "Min elems / circle")
        self._curv_chord_lbl.setText("현 오차비 δ/h" if ko else "Chord error δ/h")
        self.curv_chord_over_h_edit.setPlaceholderText("선택 입력" if ko else "Optional")
        self.add_curv_button.setText("곡률 세분화 규칙 추가" if ko else "Add Curvature Rule")

        # Entity Sizing
        self._ent_dim_lbl.setText("대상 유형" if ko else "Target kind")
        with QSignalBlocker(self.entity_dim_combo):
            self.entity_dim_combo.setItemText(0, "2D 면 (Surface)" if ko else "2D Face")
            self.entity_dim_combo.setItemText(1, "3D 파트 (Solid)" if ko else "3D Solid")
        self._ent_tags_lbl.setText("대상 ID" if ko else "Target IDs")
        self.entity_tags_edit.setPlaceholderText("예: 1, 2" if ko else "e.g. 1, 2")
        self._ent_hmax_lbl.setText("목표 요소 크기 h_max/D" if ko else "Target size h_max/D")
        self._ent_hmin_lbl.setText("최소 크기 h_min/D" if ko else "Min size h_min/D")
        self.entity_h_min_edit.setPlaceholderText("선택 입력" if ko else "Optional")
        self._ent_grad_lbl.setText("성장률 (Gradation)" if ko else "Growth rate")
        self.entity_gradation_edit.setPlaceholderText("선택 입력" if ko else "Optional")
        self.add_entity_button.setText("파트·면 크기 규칙 추가" if ko else "Add Local Size Rule")

        # Feature Protection
        self.protection_enabled.setText("날카로운 모서리(Feature) 보존 사용" if ko else "Preserve sharp edges & entities")
        self._prot_angle_lbl.setText("날카로운 모서리 각도 (° < 180)" if ko else "Feature angle (°)")
        self._prot_locked_lbl.setText("고정할 형상 (차원:ID)" if ko else "Locked geometry (dim:ID)")
        self.protection_locked_edit.setPlaceholderText("예: 1:5, 2:3" if ko else "e.g. 1:5, 2:3")
        self.apply_protection_button.setText("형상 보존 적용" if ko else "Apply Guard")
        self.clear_protection_button.setText("해제" if ko else "Clear")

        self.rules_label.setText("적용된 국부 크기 규칙" if ko else "Applied local sizing rules")
        self.rules_table.setHorizontalHeaderLabels(
            ["규칙 유형", "적용 대상", "설정 값"] if ko else ["Rule", "Target", "Parameters"]
        )
        self.remove_selected_button.setText("선택 규칙 삭제" if ko else "Remove selected")
        self._refresh_table()


class MeshParametersDialog(QDialog):
    """Non-modal floating Mesh Parameters window hosting a roomy 2-column MeshControlsPanel."""

    controls_changed = Signal(object)
    applyAndPreviewRequested = Signal()

    def __init__(self, parent: QWidget | None = None, *, language: str | None = None, theme_mode: str | None = None):
        super().__init__(parent)
        self.setObjectName("meshParametersDialog")
        self.setModal(False)
        self.resize(780, 480)
        self.setMinimumSize(640, 410)

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        self.panel = MeshControlsPanel(self, language=language, theme_mode=theme_mode, layout_mode="dialog")
        root.addWidget(self.panel, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(2, 0, 2, 0)
        footer.setSpacing(6)
        footer.addStretch(1)
        self.apply_preview_button = QPushButton(self)
        self.apply_preview_button.setObjectName("primaryAction")
        self.close_button = QPushButton(self)
        footer.addWidget(self.apply_preview_button)
        footer.addWidget(self.close_button)
        root.addLayout(footer)

        self.panel.controls_changed.connect(self.controls_changed.emit)
        self.apply_preview_button.clicked.connect(self._on_apply_preview)
        self.close_button.clicked.connect(self.hide)
        self.apply_theme_mode(self.panel.theme_mode)
        self.apply_ui_language(self.panel.ui_language)
        self.hide()

    def _on_apply_preview(self) -> None:
        self.applyAndPreviewRequested.emit()
        parent = self.parentWidget()
        panel = getattr(parent, "mesh_candidate_panel", None) if parent is not None else None
        if panel is not None and panel.source.text().strip():
            panel.generate()

    def focus_tab(self, index: int) -> None:
        if 0 <= index < self.panel.rule_tabs.count():
            self.panel.rule_tabs.setCurrentIndex(index)

    def apply_theme_mode(self, mode: str) -> None:
        self.panel.apply_theme_mode(mode)
        self.setStyleSheet(build_stylesheet(self.panel.theme_mode))

    def apply_ui_language(self, lang: str) -> None:
        self.panel.apply_ui_language(lang)
        ko = self.panel.ui_language == "ko"
        self.setWindowTitle("상세 메시 옵션 — CourantPrep 2026" if ko else "Mesh parameters — CourantPrep 2026")
        self.apply_preview_button.setText("적용 후 미리보기" if ko else "Apply & preview")
        self.close_button.setText("닫기" if ko else "Close")

    def current_controls(self):
        return self.panel.current_controls()

    def to_dict(self) -> dict | None:
        return self.panel.to_dict()

    def set_controls(self, controls) -> None:
        self.panel.set_controls(controls)

    def __getattr__(self, name: str):
        panel = self.__dict__.get("panel")
        if panel is not None and hasattr(panel, name):
            return getattr(panel, name)
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")


class MeshControlsDock(QDockWidget):
    """Dock wrapper kept for backward compatibility; hosts MeshControlsPanel."""

    controls_changed = Signal(object)

    def __init__(self, parent: QWidget | None = None, *, language: str | None = None, theme_mode: str | None = None):
        super().__init__("Mesh parameters", parent)
        self.setObjectName("meshControlsDock")
        self.setMinimumWidth(160)
        self.setAllowedAreas(Qt.DockWidgetArea.AllDockWidgetAreas)
        self.panel = MeshControlsPanel(self, language=language, theme_mode=theme_mode)
        self.setWidget(self.panel)
        self.panel.controls_changed.connect(self.controls_changed.emit)
        self.apply_ui_language(self.panel.ui_language)

    def apply_theme_mode(self, mode: str) -> None:
        self.panel.apply_theme_mode(mode)

    def apply_ui_language(self, lang: str) -> None:
        self.panel.apply_ui_language(lang)
        self.setWindowTitle("상세 메시 옵션" if self.panel.ui_language == "ko" else "Mesh parameters")

    def current_controls(self):
        return self.panel.current_controls()

    def to_dict(self) -> dict | None:
        return self.panel.to_dict()

    def set_controls(self, controls) -> None:
        self.panel.set_controls(controls)

    def __getattr__(self, name: str):
        panel = self.__dict__.get("panel")
        if panel is not None and hasattr(panel, name):
            return getattr(panel, name)
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")
