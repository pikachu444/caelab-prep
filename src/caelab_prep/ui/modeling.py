"""Provider-backed operation editing and transient display state shared by views."""
from weakref import WeakKeyDictionary
from dataclasses import replace
from PySide6.QtCore import QObject, QSignalBlocker, Signal, Qt
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..application.contracts import OperationRequest
from .widgets import PropertyEditor
from .widgets._editing import restore_editor_raw_value


_MATERIAL_OPERATION_KEYS = ("material.create", "material.law2.create")

_KO_OPERATION_TITLES = {
    "material.create": "탄성 재료 생성 (LAW1)",
    "material.law2.create": "Johnson–Cook 소성 재료 생성 (LAW2)",
    "section.create": "셸 단면 속성 생성",
    "solid_section.create": "솔리드 단면 속성 생성",
    "part.assign": "파트 재료 및 단면 할당",
}

_KO_OPERATION_DESCRIPTIONS = {
    "material.create": "입력 덱 단위계는 그대로 유지되며, 검증된 표시 단위는 생성(Apply) 시 원 단위로 환산됩니다.",
    "material.law2.create": (
        "입력 덱 단위계를 유지하며 고전 Johnson–Cook 등방 경화 소성 재료(/MAT/LAW2 또는 /MAT/PLAS_JOHNS)를 생성합니다. "
        "양(+)의 초기 항복 응력(a)을 입력하세요 (기본 계수는 변형률 속도 및 열 연화 비활성)."
    ),
}


class DisplayState(QObject):
    """Visibility belongs to the UI session, independently of document Undo/save."""
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.epoch = None
        self.hidden = frozenset()

    def reset(self, epoch):
        if epoch != self.epoch:
            self.epoch = epoch
            self.hidden = frozenset()

    def set_hidden(self, refs):
        hidden = frozenset(refs)
        if hidden != self.hidden:
            self.hidden = hidden
            self.changed.emit()


_DISPLAY_STATES = WeakKeyDictionary()


def display_state(session):
    if session not in _DISPLAY_STATES:
        _DISPLAY_STATES[session] = DisplayState()
    return _DISPLAY_STATES[session]


