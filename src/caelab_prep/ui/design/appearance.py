"""Engineering glyphs and native surface rules, independent of app providers."""

import hashlib
from pathlib import Path
from string import Template
import tempfile

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from .tokens import DARK_TOKENS, TOKENS, tokens_for_theme


def _asset_svg_url(kind: str, color: str) -> str:
    """Return a forward-slash filesystem path to a cached UI SVG for QSS url(...)."""
    cache_dir = Path(tempfile.gettempdir()) / "caelab-prep-theme-assets"
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.md5(f"{kind}:{color}".encode("utf-8")).hexdigest()[:10]
        svg_path = cache_dir / f"{kind}-{digest}.svg"
        if not svg_path.exists():
            if kind == "check":
                svg = (
                    '<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 12 12">'
                    f'<path d="M2.4 6.3 4.9 8.8 9.6 3.2" fill="none" stroke="{color}" '
                    'stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>'
                    "</svg>"
                )
            else:
                svg = (
                    '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="9" viewBox="0 0 10 9">'
                    f'<polyline points="2,3 5,6 8,3" fill="none" stroke="{color}" '
                    'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>'
                    "</svg>"
                )
            svg_path.write_text(svg, encoding="utf-8")
        return svg_path.as_posix()
    except OSError:
        return ""


ICON_PURPOSES = {
    "open": "Open an existing document", "project": "Working document",
    "save": "Save the working document", "export": "Export a separate solver file",
    "undo": "Undo one command", "redo": "Redo one command", "fit": "Fit model",
    "iso": "Orient model", "edges": "Show element edges", "material": "Material definition",
    "constraint": "Boundary condition", "card": "Native card", "curve": "Curve definition",
    "vector": "Vector quantity", "warning": "Model warning", "apply": "Apply draft",
    "mesh": "Mesh resource", "part": "Model part", "section": "Section property",
    "load": "Applied load", "contact": "Contact relationship", "set": "Entity set",
    "select": "Entity selection", "result": "Result quantity", "job": "Operation",
}

# Original glyphs on one 24-unit construction grid; no vendor artwork.
_GLYPHS = {
    "open": '<path d="M3 8V5h6l2 3h10l-3 12H3V8h15M3 20l4-9h13"/>',
    "project": '<rect x="4" y="3" width="16" height="18" rx="1"/><path d="M8 8h8M8 12h8M8 16h5"/>',
    "save": '<path d="M4 3h14l3 3v15H3V3h1M7 3v6h9V3M7 21v-7h10v7M13 4v3"/>',
    "export": '<path d="M10 4H4v16h16v-6M12 3h9v9M10 14 21 3M7 17h6"/>',
    "undo": '<path d="m8 4-5 5 5 5M3 9h10a6 6 0 0 1 0 12"/>',
    "redo": '<path d="m16 4 5 5-5 5M21 9H11a6 6 0 0 0 0 12"/>',
    "fit": '<path d="M3 8V3h5M16 3h5v5M21 16v5h-5M8 21H3v-5M8 8h8v8H8z"/>',
    "iso": '<path d="m12 3 8 4.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9"/>',
    "edges": '<path d="M3 4h18v16H3zM3 4l18 16M21 4 3 20M3 12h18M12 4v16"/>',
    "material": '<path d="m12 3 9 5v8l-9 5-9-5V8zM3 8l9 5 9-5M12 13v8M8 5l9 5v8"/>',
    "constraint": '<path d="M3 6h18M5 6v9M12 6v9M19 6v9M3 15h18M5 15l-3 5M10 15l-3 5M15 15l-3 5M20 15l-3 5"/>',
    "card": '<path d="M5 3h10l4 4v14H5zM15 3v5h4M8 12h8M8 16h6"/>',
    "curve": '<path d="M4 3v17h17M7 17l4-7 4 3 5-8"/><circle cx="11" cy="10" r="1.2"/><circle cx="15" cy="13" r="1.2"/>',
    "vector": '<path d="M4 20h16M4 20V4M4 20 18 6M12 6h6v6"/>',
    "warning": '<path d="m12 3 10 18H2zM12 8v6"/><circle cx="12" cy="17.5" r=".7"/>',
    "apply": '<path d="m3 12 6 6L21 5"/>',
    "mesh": '<path d="m12 3 9 17H3zM7 12h10M7 12l5 8 5-8M12 3v17"/>',
    "part": '<path d="m4 6 9-3 7 4v12l-9 3-7-4zM4 6l7 4 9-3M11 10v12M11 10v-4l5-2"/>',
    "section": '<path d="M5 3h14v4h-5v10h5v4H5v-4h5V7H5z"/>',
    "load": '<path d="M3 20h18M7 3v12m-4-4 4 4 4-4M17 3v12m-4-4 4 4 4-4"/>',
    "contact": '<path d="M3 4h6v16H3M21 4h-6v16h6M9 9l6 3-6 3"/>',
    "set": '<path d="M7 3H3v18h4M17 3h4v18h-4"/><circle cx="9" cy="8" r="1.5"/><circle cx="15" cy="8" r="1.5"/><circle cx="9" cy="16" r="1.5"/><circle cx="15" cy="16" r="1.5"/>',
    "select": '<path d="m5 3 14 9-7 2-3 7zM14 15l5 6"/>',
    "result": '<path d="M3 3v18h18M7 17v-4h3v4M12 17V9h3v8M17 17V5h3v12"/>',
    "job": '<rect x="3" y="4" width="18" height="17" rx="1"/><path d="M3 9h18M7 2v4M17 2v4m-8 6 6 3-6 3z"/>',
}


