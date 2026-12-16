"""Native Prep workspace: commands, model navigation and contextual inspection.

This is the new visual construction layer. The host's PrepController supplies
actions and guarded editing callbacks; this module never submits model commands.

Replaces main_window.py at 40d8d913, construction lines 146–313. The property
projection is newly expressed here from the existing schema-binding behavior
(lines 418–441 and 498–579). Labels and units follow provider schemas; commit
timing follows the retained controller.
"""

from collections.abc import Mapping
from dataclasses import replace

from PySide6.QtCore import QEvent, QObject, QSignalBlocker, QSize, Qt
from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu,
    QProgressBar, QPushButton, QScrollArea, QSizePolicy,
    QSplitter, QStackedWidget, QTabBar, QTableWidget, QTableWidgetItem, QTabWidget, QToolBar, QToolButton, QTreeWidget, QVBoxLayout, QWidget,
)

from .design import build_stylesheet
from .shell import ViewportFrame, create_dock
from .widgets import CurvePlot, CurveTable, ModelTree, PropertyEditor, VectorEdit
from .widgets.card_source import CardSourceEditor
from .native_commands import menu_sections, ribbon_modes
from ..application.rad_provider import display_title


_EN_TREE_HEADERS = ["Name", "Type", "Card", "Visible", "Color"]
_KO_TREE_HEADERS = ["이름", "유형", "카드", "표시", "색상"]

_KO_TREE_GROUPS = {
    "Parts": "파트",
    "Materials": "재료",
    "Properties": "단면 속성",
    "Groups": "집합",
    "Constraints": "경계 조건",
    "Contacts": "접촉",
    "Loads": "하중",
    "Initial conditions": "초기 조건",
    "Curves": "곡선",
    "Nodes": "절점",
    "Elements": "요소",
    "Other cards": "기타 카드",
}

_KO_PROPERTY_GROUPS = {
    "Properties": "속성",
    "Part assignment": "파트 할당",
}

_KO_PROPERTY_LABELS = {
    "Native part ID": "파트 ID",
    "Displayed elements": "표시 요소 수",
    "Mesh status": "메시 상태",
    "Material": "재료",
    "Section": "단면 속성",
    "Density": "밀도",
    "Young's modulus": "탄성계수",
    "Poisson's ratio": "푸아송 비",
    "Friction coefficient": "마찰 계수",
    "Friction function scale": "마찰 함수 배율",
    "Shell thickness": "셸 두께",
    "Initial velocity": "초기 속도",
    "Curve points": "곡선 데이터 점",
    "Node group": "절점 집합",
    "Secondary node group": "종속 절점 집합",
    "Main shell surface": "주 셸 표면",
    "Coordinate system": "좌표계",
    "Direction": "방향",
    "Load curve": "하중 곡선",
    "Load scale at each node": "절점당 하중 배율",
    "Fixed translations": "병진 구속",
    "Fixed rotations": "회전 구속",
    "Translation X fixed": "X 병진 구속",
    "Translation Y fixed": "Y 병진 구속",
    "Translation Z fixed": "Z 병진 구속",
    "Rotation X fixed": "X 회전 구속",
    "Rotation Y fixed": "Y 회전 구속",
    "Rotation Z fixed": "Z 회전 구속",
    "Origin": "원점",
    "Local Y direction": "국소 Y축 방향",
    "Local Z direction": "국소 Z축 방향",
    "Native node IDs": "절점 ID 목록",
    "Element members": "요소 멤버",
    "Target relationship": "대상 연결 상태",
    "Target mechanical fields": "대상 역학 필드",
    "Name": "이름",
    "ID (0 = automatic)": "고유 ID (0=자동)",
    "Material law": "재료 키워드",
    "Element formulation": "요소 정식화",
    "Initial yield stress": "초기 항복 응력 (a)",
    "Hardening coefficient": "경화 계수 (b)",
    "Hardening exponent": "경화 지수 (n)",
    "Plastic strain limit (0 uses solver default)": "소성 변형률 한계 (εp,max)",
    "Stress limit (0 uses solver default)": "최대 응력 한계 (σmax0)",
    "Strain-rate coefficient": "변형률 속도 계수 (c)",
    "Reference strain rate": "기준 변형률 속도 (ε̇0)",
    "Thermal softening exponent (0 uses solver default)": "열 연화 지수 (m)",
    "Melting temperature (0 uses solver default)": "용융 온도 (Tmelt)",
    "Volumetric heat capacity": "체적 열용량 (ρ·Cp)",
    "Reference temperature (0 uses solver default)": "기준 온도 (Tr)",
}

_KO_UNIT_KEYS = {
    "mass": "질량",
    "length": "길이",
    "time": "시간",
}


def _localize_property_spec_ko(spec):
    label = _KO_PROPERTY_LABELS.get(spec.label, spec.label)
    group = _KO_PROPERTY_GROUPS.get(spec.group, spec.group)
    unit = "입력 덱" if spec.unit == "input deck" else spec.unit
    choice_labels = spec.choice_labels
    if choice_labels:
        translated = list(choice_labels)
        if translated[0] == "Select an object":
            translated[0] = "객체 선택"
        elif translated[0] == "Global Cartesian":
            translated[0] = "전역 직교 좌표계"
        choice_labels = tuple(translated)
    return replace(spec, label=label, group=group, unit=unit, choice_labels=choice_labels)


class _SelectionTypeMenu(QObject):
    """Keep a menu route to the toolbar's one selection-mode control.

    Qt toolbar overflow does not reliably expose embedded combo widgets. The
    menu remains usable when the model-view toolbar is narrower than its items.
    """

    def __init__(self, combo, menu):
        super().__init__(menu)
        self.combo = combo
        self.menu = menu
        self.group = QActionGroup(menu)
        self.group.setExclusive(True)
        self.actions = []
        for index, (label, key) in enumerate((("Elements", "element"), ("Nodes", "node"))):
            action = menu.addAction(label)
            action.setObjectName("view.selection." + key)
            action.setCheckable(True)
            action.setData(index)
            self.group.addAction(action)
            self.actions.append(action)
        self.group.triggered.connect(lambda action: combo.setCurrentIndex(action.data()))
        combo.currentIndexChanged.connect(self._sync_checked)
        combo.installEventFilter(self)
        self._sync_checked(combo.currentIndex())
        self._sync_enabled()

    def _sync_checked(self, index):
        if 0 <= index < len(self.actions):
            self.actions[index].setChecked(True)

    def _sync_enabled(self):
        self.menu.setEnabled(self.combo.isEnabled())
        self.group.setEnabled(self.combo.isEnabled())

    def eventFilter(self, watched, event):
        if watched is self.combo and event.type() == QEvent.Type.EnabledChange:
            self._sync_enabled()
        return False