class OperationPanel(QWidget):
    """Keep a complete create/copy/assignment draft outside the document."""

    applyRequested = Signal()
    cancelRequested = Signal()
    membershipReviewRequested = Signal()
    materialModelSelected = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("modelOperationPanel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.material_model_row = QWidget(self)
        model_row_layout = QHBoxLayout(self.material_model_row)
        model_row_layout.setContentsMargins(8, 6, 8, 2)
        model_row_layout.setSpacing(6)
        self.material_model_label = QLabel("Material model")
        self.material_model_selector = QComboBox()
        self.material_model_selector.setAccessibleName("Material constitutive model")
        self.material_model_label.setBuddy(self.material_model_selector)
        model_row_layout.addWidget(self.material_model_label)
        model_row_layout.addWidget(self.material_model_selector, 1)
        self.material_model_row.hide()
        layout.addWidget(self.material_model_row)
        self.description = QLabel()
        self.description.setWordWrap(True)
        self.description.setContentsMargins(8, 5, 8, 5)
        layout.addWidget(self.description)
        self.editor = PropertyEditor()
        layout.addWidget(self.editor, 1)
        self.error = QLabel()
        self.error.setObjectName("inputError")
        self.error.setWordWrap(True)
        self.error.setContentsMargins(8, 4, 8, 4)
        layout.addWidget(self.error)
        buttons = QHBoxLayout()
        self.preview_button = QPushButton("Preview change…")
        self.preview_button.setObjectName("groupMemberPreview")
        self.preview_button.setAccessibleName("Preview group membership change")
        self.preview_button.setToolTip("Review membership and affected conditions before applying this change.")
        self.preview_button.hide()
        buttons.addWidget(self.preview_button)
        buttons.addStretch()
        self.apply_button = QPushButton("Apply")
        self.apply_button.setObjectName("primaryAction")
        self.cancel_button = QPushButton("Cancel")
        buttons.addWidget(self.apply_button)
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)
        self.apply_button.clicked.connect(self.applyRequested)
        self.cancel_button.clicked.connect(self.cancelRequested)
        self.preview_button.clicked.connect(self.membershipReviewRequested)
        self.material_model_selector.currentIndexChanged.connect(self._on_material_model_changed)

    def _on_material_model_changed(self, index: int) -> None:
        key = self.material_model_selector.itemData(index)
        if isinstance(key, str) and key in _MATERIAL_OPERATION_KEYS:
            self.materialModelSelected.emit(key)

    def present(self, spec, presentation, *, membership_preview=False, ko: bool = False):
        is_mat_create = spec.key in _MATERIAL_OPERATION_KEYS
        self.material_model_row.setVisible(is_mat_create)
        if is_mat_create:
            with QSignalBlocker(self.material_model_selector):
                self.material_model_selector.clear()
                self.material_model_label.setText("재료 구성 모델" if ko else "Material model")
                self.material_model_selector.addItem(
                    "등방 선형 탄성 (/MAT/LAW1)" if ko else "Isotropic linear elastic (/MAT/LAW1)",
                    "material.create",
                )
                self.material_model_selector.addItem(
                    "Johnson–Cook 소성 (/MAT/LAW2 · /MAT/PLAS_JOHNS)"
                    if ko
                    else "Johnson–Cook plasticity (/MAT/LAW2 · /MAT/PLAS_JOHNS)",
                    "material.law2.create",
                )
                idx = self.material_model_selector.findData(spec.key)
                if idx >= 0:
                    self.material_model_selector.setCurrentIndex(idx)

        display_fields = []
        for field in spec.fields:
            item = field
            if spec.key == "material.law2.create" and item.name == "family" and item.choices == ("LAW2", "PLAS_JOHNS"):
                labels = (
                    ("/MAT/LAW2 (고전 Johnson–Cook)", "/MAT/PLAS_JOHNS (별칭 키워드)")
                    if ko
                    else ("/MAT/LAW2 (Johnson–Cook)", "/MAT/PLAS_JOHNS (Keyword alias)")
                )
                item = replace(item, choice_labels=labels)
            if ko:
                from .prep_workspace import _localize_property_spec_ko
                item = _localize_property_spec_ko(item)
            display_fields.append(item)

        title = _KO_OPERATION_TITLES.get(spec.key, spec.title) if ko else spec.title
        desc = _KO_OPERATION_DESCRIPTIONS.get(spec.key, spec.description) if ko else spec.description
        self.editor.set_presentation(presentation)
        self.editor.set_fields(tuple(display_fields), title=title)
        if ko:
            if self.editor.edit_state.text() == "Values":
                self.editor.edit_state.setText("입력 값")
            col_count = self.editor._header_model.columnCount()
            if col_count == 2:
                self.editor._header_model.setHorizontalHeaderLabels(["이름", "값"])
            elif col_count == 3:
                self.editor._header_model.setHorizontalHeaderLabels(["이름", "값", "단위"])
        self.description.setText(desc)
        self.description.setVisible(bool(desc))
        self.error.clear()
        self.error.hide()
        self.preview_button.setVisible(membership_preview)
        if ko:
            self.preview_button.setText("변경 미리보기…")
            self.cancel_button.setText("취소")
            self.apply_button.setText(
                "삭제" if spec.destructive
                else "생성" if spec.key.endswith(".create") or spec.key == "object.copy"
                else "적용"
            )
        else:
            self.preview_button.setText("Preview change…")
            self.cancel_button.setText("Cancel")
            self.apply_button.setText("Delete" if spec.destructive else
                                      "Create" if spec.key.endswith(".create") or spec.key == "object.copy" else "Apply")

    def fail(self, message):
        self.error.setText(message)
        self.error.show()