def icon(name, theme: str = "light"):
    palette = tokens_for_theme(theme)
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
           f'<g fill="none" stroke="{palette["icon_stroke"]}" stroke-width="{palette["icon_stroke_width"]}" '
           'stroke-linecap="round" stroke-linejoin="round">'
           + _GLYPHS.get(name, _GLYPHS["card"]) + '</g></svg>')
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    result = QIcon()
    for size in (16, 20, 24, 32, 48):
        canvas = QPixmap(size, size)
        canvas.fill(Qt.GlobalColor.transparent)
        painter = QPainter(canvas)
        renderer.render(painter)
        painter.end()
        result.addPixmap(canvas)
    return result


_STYLESHEET_TEMPLATE = Template("""
QWidget { font-family: $font_family; font-size: ${font_size}px; color: $text; }
QMainWindow { background: $workspace; }
QDialog { background: $surface; }
QMenuBar, QMenu { background: $surface; }
QMenuBar { border-bottom: 1px solid $divider; padding: 1px 4px; }
QMenuBar::item { padding: 3px 8px; }
QMenu { border: 1px solid $border; padding: 3px; }
QMenu::item { padding: 4px 24px 4px 18px; }
QMenuBar::item:selected, QMenu::item:selected { background: $hover; color: $text; }
QToolTip { padding: 4px 8px; background: $surface; border: 1px solid $border; color: $text; font-size: 11px; }
QToolBar { background: $subtle; border: none; border-bottom: 1px solid $divider; padding: 0px 4px; spacing: 3px; }
QToolBar#documentToolbar QToolButton { min-height: 18px; max-height: 22px; padding: 1px 5px; }
QToolBar#documentToolbar QToolButton[popupMode="1"] { padding-right: 16px; }
QToolBar#prepContextBar { background: $raised; border-bottom: 1px solid $divider; padding: 0px 5px; spacing: 2px; }
QToolBar#prepContextBar QToolButton { min-height: 18px; max-height: 22px; padding: 1px 6px; border: 1px solid transparent; border-radius: 2px; }
QToolBar#prepContextBar QToolButton:hover { background: $hover; border-color: $hover_border; }
QToolBar#prepContextBar QToolButton:checked { background: $checked; border-color: $checked_border; color: $selection_text; font-weight: 600; }
QTabBar#prepModeTabs { background: transparent; border: none; }
QTabBar#prepModeTabs::tab { padding: 2px 8px; margin-right: 1px; border: 1px solid transparent; border-bottom: 2px solid transparent; border-radius: 2px 2px 0 0; background: transparent; color: $muted; }
QTabBar#prepModeTabs::tab:hover { color: $text; background: $hover; }
QTabBar#prepModeTabs::tab:selected { background: $surface; color: $text; border-color: $divider; border-bottom: 2px solid $accent; font-weight: 600; }
QToolBar::separator { background: $divider; width: 1px; margin: 3px 4px; }
QToolButton { min-height: ${control_min_height}px; padding: 2px 6px; border: 1px solid transparent; border-radius: 2px; }
QToolButton:hover { background: $hover; border-color: $hover_border; }
QToolButton:checked { background: $checked; border-color: $checked_border; }
QToolButton::menu-button { subcontrol-origin: padding; subcontrol-position: top right; width: 14px; border: none; border-left: 1px solid $divider; background: $subtle; }
QToolButton::menu-button:hover { background: $hover; }
QToolButton::menu-button:disabled { background: $subtle; border-color: $divider; }
QToolButton[primaryCommand="true"] { color: $selection_text; background: $checked; border-color: $accent; font-weight: 600; }
QToolButton[primaryCommand="true"]:hover { background: $selection; border-color: $accent_hover; }
QToolBar#modelViewCommands QToolButton { min-height: 20px; padding: 2px 6px; }
QToolBar#modelViewCommands QToolButton[popupMode="1"] { padding-right: 18px; }
QToolButton:pressed, QPushButton:pressed { background: $pressed; }
QPushButton { padding: 2px 9px; min-height: ${control_min_height}px; background: $button; border: 1px solid $button_border; border-radius: 2px; }
QPushButton:hover { background: $hover; border-color: $button_hover_border; }
QPushButton#primaryAction { color: $on_accent; background: $accent; border-color: $accent; font-weight: 600; }
QPushButton#primaryAction:hover { background: $accent_hover; }
QPushButton#advancedToggle { text-align: left; padding: 2px 4px; border: none; background: transparent; color: $accent; font-weight: 600; min-height: 20px; }
QPushButton#advancedToggle:hover { color: $accent_hover; background: transparent; border: none; }
QPushButton:focus, QToolButton:focus { border-color: $focus; }
QPushButton:disabled, QToolButton:disabled, QPushButton#primaryAction:disabled { color: $disabled_text; background: $disabled; border-color: $disabled_border; }
QToolButton:disabled { background: transparent; border-color: transparent; }
QMainWindow::separator, QSplitter::handle { background: $workspace; width: 3px; height: 3px; }
QMainWindow::separator:hover, QSplitter::handle:hover { background: $hover_border; }
QDockWidget::title { background: $raised; border-bottom: 1px solid $divider; padding: 3px 8px; font-weight: 600; font-size: ${title_size}px; }
QTabWidget::pane { background: $surface; border: none; border-top: 1px solid $divider; border-radius: 0px; }
QTabBar#meshModeTabs { border-bottom: 1px solid $divider; background: $subtle; }
QTabBar#meshModeTabs::tab { padding: 4px 10px; border: 1px solid transparent; border-bottom: 2px solid transparent; background: $raised; color: $muted; border-radius: 0px; }
QTabBar#meshModeTabs::tab:hover { color: $text; background: $hover; }
QTabBar#meshModeTabs::tab:selected { background: $surface; color: $text; font-weight: 600; border-color: $divider; border-bottom: 2px solid $accent; }
QTabBar::tab { padding: 4px 10px; border-bottom: 2px solid transparent; background: $raised; color: $muted; }
QTabBar::tab:hover { color: $text; background: $hover; }
QTabBar::tab:selected { background: $surface; color: $text; font-weight: 600; border-bottom-color: $accent; }
QScrollArea { background: $surface; border: none; }
QScrollArea > QWidget, QScrollArea > QWidget > QWidget { background: $surface; color: $text; }
QWidget#meshCandidatePanel { background: $surface; color: $text; }
QLabel, QCheckBox, QRadioButton, QGroupBox { color: $text; background: transparent; }
QTreeView, QTableView { background: $surface; border: none; border-radius: 0px; alternate-background-color: $alternate; selection-background-color: $selection; selection-color: $selection_text; }
QTableWidget { border: 1px solid $divider; border-radius: 2px; }
QListWidget { background: $input; border: 1px solid $border; border-radius: 2px; selection-background-color: $selection; selection-color: $selection_text; }
QTreeView::item { min-height: ${tree_row_height}px; padding: 1px 2px; }
QTreeView::item:hover { background: $hover; }
QTreeView::item:selected, QTreeView::item:selected:hover { background: $selection; color: $selection_text; }
QTreeView:focus, QTableView:focus { outline: 1px solid $focus; }
QTableView { gridline-color: $divider; }
QHeaderView { background: $subtle; border: none; }
QHeaderView::section { padding: 2px 6px; color: $muted; background: $subtle; border: none; border-right: 1px solid $divider; border-bottom: 1px solid $divider; font-size: 10px; font-weight: 600; }
QTableCornerButton::section { border: none; border-right: 1px solid $divider; border-bottom: 1px solid $divider; background: $subtle; }
QLineEdit, QComboBox { min-height: ${control_min_height}px; padding: 2px 6px; background: $input; border: 1px solid $border; border-radius: 2px; }
QComboBox QAbstractItemView { background: $surface; color: $text; border: 1px solid $border; selection-background-color: $selection; selection-color: $selection_text; }
QLineEdit:focus, QComboBox:focus { border-color: $focus; }
QLineEdit:disabled, QComboBox:disabled { color: $disabled_text; background: $raised; border-color: $disabled_border; }
QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: top right; width: 18px; border: none; border-left: 1px solid $divider; }
QComboBox::down-arrow { image: url("$down_arrow"); width: 9px; height: 7px; }
QCheckBox { spacing: 5px; padding: 2px 0; }
QCheckBox::indicator { width: 13px; height: 13px; border: 1px solid $border; border-radius: 2px; background: $input; }
QCheckBox::indicator:hover { border-color: $accent; }
QCheckBox::indicator:checked { background: $accent; border-color: $accent; image: url("$check_icon"); }
QCheckBox::indicator:disabled { background: $disabled; border-color: $disabled_border; }
QCheckBox::indicator:checked:disabled { background: $disabled_accent; border-color: $disabled_border; image: url("$check_icon_disabled"); }
QPlainTextEdit, QTextBrowser { background: $input; border: 1px solid $divider; border-radius: 2px; selection-background-color: $selection; selection-color: $selection_text; }
QWidget#propertyEditor, QWidget#propertyBody, QFrame#propertyGroup { background: $surface; }
QFrame#propertyHeader { background: $surface; border-bottom: 1px solid $divider; }
QFrame#propertyGroup { border-bottom: 1px solid $divider; }
QLabel#propertySectionHeading, QFrame#propertySectionHeading { background: $raised; border-top: 1px solid $divider; border-bottom: 1px solid $divider; }
QLabel#propertyGroupTitle { padding: 3px 6px; color: $group_heading; background: $raised; font-weight: 600; font-size: 11px; }
QLabel#propertyTitle { color: $heading; font-size: ${title_size}px; font-weight: 600; }
QLabel#propertyLabel { color: $text; font-size: 11px; }
QLabel#propertyUnitBadge { color: $muted; background: $subtle; border: 1px solid $divider; border-radius: 2px; padding: 2px 6px; font-size: 10px; min-height: 20px; }
QFrame#propertyRow[tabular="true"] { background: $surface; border-bottom: 1px solid $divider; border-radius: 0px; min-height: 22px; }
QFrame#propertyRow[tabular="true"][alt="true"] { background: $alternate; }
QFrame#propertyRow[tabular="true"] QLabel#propertyLabel { padding: 1px 6px; min-height: 20px; border-radius: 0px; }
QFrame#propertyRow[tabular="true"] QFrame#propertyValueCell,
QFrame#propertyRow[tabular="true"] QFrame#propertyUnitCell { border-left: 1px solid $divider; background: transparent; border-radius: 0px; }
QFrame#propertyRow[tabular="true"] QLineEdit,
QFrame#propertyRow[tabular="true"] QComboBox { border: none; border-radius: 0px; background: transparent; min-height: 20px; padding: 1px 5px; }
QFrame#propertyRow[tabular="true"] QLineEdit:focus,
QFrame#propertyRow[tabular="true"] QComboBox:focus { background: $input; border: 1px solid $focus; }
QFrame#propertyRow[tabular="true"] QLineEdit[invalid="true"] { background: $error_surface; border: 1px solid $error; }
QFrame#propertyRow[tabular="true"] QLabel#propertyUnitBadge { background: transparent; border: none; border-radius: 0px; min-height: 20px; padding: 1px 5px; }
QLabel#propertySubtitle, QLabel#unitsNote { color: $muted; font-size: 10px; }
QLabel#groupTitle { color: $group_heading; font-weight: 600; font-size: 11px; }
QLabel#inputError, QLabel[invalid="true"] { color: $error; font-size: 10px; }
QLineEdit[invalid="true"] { background: $error_surface; border-color: $error; }
QLabel#viewportHint { color: $muted; background: transparent; font-size: ${title_size}px; }
QFrame#viewportFrame { background: $surface; border: 1px solid $divider; }
QFrame#viewportBar, QFrame#viewportInspectionBar, QFrame#curveCommands, QFrame#inspectorCommands { background: $subtle; border-bottom: 1px solid $divider; }
QFrame#viewportInspectionBar QToolButton { min-height: 19px; max-height: 22px; padding: 1px 6px; border: 1px solid $button_border; background: $button; border-radius: 2px; font-size: 10px; }
QFrame#viewportInspectionBar QToolButton[segmented="first"] { border-top-right-radius: 0px; border-bottom-right-radius: 0px; border-right: none; }
QFrame#viewportInspectionBar QToolButton[segmented="mid"] { border-radius: 0px; border-right: none; }
QFrame#viewportInspectionBar QToolButton[segmented="last"] { border-top-left-radius: 0px; border-bottom-left-radius: 0px; }
QFrame#viewportInspectionBar QToolButton:hover { background: $hover; border-color: $button_hover_border; }
QFrame#viewportInspectionBar QToolButton:checked { background: $checked; border-color: $checked_border; color: $selection_text; font-weight: 600; }
QFrame#viewportInspectionBar QToolButton:disabled { color: $disabled_text; background: $disabled; border-color: $disabled_border; }
QFrame#familyLegendChip { background: $surface; border: 1px solid $divider; border-radius: 2px; }
QFrame#candidateMetricsReadout { background: $subtle; border: 1px solid $divider; border-radius: 2px; }
QFrame#candidateMetricsReadout QFrame#generalPhaseCard { background: transparent; border: none; border-top: 1px solid $divider; border-radius: 0px; padding-top: 2px; }
QFrame#generalPhaseCard { background: $subtle; border: 1px solid $divider; border-radius: 2px; }
QFrame#meshSectionCard { background: $surface; border: 1px solid $divider; border-radius: 2px; }
QProgressBar { min-height: 14px; max-height: 14px; background: $raised; border: 1px solid $border; border-radius: 2px; text-align: center; font-size: 10px; color: $text; }
QProgressBar::chunk { background: $accent; border-radius: 1px; }
QSlider::groove:horizontal { height: 4px; background: $divider; border-radius: 2px; }
QSlider::sub-page:horizontal { background: $accent; border-radius: 2px; }
QSlider::handle:horizontal { width: 10px; height: 10px; margin: -4px 0; background: $accent; border: 1px solid $surface; border-radius: 5px; }
QSlider::handle:horizontal:disabled { background: $disabled_border; }
QSlider::sub-page:horizontal:disabled { background: $disabled_border; }
QLabel#applicationBrand { color: $on_accent; background: $accent; font-weight: 700; font-size: 10px; letter-spacing: 0.8px; padding: 2px 7px; border-radius: 2px; }
QLabel#documentState { color: $accent; background: $subtle; border: 1px solid $hover_border; font-weight: 600; font-size: 10px; padding: 1px 6px; border-radius: 2px; }
QStatusBar { background: $subtle; border-top: 1px solid $divider; }
QStatusBar::item { border: none; }
QStatusBar QLabel { color: $muted; padding: 1px 5px; font-size: 10px; }
QScrollBar:vertical { width: 10px; margin: 0; background: $subtle; }
QScrollBar:horizontal { height: 10px; margin: 0; background: $subtle; }
QScrollBar::handle { background: $border; border: 2px solid $subtle; border-radius: 4px; min-height: 20px; min-width: 20px; }
QScrollBar::handle:hover { background: $muted; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
""")


def build_stylesheet(mode: str = "light") -> str:
    base = DARK_TOKENS if str(mode).strip().lower() == "dark" else TOKENS
    palette = {
        **base,
        "down_arrow": _asset_svg_url("down", base["muted"]),
        "check_icon": _asset_svg_url("check", base["on_accent"]),
        "check_icon_disabled": _asset_svg_url("check", base["disabled_text"]),
    }
    return _STYLESHEET_TEMPLATE.substitute(palette)


STYLESHEET = build_stylesheet("light")