class _ViewToolbarResponsiveFilter(QObject):
    """Switch bottom view toolbar to compact icon-only when viewport width is narrow."""

    def __init__(self, frame, toolbar):
        super().__init__(frame)
        self.frame = frame
        self.toolbar = toolbar

    def eventFilter(self, watched, event):
        if watched is self.frame and event.type() == QEvent.Type.Resize:
            narrow = self.frame.width() < 560
            style = (
                Qt.ToolButtonStyle.ToolButtonIconOnly
                if narrow
                else Qt.ToolButtonStyle.ToolButtonTextBesideIcon
            )
            if self.toolbar.toolButtonStyle() != style:
                self.toolbar.setToolButtonStyle(style)
        return False


class PrepWorkspace:
    """Qt presentation mixed into MainWindow; keeps the host's public UI handles."""

    def build_workspace(self, *, enable_viewport):
        self.setObjectName("caelabPrepWindow")
        self.setWindowTitle("CourantPrep 2026")
        self.resize(1440, 900)
        self.setMinimumSize(850, 550)
        self.setStyleSheet(build_stylesheet(getattr(self, "theme_mode", "light")))
        self.setDockOptions(self.DockOption.AllowTabbedDocks | self.DockOption.AllowNestedDocks)

        self._install_command_surfaces()
        self._install_model_view(enable_viewport)
        self._install_navigation()
        self._install_inspector()
        self._install_notices()
        self._install_mesh_docks()
        self._install_status()
        self.splitDockWidget(self.model_dock, self.properties_dock, Qt.Orientation.Vertical)
        self.resizeDocks([self.model_dock], [320], Qt.Orientation.Horizontal)
        self.resizeDocks([self.model_dock, self.properties_dock], [380, 320], Qt.Orientation.Vertical)
        self.resizeDocks([self.messages_dock], [125], Qt.Orientation.Vertical)

    def _install_command_surfaces(self):
        self.command_menus = {}
        self._command_menu_buttons = {}
        for name, sections in menu_sections(self):
            if name in ("&Model", "&Conditions") and self.presentation not in (None, "beidprep"):
                continue
            menu = QMenu(name, self.menuBar())
            self.command_menus[name.replace("&", "")] = menu
            self.menuBar().addMenu(menu)
            for index, actions in enumerate(sections):
                if index:
                    menu.addSeparator()
                menu.addActions(actions)
            if name == "&View":
                self._view_menu = menu
                menu.addSeparator()

        bar = QToolBar("Document", self)
        self.document_toolbar = bar
        bar.setObjectName("documentToolbar")
        bar.setMovable(False)
        bar.setIconSize(QSize(16, 16))
        bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.addToolBar(bar)
        for action, label in ((self.open_rad_action, "Open deck"), (self.save_action, "Save"),
                              (self.export_action, "Export")):
            action.setIconText(label)
            bar.addAction(action)
        open_button = bar.widgetForAction(self.open_rad_action)
        open_menu = QMenu(open_button)
        open_menu.addActions([self.open_rad_action, self.open_project_action])
        open_button.setMenu(open_menu)
        open_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        bar.addSeparator()
        bar.addActions([self.undo_action, self.redo_action])
        if self.presentation in (None, "beidprep"):
            bar.addSeparator()
            for title, primary in (("Model", self.modeling.actions["material.create"]),
                                   ("Mesh", self.mesh_workflow.mesh_action),
                                   ("Conditions", self.modeling.actions["constraint.create"])):
                button = QToolButton(bar)
                button.setIcon(primary.icon())
                button.setText(title)
                button.setAccessibleName(title + " commands")
                button.setToolTip(title + " commands")
                button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
                button.setMenu(self.command_menus[title])
                self._command_menu_buttons[title] = (button, primary)
                bar.addWidget(button)
            bar.addSeparator()
            self.prep_mode_tabs = QTabBar(bar)
            self.prep_mode_tabs.setObjectName("prepModeTabs")
            self.prep_mode_tabs.setExpanding(False)
            self.prep_mode_tabs.setDrawBase(False)
            self.prep_mode_tabs.setUsesScrollButtons(True)
            self.prep_mode_tabs.setMinimumWidth(120)
            self.prep_mode_tabs.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            self._ribbon_modes = ribbon_modes(self)
            for _key, en_title, _ko_title, _actions in self._ribbon_modes:
                self.prep_mode_tabs.addTab(en_title)
            bar.addWidget(self.prep_mode_tabs)
            self.addToolBarBreak(Qt.ToolBarArea.TopToolBarArea)
            ctx_bar = QToolBar("Context commands", self)
            ctx_bar.setObjectName("prepContextBar")
            ctx_bar.setMovable(False)
            ctx_bar.setFloatable(False)
            ctx_bar.setIconSize(QSize(16, 16))
            ctx_bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            self.addToolBar(Qt.ToolBarArea.TopToolBarArea, ctx_bar)
            self.prep_context_bar = ctx_bar
            self.prep_mode_tabs.currentChanged.connect(self._populate_prep_context_bar)
            self._populate_prep_context_bar(0)
        else:
            spacer = QWidget()
            spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            bar.addWidget(spacer)
        self.document_state = QLabel()
        self.document_state.setObjectName("documentState")
        self.document_state.setContentsMargins(8, 0, 12, 0)

    def _populate_prep_context_bar(self, index: int) -> None:
        bar = getattr(self, "prep_context_bar", None)
        modes = getattr(self, "_ribbon_modes", ())
        if bar is None or not modes:
            return
        idx = max(0, min(int(index), len(modes) - 1))
        bar.clear()
        _key, _en_title, _ko_title, actions = modes[idx]
        for action in actions:
            bar.addAction(action)

    def _install_model_view(self, enabled):
        from .viewport import ViewportInspectionBar

        self.viewport = None
        self._candidate_preview = None
        failure = ""
        if enabled:
            try:
                from .viewport import MeshViewport
                self.viewport = MeshViewport(self)
            except Exception as exc:
                failure = str(exc)
        if self.viewport is not None:
            content = self.viewport
            content.entityPicked.connect(self._entity_picked)
            content.diagnostic.connect(self._viewport_diagnostic)
        else:
            content = QLabel("3D viewer unavailable" if failure else "3D viewer disabled for this session")
            content.setAlignment(Qt.AlignmentFlag.AlignCenter)
            content.setWordWrap(True)
            content.setToolTip(failure)
            self._viewport_placeholder = content

        self.viewport_inspection_bar = ViewportInspectionBar(
            self.viewport,
            self,
            language=getattr(self, "ui_language", "en"),
            theme_mode=getattr(self, "theme_mode", "light"),
        )
        self.viewport_frame = ViewportFrame(content, "Model")
        self.viewport_frame.title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.viewport_frame.context.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Preferred)
        view_bar = self._view_commands()
        self.viewport_frame.header.addWidget(view_bar)
        self._view_toolbar_filter = _ViewToolbarResponsiveFilter(self.viewport_frame, view_bar)
        self.viewport_frame.installEventFilter(self._view_toolbar_filter)
        self.viewport_frame.layout().insertWidget(1, self.viewport_inspection_bar)
        self.setCentralWidget(self.viewport_frame)
        self._last_docked_inspector_mode = "below"
        self._inspector_layout_mode = "beside" if getattr(self, "presentation", None) == "beidprep" else "below"

    def preview_candidate_mesh(self, candidate, *, title: str | None = None, reset_camera: bool = True) -> dict:
        """Display an unapplied hybrid/revolved/structured candidate in the workspace 3D view."""
        if isinstance(candidate, Mapping) and "points" in candidate and "cells" in candidate:
            projection = dict(candidate)
        else:
            from .mesh_workflow import candidate_projection
            projection = candidate_projection(candidate)
        self._candidate_preview = {"projection": projection, "title": title}
        self._present_candidate_preview(reset_camera=reset_camera)
        return projection

    def clear_candidate_preview(self) -> None:
        self._candidate_preview = None
        self.refresh_document(rebuild_viewport=True)
        if hasattr(self, "mesh_micro_panel"):
            self.mesh_micro_panel.sync_status()

    def _present_candidate_preview(self, *, reset_camera: bool = False) -> None:
        preview = getattr(self, "_candidate_preview", None)
        if not preview:
            return
        projection = preview["projection"]
        ko = getattr(self, "ui_language", "en") == "ko"
        title = preview.get("title") or ("후보 메시 미리보기" if ko else "Candidate mesh preview")
        self.viewport_frame.title.setText(str(title))
        self.viewport_frame.title.setToolTip(str(title))
        self.viewport_frame.context.setText(
            "미리보기 전용 — 모델 미변경" if ko else "Preview only — model unchanged"
        )
        node_count = len(projection.get("node_ids", ()))
        elem_count = len(projection.get("cells", ()))
        if ko:
            self._counts.setText(f"절점 {node_count:,}개  ·  요소 {elem_count:,}개")
        else:
            self._counts.setText(f"{node_count:,} nodes  ·  {elem_count:,} elements")
        if self.viewport is not None:
            self.viewport.setEnabled(True)
            self.viewport.set_mesh(projection, reset_camera=reset_camera)
            for action in (self.fit_action, self.iso_action, self.edges_action, *self.standard_view_actions):
                action.setEnabled(True)
            self.pick_mode.setEnabled(True)
        if hasattr(self, "viewport_inspection_bar"):
            self.viewport_inspection_bar.bind_viewport(self.viewport)
        if hasattr(self, "mesh_micro_panel"):
            self.mesh_micro_panel.sync_status()

    def _view_commands(self):
        bar = QToolBar("Model view", self)
        self._model_view_toolbar = bar
        bar.setObjectName("modelViewCommands")
        bar.setIconSize(QSize(16, 16))
        bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        for action, label in ((self.fit_action, "Fit"), (self.iso_action, "Isometric"),
                              (self.edges_action, "Edges")):
            action.setIconText(label)
            bar.addAction(action)
        orientation = bar.widgetForAction(self.iso_action)
        views = QMenu(orientation)
        views.addActions([self.iso_action, *self.standard_view_actions])
        orientation.setMenu(views)
        orientation.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        bar.addSeparator()
        for action, label in ((self.fit_selected_action, "Fit selection"),
                              (self.hide_selected_action, "Hide"), (self.isolate_action, "Isolate"),
                              (self.show_all_action, "Show all")):
            action.setIconText(label)
            bar.addAction(action)
        bar.addSeparator()
        self.pick_mode = QComboBox()
        self.pick_mode.setObjectName("pickMode")
        self.pick_mode.setAccessibleName("Mesh selection type")
        self.pick_mode.addItems(["Elements", "Nodes"])
        self.pick_mode.currentIndexChanged.connect(self._pick_mode_changed)
        bar.addWidget(self.pick_mode)
        self.selection_type_menu = self._view_menu.addMenu("Selection type")
        self.selection_type_menu.setObjectName("selectionTypeMenu")
        self._selection_type_menu = _SelectionTypeMenu(self.pick_mode, self.selection_type_menu)
        self._view_menu.addSeparator()
        self.dark_theme_action = self._view_menu.addAction("Dark theme")
        self.dark_theme_action.setObjectName("view.dark_theme")
        self.dark_theme_action.setCheckable(True)
        self.dark_theme_action.toggled.connect(
            lambda checked: getattr(self, "apply_theme_mode", lambda *_, **__: None)("dark" if checked else "light", persist=True)
        )
        self.korean_ui_action = self._view_menu.addAction("Korean UI")
        self.korean_ui_action.setObjectName("view.korean_ui")
        self.korean_ui_action.setCheckable(True)
        self.korean_ui_action.toggled.connect(
            lambda checked: getattr(self, "apply_ui_language", lambda *_: None)("ko" if checked else "en")
        )
        self._view_menu.addSeparator()
        self.inspector_layout_menu = self._view_menu.addMenu("Inspector layout")
        self.inspector_layout_menu.setObjectName("inspectorLayoutMenu")
        self._inspector_layout_group = QActionGroup(self.inspector_layout_menu)
        self._inspector_layout_group.setExclusive(True)
        self.inspector_below_action = self.inspector_layout_menu.addAction("Below model tree (Default)")
        self.inspector_below_action.setObjectName("view.inspector_below")
        self.inspector_below_action.setCheckable(True)
        self.inspector_below_action.setData("below")
        self.inspector_beside_action = self.inspector_layout_menu.addAction("Beside model tree (2-column)")
        self.inspector_beside_action.setObjectName("view.inspector_beside")
        self.inspector_beside_action.setCheckable(True)
        self.inspector_beside_action.setData("beside")
        self.inspector_floating_action = self.inspector_layout_menu.addAction("Floating window")
        self.inspector_floating_action.setObjectName("view.inspector_floating")
        self.inspector_floating_action.setCheckable(True)
        self.inspector_floating_action.setData("floating")
        for act in (self.inspector_below_action, self.inspector_beside_action, self.inspector_floating_action):
            self._inspector_layout_group.addAction(act)
        self.inspector_below_action.setChecked(True)
        self._inspector_layout_group.triggered.connect(lambda act: self.set_inspector_layout(str(act.data())))
        self._view_menu.addSeparator()
        return bar

    def _install_navigation(self):
        browser = QWidget()
        browser.setObjectName("modelBrowser")
        layout = QVBoxLayout(browser)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.browser_tabs = QTabWidget(browser)
        self.browser_tabs.setObjectName("modelBrowserTabs")
        self.browser_tabs.setDocumentMode(True)

        # Tab 0: Model tree + filter
        model_page = QWidget(self.browser_tabs)
        model_lay = QVBoxLayout(model_page)
        model_lay.setContentsMargins(0, 0, 0, 0)
        model_lay.setSpacing(0)
        self.model_filter = QLineEdit(model_page)
        self.model_filter.setObjectName("modelFilter")
        self.model_filter.setAccessibleName("Filter model objects")
        self.model_filter.setPlaceholderText("Filter model objects")
        self.model_filter.setClearButtonEnabled(True)
        self.model_filter.textChanged.connect(self._filter_model)
        self.model_tree = ModelTree()
        self.model_tree.setSelectionMode(ModelTree.SelectionMode.ExtendedSelection)
        self.model_tree.model().setHorizontalHeaderLabels(list(_EN_TREE_HEADERS))
        self.model_tree.setColumnHidden(1, True)
        self.model_tree.setColumnHidden(2, False)
        self.model_tree.nodeSelected.connect(self._card_selected)
        self.model_tree.selectedRefsChanged.connect(self._objects_selected)
        self.model_tree.visibilityRequested.connect(self._tree_visibility_requested)
        self.model_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.model_tree.customContextMenuRequested.connect(self._model_context_menu)
        model_lay.addWidget(self.model_filter)
        model_lay.addWidget(self.model_tree, 1)
        self.browser_tabs.addTab(model_page, "Model")

        # Tab 1: Local mesh sizing rules summary synced live with MeshParametersDialog
        rules_page = QWidget(self.browser_tabs)
        rules_lay = QVBoxLayout(rules_page)
        rules_lay.setContentsMargins(4, 4, 4, 4)
        rules_lay.setSpacing(4)
        self.local_rules_table = QTableWidget(0, 3, rules_page)
        self.local_rules_table.setObjectName("browserLocalRules")
        self.local_rules_table.setHorizontalHeaderLabels(["Rule", "Target", "Parameters"])
        self.local_rules_table.verticalHeader().hide()
        self.local_rules_table.verticalHeader().setDefaultSectionSize(22)
        self.local_rules_table.horizontalHeader().setStretchLastSection(True)
        self.local_rules_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.local_rules_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.local_rules_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.local_rules_table.setAlternatingRowColors(True)
        self.local_rules_table.doubleClicked.connect(self._browser_rule_activated)
        rules_lay.addWidget(self.local_rules_table, 1)
        rule_btns = QHBoxLayout()
        rule_btns.setContentsMargins(0, 0, 0, 0)
        rule_btns.setSpacing(4)
        self.browser_edit_rules_button = QPushButton("Parameters…", rules_page)
        self.browser_edit_rules_button.setObjectName("browserEditRulesButton")
        self.browser_edit_rules_button.clicked.connect(lambda: self.open_mesh_controls())
        self.browser_clear_rules_button = QPushButton("Clear", rules_page)
        self.browser_clear_rules_button.setObjectName("browserClearRulesButton")
        self.browser_clear_rules_button.setEnabled(False)
        self.browser_clear_rules_button.clicked.connect(
            lambda: self.mesh_controls_panel.clear_all() if hasattr(self, "mesh_controls_panel") else None
        )
        rule_btns.addWidget(self.browser_edit_rules_button, 1)
        rule_btns.addWidget(self.browser_clear_rules_button)
        rules_lay.addLayout(rule_btns)
        self.browser_tabs.addTab(rules_page, "Mesh rules")

        layout.addWidget(self.browser_tabs, 1)
        self.model_dock = create_dock(self, "modelDock", "Model browser", browser,
                                     Qt.DockWidgetArea.LeftDockWidgetArea, self._view_menu)
        self.model_dock.setMinimumWidth(260)
        self.model_dock.setMinimumHeight(180)

    def _model_context_menu(self, position):
        index = self.model_tree.indexAt(position)
        if index.isValid():
            ref = index.siblingAtColumn(0).data(Qt.ItemDataRole.UserRole)
            if ref is not None and ref not in self.model_tree.selected_refs():
                self.select_card(ref.object_id)
        self.modeling.refresh()
        menu = QMenu(self.model_tree)
        menu.addActions([self.hide_selected_action, self.isolate_action, self.show_all_action, self.fit_selected_action])
        menu.addSeparator()
        menu.addActions(list(self.modeling.actions.values()))
        menu.exec(self.model_tree.viewport().mapToGlobal(position))

    def _install_inspector(self):
        self.property_tabs = QTabWidget()
        self.property_tabs.setObjectName("inspectorTabs")
        properties = QWidget()
        properties.setObjectName("nativeProperties")
        layout = QVBoxLayout(properties)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.property_editor = PropertyEditor()
        self.property_title = self.property_editor.title
        self.property_subtitle = self.property_editor.subtitle
        self._form_host = self.property_editor
        self.apply_vector_button = QPushButton("Apply velocity")
        self.apply_vector_button.setObjectName("primaryAction")
        self.apply_vector_button.clicked.connect(self._apply_properties)
        self.curve_table = CurveTable(minimum_points=1, require_increasing_x=True)
        self.curve_table.pointsEdited.connect(self._commit_curve)
        self.curve_plot = CurvePlot()
        self.curve_table.bind_plot(self.curve_plot, commit=self._commit_curve,
                                   context=self._curve_edit_context, can_edit=self._curve_editable)
        self.units_note = QLabel()
        self.units_note.setObjectName("unitsNote")
        self.units_note.setWordWrap(True)
        self.units_note.setContentsMargins(8, 5, 8, 5)
        self.units_note.setToolTip("Input deck unit context; no unit conversion is applied.")
        self.target_role_selector = QComboBox()
        self.target_role_selector.setObjectName("conditionTargetRole")
        self.target_role_selector.setAccessibleName("Displayed condition target")
        self.target_role_selector.setToolTip("Choose which referenced geometry is highlighted in the 3D view")
        self.target_role_selector.currentIndexChanged.connect(self._condition_target_selected)
        action_bar = QWidget()
        action_bar.setObjectName("propertyActionBar")
        action_layout = QHBoxLayout(action_bar)
        action_layout.setContentsMargins(4, 2, 4, 2)
        action_layout.addStretch(1)
        action_layout.addWidget(self.apply_vector_button)
        layout.addWidget(self.target_role_selector)
        layout.addWidget(self.property_editor, 1)
        layout.addWidget(action_bar)
        layout.addWidget(self.curve_table)
        layout.addWidget(self.curve_plot, 1)
        layout.addWidget(self.units_note)
        form_scroll = QScrollArea()
        form_scroll.setFrameShape(QFrame.Shape.NoFrame)
        form_scroll.setWidgetResizable(True)
        form_scroll.setWidget(properties)
        self.card_source = CardSourceEditor()
        self.raw_source = self.card_source.editor
        self.card_source.editRequested.connect(self._begin_card_text)
        self.card_source.applyRequested.connect(self._apply_card_text)
        self.card_source.cancelRequested.connect(self._cancel_card_text)
        self.property_tabs.addTab(form_scroll, "Properties")
        self.property_tabs.addTab(self.card_source, "Card source")
        self.inspector_stack = QStackedWidget()
        self.inspector_stack.addWidget(self.property_tabs)
        self.modeling.mount(self.inspector_stack)
        self.properties_dock = create_dock(self, "propertiesDock", "Inspector", self.inspector_stack,
                                          Qt.DockWidgetArea.LeftDockWidgetArea, self._view_menu)
        self.properties_dock.setMinimumWidth(260)
        self.properties_dock.setMinimumHeight(290)
        self.properties_dock.topLevelChanged.connect(self._on_properties_dock_top_level_changed)
        self._clear_form()

    def _install_notices(self):
        self.messages = QTreeWidget()
        self.messages.setObjectName("messages")
        self.messages.setAccessibleName("Document and operation messages")
        self.messages.setHeaderLabels(["Level", "Message"])
        self.messages.setRootIsDecorated(False)
        self.messages.setWordWrap(True)
        self.messages.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.messages.header().setStretchLastSection(True)
        self.messages_dock = create_dock(self, "messagesDock", "Messages", self.messages,
                                        Qt.DockWidgetArea.BottomDockWidgetArea, self._view_menu)

    def _install_mesh_docks(self):
        from .design import build_stylesheet
        from .mesh_controls_dock import MeshParametersDialog
        from .mesh_micro_panel import MeshMicroPanel
        from .mesh_workflow import MeshCandidatePanel
        from .quality_repair_dock import QualityRepairDialog

        lang = getattr(self, "ui_language", "en")
        theme = getattr(self, "theme_mode", "dark")

        self.mesh_parameters_dialog = MeshParametersDialog(self, language=lang, theme_mode=theme)
        self.mesh_controls_dock = self.mesh_parameters_dialog
        self.mesh_controls_panel = self.mesh_parameters_dialog.panel

        self.mesh_candidate_panel = MeshCandidatePanel(
            self.session,
            self,
            viewport=self.viewport,
            host=self,
            language=lang,
            theme_mode=theme,
            initial_source_kind="general_mesher",
            docked=True,
            controls_provider=self.mesh_parameters_dialog.current_controls,
        )
        cand_dialog = QDialog(self)
        cand_dialog.setObjectName("meshCandidateDialog")
        cand_dialog.setModal(False)
        cand_dialog.resize(620, 620)
        cand_dialog.setMinimumSize(480, 440)
        cand_dialog.setWindowTitle("후보 비교 · 생성 패널 — CourantPrep 2026" if lang == "ko" else "Mesh candidate & comparison — CourantPrep 2026")
        cand_dialog.setStyleSheet(build_stylesheet(theme))
        cand_lay = QVBoxLayout(cand_dialog)
        cand_lay.setContentsMargins(6, 6, 6, 6)
        cand_lay.setSpacing(6)
        cand_lay.addWidget(self.mesh_candidate_panel, 1)
        cand_footer = QHBoxLayout()
        cand_footer.setContentsMargins(2, 0, 2, 0)
        cand_footer.addStretch(1)
        self._candidate_dialog_close = QPushButton("닫기" if lang == "ko" else "Close", cand_dialog)
        self._candidate_dialog_close.clicked.connect(cand_dialog.hide)
        cand_footer.addWidget(self._candidate_dialog_close)
        cand_lay.addLayout(cand_footer)
        self.mesh_candidate_dialog = cand_dialog
        self.mesh_candidate_dock = cand_dialog
        cand_dialog.hide()

        self.mesh_micro_panel = MeshMicroPanel(
            self,
            candidate_panel=self.mesh_candidate_panel,
            controls_panel=self.mesh_controls_panel,
            language=lang,
            theme_mode=theme,
            parent=self.viewport_frame,
            anchor_widget=self.viewport_inspection_bar,
        )

        self.quality_repair_dialog = QualityRepairDialog(
            self.session,
            self,
            viewport=self.viewport,
            host=self,
            language=lang,
            theme_mode=theme,
        )
        self.quality_repair_dock = self.quality_repair_dialog
        self.quality_repair_panel = self.quality_repair_dialog.panel

        self.mesh_controls_panel.controls_changed.connect(self.mesh_candidate_panel.refresh_controls_badge)
        self.mesh_controls_panel.controls_changed.connect(self._sync_browser_local_rules)
        self.mesh_candidate_panel.candidateStateChanged.connect(self.mesh_micro_panel.sync_status)
        self.mesh_candidate_panel.closeRequested.connect(self.mesh_candidate_dialog.hide)

        self.view_micro_panel_action = self._view_menu.addAction("Mesh generate overlay")
        self.view_micro_panel_action.setObjectName("view.mesh_micro_panel")
        self.view_micro_panel_action.triggered.connect(lambda: self.open_mesh_micro_panel())
        self.view_parameters_action = self._view_menu.addAction("Mesh parameters…")
        self.view_parameters_action.setObjectName("view.mesh_parameters")
        self.view_parameters_action.triggered.connect(lambda: self.open_mesh_controls())
        self.view_quality_action = self._view_menu.addAction("Quality check & repair…")
        self.view_quality_action.setObjectName("view.quality_repair")
        self.view_quality_action.triggered.connect(lambda: self.open_quality_repair())

        self._sync_browser_local_rules()

    def _browser_rule_activated(self, index) -> None:
        if not hasattr(self, "mesh_controls_panel") or not index.isValid():
            self.open_mesh_controls()
            return
        rule_index = getattr(self.mesh_controls_panel, "_rule_index", ())
        row = index.row()
        tab_map = {"edge": 0, "washer": 1, "curvature": 2, "entity": 3, "protection": 4}
        tab_idx = tab_map.get(rule_index[row][0], 0) if 0 <= row < len(rule_index) else None
        self.open_mesh_controls(tab_index=tab_idx)

    def _sync_browser_local_rules(self, *_args) -> None:
        if not hasattr(self, "local_rules_table") or not hasattr(self, "mesh_controls_panel"):
            return
        src_table = self.mesh_controls_panel.rules_table
        n_rows = src_table.rowCount()
        self.local_rules_table.setRowCount(n_rows)
        for r in range(n_rows):
            for c in range(3):
                src_item = src_table.item(r, c)
                txt = src_item.text() if src_item is not None else ""
                item = QTableWidgetItem(txt)
                item.setToolTip(txt)
                self.local_rules_table.setItem(r, c, item)
        self.local_rules_table.resizeColumnsToContents()
        ko = getattr(self, "ui_language", "en") == "ko"
        base = "국부 메시" if ko else "Mesh rules"
        self.browser_tabs.setTabText(1, f"{base} ({n_rows})" if n_rows else base)
        self.browser_clear_rules_button.setEnabled(n_rows > 0)

    def _on_properties_dock_top_level_changed(self, floating: bool) -> None:
        if getattr(self, "_changing_inspector_layout", False):
            return
        if floating:
            self._inspector_layout_mode = "floating"
            self._sync_inspector_layout_actions("floating")
        else:
            mode = getattr(self, "_last_docked_inspector_mode", "below")
            self._inspector_layout_mode = mode
            self._sync_inspector_layout_actions(mode)

    def _sync_inspector_layout_actions(self, mode: str) -> None:
        for act, key in (
            (getattr(self, "inspector_below_action", None), "below"),
            (getattr(self, "inspector_beside_action", None), "beside"),
            (getattr(self, "inspector_floating_action", None), "floating"),
        ):
            if act is not None:
                with QSignalBlocker(act):
                    act.setChecked(key == mode)

    def set_inspector_layout(self, mode: str, *, _initial: bool = False) -> None:
        target = str(mode or "below").strip().lower()
        if target not in ("below", "beside", "floating"):
            target = "below"
        self._inspector_layout_mode = target
        if target in ("below", "beside"):
            self._last_docked_inspector_mode = target
        self._sync_inspector_layout_actions(target)

        self._changing_inspector_layout = True
        try:
            if target == "below":
                self.properties_dock.setFloating(False)
                self.removeDockWidget(self.properties_dock)
                self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.properties_dock)
                self.splitDockWidget(self.model_dock, self.properties_dock, Qt.Orientation.Vertical)
                self.properties_dock.show()
            elif target == "beside":
                self.properties_dock.setFloating(False)
                self.removeDockWidget(self.properties_dock)
                self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.properties_dock)
                self.splitDockWidget(self.model_dock, self.properties_dock, Qt.Orientation.Horizontal)
                self.properties_dock.show()
            else:
                self.properties_dock.show()
                self.properties_dock.setFloating(True)
                self.properties_dock.resize(360, max(440, min(580, self.height() - 160)))
                self.properties_dock.raise_()
        finally:
            self._changing_inspector_layout = False

        if target in ("below", "beside"):
            self._sizing_initial_sidebar = _initial
            try:
                self._size_initial_sidebar()
            finally:
                self._sizing_initial_sidebar = False

    def open_mesh_micro_panel(self, *, source_kind: str | None = "general_mesher"):
        if source_kind is not None and hasattr(self, "mesh_candidate_panel"):
            idx = self.mesh_candidate_panel.source_kind.findData(source_kind)
            if idx >= 0 and self.mesh_candidate_panel.source_kind.currentIndex() != idx:
                self.mesh_candidate_panel.source_kind.setCurrentIndex(idx)
        self.mesh_micro_panel.show()
        self.mesh_micro_panel.reposition()
        self.mesh_micro_panel.raise_()
        return self.mesh_micro_panel

    def open_mesh_candidate_dock(self, *, source_kind: str | None = "general_mesher"):
        if source_kind is not None:
            idx = self.mesh_candidate_panel.source_kind.findData(source_kind)
            if idx >= 0 and self.mesh_candidate_panel.source_kind.currentIndex() != idx:
                self.mesh_candidate_panel.source_kind.setCurrentIndex(idx)
        self.mesh_candidate_dialog.show()
        self.mesh_candidate_dialog.raise_()
        return self.mesh_candidate_dialog

    def open_mesh_controls(self, *, tab_index: int | None = None):
        if tab_index is not None:
            self.mesh_parameters_dialog.focus_tab(int(tab_index))
        self.mesh_parameters_dialog.show()
        self.mesh_parameters_dialog.raise_()
        return self.mesh_parameters_dialog

    def open_quality_repair(self):
        self.quality_repair_dialog.refresh_from_host(force=False)
        self.quality_repair_dialog.show()
        self.quality_repair_dialog.raise_()
        return self.quality_repair_dialog

    def _install_status(self):
        self.statusBar().addPermanentWidget(self.document_state)
        self._counts = QLabel()
        self._counts.setContentsMargins(8, 0, 10, 0)
        self._progress = QProgressBar()
        self._progress.setRange(0, 0)
        self._progress.setMaximumWidth(160)
        self._progress.hide()
        self.statusBar().addPermanentWidget(self._progress)
        self.statusBar().addPermanentWidget(self._counts)

    def _present_document(self, summary):
        self._last_document_summary = dict(summary)
        ko = getattr(self, "ui_language", "en") == "ko"
        name = str(summary.get("name") or ("제목 없음" if ko else "Untitled"))
        self.setWindowTitle(f"CourantPrep 2026 — {name}{' *' if summary.get('dirty') else ''}")
        self.viewport_frame.title.setText(name if summary.get("document_id") else ("모델" if ko else "Model"))
        self.viewport_frame.title.setToolTip(name)
        self.viewport_frame.context.setText("" if summary.get("document_id") else ("덱 또는 프로젝트 열기" if ko else "Open a deck or project"))
        self.document_state.setText(("저장되지 않은 변경" if ko else "Unsaved changes") if summary.get("dirty") else "")
        self.document_state.setVisible(bool(summary.get("dirty")))
        self._counts.setToolTip("OpenRadioss model" if summary.get("document_id") else "")
        if ko:
            self._counts.setText(f"절점 {summary.get('node_count', 0):,}개  ·  요소 {summary.get('element_count', 0):,}개")
        else:
            self._counts.setText(f"{summary.get('node_count', 0):,} nodes  ·  {summary.get('element_count', 0):,} elements")
        self.messages.clear()
        for diagnostic in summary.get("diagnostics", ()):
            if isinstance(diagnostic, dict):
                level = str(diagnostic.get("severity", diagnostic.get("level", "Info"))).title()
                text = str(diagnostic.get("message", diagnostic))
            else:
                level, text = "Info", str(diagnostic)
            self._append_message(text, level)
            if level.casefold() in ("warning", "error"):
                self.messages_dock.show()

    def _present_command_priority(self, *, open_primary, save_primary):
        for action, primary in ((self.open_rad_action, open_primary), (self.save_action, save_primary)):
            action.setProperty("primaryCommand", primary)
            for button in self.document_toolbar.findChildren(QToolButton):
                if button.defaultAction() is action and button.property("primaryCommand") != primary:
                    button.setProperty("primaryCommand", primary)
                    button.style().unpolish(button)
                    button.style().polish(button)
                    button.update()

    def _size_initial_sidebar(self):
        mode = getattr(self, "_inspector_layout_mode", "below")
        width = max(800, self.width())
        height = max(480, self.height())
        if getattr(self, "presentation", None) is None and mode == "below":
            col_w = max(290, min(340, round(width * 0.22)))
            avail_h = max(440, height - 110)
            prop_h = max(300, round(avail_h * 0.45)) if height <= 720 else max(310, round(avail_h * 0.44))
            model_h = max(180, avail_h - prop_h)
            self.resizeDocks([self.model_dock], [col_w], Qt.Orientation.Horizontal)
            self.resizeDocks([self.model_dock, self.properties_dock], [model_h, prop_h], Qt.Orientation.Vertical)
            return
        if getattr(self, "presentation", None) is None and mode == "floating":
            col_w = max(290, min(340, round(width * 0.22)))
            self.resizeDocks([self.model_dock], [col_w], Qt.Orientation.Horizontal)
            return
        if hasattr(self, "reference_adapter"):
            if (getattr(self, "ui_language", "en") == "ko" or mode == "beside") and (self.presentation or "beidprep") == "beidprep":
                if getattr(self, "ui_language", "en") == "ko":
                    tree_width = max(260, min(360, round(width * 0.19)))
                    prop_width = max(260, round(width * 0.185))
                else:
                    tree_width = max(250, min(340, round(width * 0.18)))
                    prop_width = max(240, round(width * 0.16))
                self.resizeDocks([self.model_dock, self.properties_dock], [tree_width, prop_width], Qt.Orientation.Horizontal)
                return
            self.reference_adapter.resize(self.reference_bindings)
            return
        width = max(350, min(420, round(self.width() * .20)))
        self.resizeDocks([self.model_dock], [width], Qt.Orientation.Horizontal)

    def _refresh_tree(self):
        nodes = self.provider.tree_nodes()
        lang = getattr(self, "ui_language", "en")
        ko = lang == "ko"
        if nodes == self._tree_nodes and getattr(self, "_tree_language", "en") == lang:
            return
        self._tree_nodes = nodes
        self._tree_language = lang
        self._card_refs = {node.ref.object_id: node.ref for node in nodes}
        order = {name: index for index, name in enumerate(("Parts", "Materials", "Properties", "Groups",
                 "Constraints", "Contacts", "Loads", "Initial conditions", "Curves", "Nodes", "Elements", "Other cards"))}
        ordered = sorted(nodes, key=lambda node: order.get(node.group, len(order)))
        display_nodes = (
            [replace(node, group=_KO_TREE_GROUPS.get(node.group, node.group)) for node in ordered]
            if ko
            else ordered
        )
        self.model_tree.blockSignals(True)
        try:
            self.model_tree.set_nodes(display_nodes)
            self.model_tree.setColumnHidden(1, True)
            headers = _KO_TREE_HEADERS if ko else _EN_TREE_HEADERS
            for col, title in enumerate(headers):
                self.model_tree.model().setHeaderData(col, Qt.Orientation.Horizontal, title)
            if ko:
                self.model_tree.setColumnWidth(2, max(86, self.model_tree.columnWidth(2)))
                self.model_tree.setColumnWidth(3, 40)
                self.model_tree.setColumnWidth(4, 40)
            if self._selected_card_id not in self._card_refs:
                self._selected_card_id = None
            self._restore_approved_selection()
            self._filter_model(self.model_filter.text())
        finally:
            self.model_tree.blockSignals(False)

    def _filter_model(self, text):
        query = text.strip().casefold()
        model = self.model_tree.model()
        for row in range(model.rowCount()):
            parent = model.index(row, 0)
            group_match = query in str(parent.data() or "").casefold()
            visible_count = 0
            for child in range(model.rowCount(parent)):
                text = " ".join(str(model.index(child, column, parent).data() or "")
                                for column in range(model.columnCount(parent))).casefold()
                visible = not query or group_match or query in text
                self.model_tree.setRowHidden(child, parent, not visible)
                visible_count += visible
            self.model_tree.setRowHidden(row, parent.parent(), not visible_count)
            if query and visible_count:
                self.model_tree.expand(parent)

    def _clear_form(self):
        self._curve_active = False
        if hasattr(self, "_curve_dock_minimum"):
            self.properties_dock.setMinimumWidth(self._curve_dock_minimum)
        self.target_role_selector.hide()
        self.property_editor.set_fields(())
        self.property_editor.setMinimumHeight(0)
        self.property_editor.scroll.show()
        self.property_editor.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        for widget in (self.apply_vector_button, self.curve_table, self.curve_plot):
            widget.hide()
        self.units_note.clear()
        self.field_editors, self._field_specs = {}, {}
        self._native_property_baseline = {}
        bindings = getattr(self, "reference_bindings", None)
        if bindings is not None and bindings.curve_pages is not None:
            bindings.curve_pages.hide()

    def _refresh_fields(self):
        previous_units = self.property_editor.units()
        target_key = (self._summary().get("document_epoch"), self._selected_card_id)
        retain_units = getattr(self, "_property_target_key", None) == target_key
        self._clear_form()
        ko = getattr(self, "ui_language", "en") == "ko"
        cards = {card["id"]: card for card in self.session.list_cards()} if self._selected_card_id else {}
        card = cards.get(self._selected_card_id)
        if card is None:
            self._selected_card_id = None
            self.property_title.setText("선택된 객체 없음" if ko else "No object selected")
            self.property_subtitle.clear()
            self._present_card_source()
            self._localize_card_source(ko)
            self.modeling.refresh()
            return
        ref = self._card_refs[self._selected_card_id]
        specs = self.provider.properties(ref)
        fields = self.session.card_fields(self._selected_card_id)
        self._editor_revision = self._summary().get("revision")
        self._field_specs = {field["name"]: field for field in fields}
        self._field_specs.update({spec.name: {"name": spec.name, "label": spec.label,
                                            "value": spec.value, "type": spec.kind} for spec in specs})
        non_table_specs = tuple(spec for spec in specs if spec.kind != "table")
        display_specs = tuple(_localize_property_spec_ko(s) for s in non_table_specs) if ko else non_table_specs
        default_title = "속성" if ko else "Properties"
        self.property_editor.set_fields(display_specs,
                                        title=display_title(card.get("title") or default_title),
                                        subtitle=str(card.get("keyword") or ""))
        if ko:
            state_text = self.property_editor.edit_state.text()
            if state_text == "Values":
                self.property_editor.edit_state.setText("입력 값")
            elif state_text == "Read-only":
                self.property_editor.edit_state.setText("읽기 전용")
            col_count = self.property_editor._header_model.columnCount()
            if col_count == 2:
                self.property_editor._header_model.setHorizontalHeaderLabels(["항목", "값"])
            elif col_count == 3:
                self.property_editor._header_model.setHorizontalHeaderLabels(["항목", "값", "단위"])
        if retain_units:
            for name, unit in previous_units.items():
                selector = self.property_editor.unit_selectors.get(name)
                if selector is not None and selector.findText(unit) >= 0:
                    selector.setCurrentText(unit)
        self._property_target_key = target_key
        self.field_editors = dict(self.property_editor.editors)
        self._native_property_baseline = self.property_editor.raw_values()
        self._native_unit_baseline = self.property_editor.units()
        self._connect_property_inputs()
        self._refresh_target_roles()
        self._present_card_source(ref)
        self._localize_card_source(ko)
        units = self.provider.unit_context(ref)
        self.units_note.setText(self._unit_caption(units, ko=ko))
        table = next((spec for spec in specs if spec.kind == "table"), None)
        if table:
            self._present_curve(table)
        if not specs or not any(spec.editable for spec in specs):
            self.property_subtitle.setText(str(card.get("keyword") or "") + ("  /  읽기 전용" if ko else "  /  Read-only"))
            if specs:
                self.units_note.clear()
        self.modeling.refresh()

    def _localize_card_source(self, ko: bool) -> None:
        if not hasattr(self, "card_source"):
            return
        if ko:
            self.card_source.edit_button.setText("지원 필드 편집")
            self.card_source.apply_button.setText("카드 원본 적용")
            self.card_source.cancel_button.setText("편집 취소")
            msg = self.card_source.message.text()
            if msg == "This card is preserved read-only.":
                self.card_source.message.setText("이 카드는 읽기 전용으로 보존됩니다.")
            elif msg.startswith("Edit supported fixed-width values"):
                self.card_source.message.setText("입력 덱 단위로 고정 폭 지원 필드를 편집합니다. 헤더·ID·주석은 보존됩니다.")
        else:
            self.card_source.edit_button.setText("Edit supported values")
            self.card_source.apply_button.setText("Apply TEXT")
            self.card_source.cancel_button.setText("Cancel TEXT")
            msg = self.card_source.message.text()
            if msg == "이 카드는 읽기 전용으로 보존됩니다.":
                self.card_source.message.setText("This card is preserved read-only.")
            elif msg.startswith("입력 덱 단위로 고정 폭"):
                self.card_source.message.setText(
                    "Edit supported fixed-width values in the input deck units. Headers, IDs and other source remain preserved."
                )

    def _connect_property_inputs(self):
        deferred = self._deferred_property_drafts()
        ko = getattr(self, "ui_language", "en") == "ko"
        for name, editor in self.property_editor.editors.items():
            if not editor.isEnabled():
                continue
            if isinstance(editor, VectorEdit):
                self.property_editor.setMinimumHeight(190)
                for component, child in zip(("vx", "vy", "vz"), editor.editors):
                    self.field_editors[component] = child
                    child.setObjectName("field_" + component)
                    if not deferred:
                        child.returnPressed.connect(lambda n=component, e=child: self._commit_text(n, e))
                self.apply_vector_button.setToolTip("Apply all three velocity components together (Enter)")
                self.apply_vector_button.setText("속도 적용" if ko else "Apply velocity")
                self.apply_vector_button.setVisible(not deferred)
            elif isinstance(editor, QCheckBox):
                if not deferred:
                    editor.toggled.connect(lambda checked, n=name: self._commit_field(n, checked))
            elif isinstance(editor, QComboBox):
                if self.property_editor.specs[name].kind == "choice":
                    editor.currentIndexChanged.connect(lambda index, n=name, e=editor: self._property_choice_changed(n, e))
                elif not deferred:
                    editor.activated.connect(lambda index, n=name, e=editor: self._commit_field(n, e.itemData(index)))
            elif isinstance(editor, QLineEdit):
                editor.setObjectName("field_" + name)
                if not deferred:
                    editor.editingFinished.connect(lambda n=name, e=editor: self._commit_text(n, e))
        if deferred and not getattr(getattr(self, "reference_adapter", None), "defer_scalars", False):
            self.apply_vector_button.setText("속성 적용" if ko else "Apply properties")
            self.apply_vector_button.setToolTip("Apply the complete property draft as one transaction")
            self.apply_vector_button.show()

    def _present_curve(self, spec):
        points = spec.value
        self._curve_active = True
        self.property_editor.scroll.hide()
        self.property_editor.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.curve_table.minimum_points = spec.minimum_rows
        self.curve_table.maximum_points = spec.maximum_rows
        self.curve_table.set_points(points, headers=spec.components or ("X", "Y"))
        self.curve_table.set_csv_axes("X (input deck; physical dimension unknown)",
                                      "Y (input deck; physical dimension unknown)")
        grid = self.curve_table.table
        grid.setFixedHeight(grid.horizontalHeader().sizeHint().height()
                            + min(8, len(points)) * grid.verticalHeader().defaultSectionSize()
                            + 2 * grid.frameWidth())
        self.curve_plot.set_points(points, x_label="X (input deck)", y_label="Y (input deck)")
        self.curve_table.show()
        self.curve_plot.show()
        bindings = getattr(self, "reference_bindings", None)
        if bindings is not None and bindings.curve_pages is not None:
            bindings.curve_pages.show()
            if isinstance(bindings.curve_pages, QSplitter):
                # A horizontal scroll area can otherwise clip the actual graph
                # while synthetic Qt events still reach its hidden coordinates.
                if not hasattr(self, "_curve_dock_minimum"):
                    self._curve_dock_minimum = self.properties_dock.minimumWidth()
                needed = (self.curve_table.minimumSizeHint().width() + self.curve_plot.minimumWidth()
                          + bindings.curve_pages.handleWidth() + 28)
                self.properties_dock.setMinimumWidth(needed)
                self.resizeDocks([self.properties_dock], [max(needed, self.properties_dock.width())],
                                 Qt.Orientation.Horizontal)

    @staticmethod
    def _unit_caption(units, *, ko: bool = False):
        if units.get("unit_id") is not None:
            return (f"재료 단위계: {units['unit_id']}" if ko else f"Material unit system: {units['unit_id']}")
        if units.get("global"):
            if ko:
                return "단위: " + ", ".join(f"{_KO_UNIT_KEYS.get(key, key)}: {value}" for key, value in units["global"].items())
            return "Units: " + ", ".join(f"{key}: {value}" for key, value in units["global"].items())
        return "단위: 입력 덱" if ko else "Units: input deck"