class ModelingActions(QObject):
    """Share action identity, operation drafts and commit behavior across profiles."""

    COMMANDS = (
        ("material.create", "New material…", "material"),
        ("material.law2.create", "New Johnson-Cook material…", "material"),
        ("section.create", "New shell section…", "section"),
        ("solid_section.create", "New solid section…", "section"),
        ("coordinate_system.create", "New fixed coordinate system…", "vector"),
        ("curve.create", "New load curve…", "curve"),
        ("group.create", "New node group…", "set"),
        ("element_group.create", "New element group…", "set"),
        ("surface.create", "New shell surface…", "mesh"),
        ("constraint.create", "New boundary condition…", "constraint"),
        ("load.create", "New per-node load…", "load"),
        ("velocity.create", "New initial velocity…", "vector"),
        ("contact.create", "New TYPE7 contact…", "contact"),
        ("object.edit", "Edit selected…", "card"),
        ("object.copy", "Copy selected…", "project"),
        ("object.delete", "Delete selected…", "card"),
        ("part.assign", "Assign material / section…", "part"),
    )

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.panel = OperationPanel(host)
        self.panel.hide()
        self.spec = None
        self.stack = None
        self._dock_sizes = None
        self._material_drafts = {}
        self.actions = {}
        for key, label, glyph in self.COMMANDS:
            self.actions[key] = host._action(glyph, label, lambda checked=False, k=key: self.begin(k),
                                             action_id=key)
            self.actions[key].setIconText({"material.create": "New material",
                                           "material.law2.create": "Johnson-Cook",
                                           "section.create": "Shell section",
                                           "solid_section.create": "Solid section",
                                           "coordinate_system.create": "Coordinates",
                                           "object.copy": "Copy", "object.delete": "Delete", "object.edit": "Edit",
                                           "part.assign": "Assign", "curve.create": "Curve", "group.create": "Node group",
                                           "element_group.create": "Element group",
                                           "surface.create": "Surface", "constraint.create": "Boundary",
                                           "load.create": "Load", "velocity.create": "Velocity", "contact.create": "Contact"}[key])
        self.panel.applyRequested.connect(self.commit)
        self.panel.cancelRequested.connect(self.cancel)
        self.panel.membershipReviewRequested.connect(self.preview_membership)
        self.panel.materialModelSelected.connect(self._switch_material_operation)

    def _ko(self) -> bool:
        return getattr(self.host, "ui_language", "en") == "ko"

    @property
    def active(self):
        return self.spec is not None

    def mount(self, stack):
        self.stack = stack
        stack.addWidget(self.panel)

    def refresh(self):
        h = self.host
        available = set()
        describe = getattr(h.provider, "available_operations", None)
        if describe and not h._busy and not h._replacement_conflict and not self.active:
            try:
                available = set(describe(h.provider.active_object()))
            except Exception:
                available = set()
        if hasattr(h, "model_tree") and len(h.model_tree.selected_refs()) > 1:
            available.difference_update(("object.edit", "object.copy", "object.delete", "part.assign"))
        for key, action in self.actions.items():
            action.setEnabled(key in available)

    def begin(self, key):
        h = self.host
        if self.active or h._busy or not h._finish_pending_edits():
            return False
        self._material_drafts.clear()
        try:
            target = None if key.endswith(".create") else h.provider.active_object()
            spec = h.provider.operation_spec(key, target)
        except Exception as exc:
            h._show_error(exc)
            return False
        self.spec = spec
        membership_preview = (callable(getattr(h, "_review_membership", None)) and spec.key == "object.edit"
                              and any(field.name in ("node_ids", "element_refs") for field in spec.fields))
        self.panel.present(spec, h.property_editor.presentation, membership_preview=membership_preview, ko=self._ko())
        self._bind_context_choices()
        self.stack.setCurrentWidget(self.panel)
        self._show()
        self.refresh()
        return True

    def _restore_draft_values(self, raw_values, unit_values, field_names=None):
        names = tuple(field_names) if field_names is not None else tuple(raw_values.keys() | unit_values.keys())
        for fname in names:
            editor = self.panel.editor.editors.get(fname)
            sel = self.panel.editor.unit_selectors.get(fname)
            if fname in unit_values and sel is not None and sel.findText(unit_values[fname]) >= 0:
                if sel.currentText() != unit_values[fname]:
                    if editor is not None and hasattr(editor, "numeric_value") and hasattr(editor, "text") and not editor.text().strip():
                        seed = editor.minimum if getattr(editor, "minimum", None) is not None else 1
                        restore_editor_raw_value(editor, str(seed))
                    # Fire selector signals so bind_units updates its active `previous` unit & scaled bounds.
                    sel.setCurrentText(unit_values[fname])
            if fname in raw_values and editor is not None:
                restore_editor_raw_value(editor, raw_values[fname])

    def _switch_material_operation(self, new_key: str) -> None:
        if not self.active or self.host._busy or self.spec.key == new_key:
            return
        if self.spec.key not in _MATERIAL_OPERATION_KEYS or new_key not in _MATERIAL_OPERATION_KEYS:
            return
        prev_raw = self.panel.editor.raw_values()
        prev_units = self.panel.editor.units()
        self._material_drafts[self.spec.key] = (dict(prev_raw), dict(prev_units))
        try:
            spec = self.host.provider.operation_spec(new_key, None)
        except Exception as exc:
            self.panel.fail(str(getattr(exc, "message", exc)))
            return
        saved_raw, saved_units = self._material_drafts.get(new_key, ({}, {}))
        merged_raw = dict(saved_raw)
        merged_units = dict(saved_units)
        for fname in ("name", "native_id", "density", "young_modulus", "poisson_ratio"):
            if fname in prev_raw:
                merged_raw[fname] = prev_raw[fname]
            if fname in prev_units:
                merged_units[fname] = prev_units[fname]
        self.spec = spec
        self.panel.present(spec, self.host.property_editor.presentation, ko=self._ko())
        ordered = [field.name for field in spec.fields if field.name in merged_raw or field.name in merged_units]
        self._restore_draft_values(merged_raw, merged_units, ordered)
        self._bind_context_choices()
        self._show()

    def retranslate(self) -> None:
        if not self.active:
            return
        prev_raw = self.panel.editor.raw_values()
        prev_units = self.panel.editor.units()
        membership_preview = (
            callable(getattr(self.host, "_review_membership", None))
            and self.spec.key == "object.edit"
            and any(field.name in ("node_ids", "element_refs") for field in self.spec.fields)
        )
        self.panel.present(
            self.spec,
            self.host.property_editor.presentation,
            membership_preview=membership_preview,
            ko=self._ko(),
        )
        self._restore_draft_values(prev_raw, prev_units)
        self._bind_context_choices()

    def _bind_context_choices(self):
        for field in self.spec.fields:
            if field.kind == "choice":
                self.panel.editor.editors[field.name].currentIndexChanged.connect(self._context_changed)

    def _context_changed(self, _index):
        if self.spec is None:
            return
        editor = self.panel.editor
        values = {field.name: editor.editors[field.name].currentData()
                  for field in self.spec.fields if field.kind == "choice"}
        try:
            fresh = self.host.provider.operation_spec(self.spec.key, self.spec.target, draft_values=values)
            if editor.refresh_context(fresh.fields):
                self.spec = replace(self.spec, fields=fresh.fields)
                self._bind_context_choices()
        except Exception as exc:
            self.panel.fail(str(getattr(exc, "message", exc)))

    def _show(self):
        h = self.host
        dialog = getattr(h, "property_dialog", None)
        if dialog is not None:
            bindings = h.reference_bindings
            if bindings.dialog_buttons is not None:
                bindings.dialog_buttons.hide()
            title = _KO_OPERATION_TITLES.get(self.spec.key, self.spec.title) if self._ko() else self.spec.title
            dialog.setWindowTitle(title + " — CAELab Prep")
            dialog.open()
        else:
            h.properties_dock.show()
            h.properties_dock.raise_()
            adjacent = getattr(getattr(h, "reference_adapter", None), "docks", None)
            if not (adjacent and adjacent.adjacent):
                if self._dock_sizes is None:
                    self._dock_sizes = (h.model_dock.height(), h.properties_dock.height())
                total = sum(self._dock_sizes)
                desired = 520 if self.spec.key == "material.law2.create" else 390
                h.resizeDocks([h.model_dock, h.properties_dock],
                              [max(90, total - desired), min(desired, max(290, total - 90))], Qt.Orientation.Vertical)

    def finish(self):
        """File/navigation actions cannot implicitly create or delete an object."""
        if not self.active:
            return True
        message = "Apply or cancel the current operation before continuing."
        self.panel.fail(message)
        self._show()
        self.host.statusBar().showMessage(message, 8000)
        return False

    def commit(self):
        if not self.active or self.host._busy:
            return False
        spec = self.spec
        try:
            values = self.panel.editor.values()
            result = self.host.provider.execute_operation(OperationRequest(
                spec.key, values, spec.document_id, spec.expected_revision, spec.target,
                units=self.panel.editor.units()))
        except Exception as exc:
            self.panel.fail(str(getattr(exc, "message", exc)))
            return False
        return self._complete(result, spec)

    def preview_membership(self):
        if not self.active or self.host._busy:
            return False
        spec = self.spec
        try:
            result = self.host._review_membership(spec, self.panel.editor.values())
        except Exception as exc:
            self.panel.fail(str(getattr(exc, "message", exc)))
            return False
        if result is None:
            return False
        return self._complete(result, spec)

    def _complete(self, result, spec):
        self.cancel()
        self.host.refresh_document(rebuild_viewport=True)
        target = result.get("object")
        if target is not None and target != self.host.provider.active_object():
            self.host.select_card(target.object_id)
        self.host.statusBar().showMessage(spec.title + " completed", 5000)
        return True

    def cancel(self):
        if not self.active:
            return
        self._material_drafts.clear()
        self.spec = None
        self.panel.preview_button.hide()
        if self.stack is not None:
            self.stack.setCurrentIndex(0)
        h = self.host
        dialog = getattr(h, "property_dialog", None)
        if dialog is not None:
            dialog.hide()
            bindings = h.reference_bindings
            if bindings.dialog_buttons is not None:
                bindings.dialog_buttons.show()
            dialog.setWindowTitle(h.reference_adapter.interaction.title + " — CAELab Prep")
        if self._dock_sizes is not None:
            h.resizeDocks([h.model_dock, h.properties_dock], self._dock_sizes, Qt.Orientation.Vertical)
            self._dock_sizes = None
        self.refresh()
