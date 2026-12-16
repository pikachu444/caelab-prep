"""Candidate review and adoption UI; the session owns every model mutation."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import threading
from uuid import uuid4

from PySide6.QtCore import QObject, QSignalBlocker, QThreadPool, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QFrame, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QProgressBar, QPushButton, QScrollArea, QSplitter,
    QTabBar, QTableWidget, QTableWidgetItem, QTextBrowser, QVBoxLayout, QWidget,
)

from .design import build_stylesheet, tokens_for_theme
from .shell import FileTask, default_asset_directory
from .viewport import ELEMENT_FAMILY_ORDER, SOLID_ELEMENT_FAMILIES, ViewportInspectionBar
from .widgets.numeric import NumericEdit, VectorEdit


_CANONICAL_FAMILY_NAMES = {
    "hex8": "Hex8",
    "hexahedron": "Hex8",
    "brick8": "Hex8",
    "wedge6": "Wedge6",
    "wedge": "Wedge6",
    "prism6": "Wedge6",
    "pyramid5": "Pyramid5",
    "pyramid": "Pyramid5",
    "tet4": "Tet4",
    "tetra4": "Tet4",
    "tetra": "Tet4",
    "tet10": "Tet10",
    "tetra10": "Tet10",
    "hex20": "Hex20",
    "hexahedron20": "Hex20",
    "wedge15": "Wedge15",
    "prism15": "Wedge15",
    "quad4": "Quad4",
    "quad": "Quad4",
    "shell4": "Quad4",
    "tri3": "Tri3",
    "triangle3": "Tri3",
    "triangle": "Tri3",
    "quad8": "Quad8",
    "tri6": "Tri6",
    "triangle6": "Tri6",
    "line2": "Line2",
}


def _canonical_family_label(raw_key: str) -> str:
    cleaned = str(raw_key).strip()
    return _CANONICAL_FAMILY_NAMES.get(cleaned.lower(), cleaned[:1].upper() + cleaned[1:])


def _family_sort_key(canonical_label: str) -> tuple[int, str]:
    try:
        idx = ELEMENT_FAMILY_ORDER.index(canonical_label)
    except ValueError:
        idx = len(ELEMENT_FAMILY_ORDER)
    return (idx, canonical_label)


_GMSH_HEX20_TO_VTK = (0, 1, 2, 3, 4, 5, 6, 7, 8, 11, 13, 9, 16, 18, 19, 17, 10, 12, 14, 15)
_GMSH_WEDGE15_TO_VTK = (0, 1, 2, 3, 4, 5, 6, 9, 7, 12, 14, 13, 8, 10, 11)

_CELL_FAMILY_BY_GMSH = {
    (2, 2, 1, 3): ("triangle3", "Tri3"),
    (2, 3, 1, 4): ("quad", "Quad4"),
    (2, 9, 2, 6): ("triangle6", "Tri6"),
    (2, 16, 2, 8): ("quad8", "Quad8"),
    (3, 4, 1, 4): ("tetra4", "Tet4"),
    (3, 5, 1, 8): ("hexahedron", "Hex8"),
    (3, 6, 1, 6): ("wedge6", "Wedge6"),
    (3, 7, 1, 5): ("pyramid5", "Pyramid5"),
    (3, 11, 2, 10): ("tetra10", "Tet10"),
    (3, 17, 2, 20): ("hex20", "Hex20"),
    (3, 18, 2, 15): ("wedge15", "Wedge15"),
}


def _resolve_dialog_language(language, parent=None) -> str:
    if language is not None:
        return "ko" if str(language).strip().lower() == "ko" else "en"
    if parent is not None and getattr(parent, "ui_language", None) is not None:
        return "ko" if str(parent.ui_language).strip().lower() == "ko" else "en"
    if os.environ.get("CAELAB_UI_LANGUAGE", "").strip().lower() == "ko":
        return "ko"
    return "en"


def _resolve_dialog_theme(theme_mode, parent=None) -> str:
    if theme_mode is not None:
        return "dark" if str(theme_mode).strip().lower() == "dark" else "light"
    if parent is not None and getattr(parent, "theme_mode", None) is not None:
        return "dark" if str(parent.theme_mode).strip().lower() == "dark" else "light"
    if os.environ.get("CAELAB_THEME_MODE", "").strip().lower() == "dark":
        return "dark"
    return "light"


def _style_vector_edit(editor: VectorEdit, theme_mode: str) -> None:
    palette = tokens_for_theme(theme_mode)
    style = f"background: {palette['raised']}; color: {palette['muted']}; padding: 5px 0;"
    for cell in editor.findChildren(QFrame):
        for label in cell.findChildren(QLabel):
            label.setStyleSheet(style)


def _cell_projection_entry(cell) -> tuple[str | None, tuple[int, ...] | list[int]]:
    key = (cell.dimension, cell.element_type, cell.order, len(cell.node_ids))
    spec = _CELL_FAMILY_BY_GMSH.get(key)
    if spec is None:
        return getattr(cell, "kind", None), cell.node_ids
    vtk_type, _family = spec
    nodes = cell.node_ids
    if key == (3, 11, 2, 10):
        from ..application.tet10_geometry import native_tet10_nodes
        nodes = native_tet10_nodes(nodes)
    elif key == (3, 17, 2, 20):
        nodes = tuple(nodes[i] for i in _GMSH_HEX20_TO_VTK)
    elif key == (3, 18, 2, 15):
        nodes = tuple(nodes[i] for i in _GMSH_WEDGE15_TO_VTK)
    return vtk_type, nodes


def _unwrap_native_mesh(candidate):
    from ..adapters.mesher_v3.native_export import MeshResult
    from ..application.mesh_candidates import NativeMesh

    if isinstance(candidate, NativeMesh):
        return candidate
    if isinstance(candidate, MeshResult):
        return candidate.to_native_mesh()
    native = getattr(candidate, "native", None)
    if isinstance(native, NativeMesh):
        return native
    return None


@dataclass(frozen=True)
class MesherV3Candidate:
    """Verified V3 Zone/MultiZone candidate wrapping MeshResult for preview, readout, and PrepSession adoption."""

    mesh_result: object
    native: object
    solver_target: str
    mode: str
    order: int
    output_dir: Path

    @property
    def mesh_uuid(self) -> str:
        return self.native.mesh_uuid

    @property
    def geometry_resource_uuid(self) -> str | None:
        return None

    @property
    def dimension(self) -> int:
        return self.native.dimension

    @property
    def length_unit(self) -> str:
        return self.native.length_unit

    @property
    def nodes(self):
        return self.native.nodes

    @property
    def cells(self):
        return self.native.elements

    @property
    def parts(self):
        return self.native.parts

    @property
    def assets(self):
        return self.native.assets

    @property
    def ties(self):
        return self.native.ties

    @property
    def cad_volume(self) -> float | None:
        return getattr(self.mesh_result, "cad_volume", None)

    @property
    def mesh_volume(self) -> float | None:
        return getattr(self.mesh_result, "mesh_volume", None)

    @property
    def min_scaled_jacobian(self) -> float | None:
        return getattr(self.mesh_result, "min_scaled_jacobian", None)

    def to_native_mesh(self, *, length_unit=None):
        from ..cae_core.errors import PrepError

        if length_unit not in (None, "mm"):
            raise PrepError("unit_mismatch", "V3 STEP coordinates are in mm.")
        return self.native


def _family_min_scaled_jacobians(native_mesh) -> dict[str, float]:
    """Compute per-family minimum scaled Jacobian for solid and shell families on a NativeMesh."""
    if native_mesh is None:
        return {}
    coords = {n.id: n.xyz for n in native_mesh.nodes}
    mins: dict[str, float] = {}
    hex_corners = (
        (0, (1, 3, 4)), (1, (2, 0, 5)), (2, (3, 1, 6)), (3, (0, 2, 7)),
        (4, (7, 5, 0)), (5, (4, 6, 1)), (6, (5, 7, 2)), (7, (6, 4, 3)),
    )
    wedge_corners = (
        (0, (1, 2, 3)), (1, (2, 0, 4)), (2, (0, 1, 5)),
        (3, (5, 4, 0)), (4, (3, 5, 1)), (5, (4, 3, 2)),
    )
    tet_corners = ((0, (1, 2, 3)), (1, (2, 0, 3)), (2, (0, 1, 3)), (3, (1, 0, 2)))
    quad_corners = ((0, (1, 3)), (1, (2, 0)), (2, (3, 1)), (3, (0, 2)))
    tri_corners = ((0, (1, 2)), (1, (2, 0)), (2, (0, 1)))
    inv_sin60 = 2.0 / math.sqrt(3.0)
    for cell in native_mesh.elements:
        spec = _CELL_FAMILY_BY_GMSH.get((cell.dimension, cell.element_type, cell.order, len(cell.node_ids)))
        if spec is None or cell.dimension not in (2, 3):
            continue
        fam = spec[1]
        pts = [coords[nid] for nid in cell.node_ids]
        cell_min = math.inf
        if cell.dimension == 2 and cell.element_type in (3, 16):
            r1 = (pts[1][0] - pts[0][0], pts[1][1] - pts[0][1], pts[1][2] - pts[0][2])
            r2 = (pts[3][0] - pts[0][0], pts[3][1] - pts[0][1], pts[3][2] - pts[0][2])
            nx = r1[1] * r2[2] - r1[2] * r2[1]
            ny = r1[2] * r2[0] - r1[0] * r2[2]
            nz = r1[0] * r2[1] - r1[1] * r2[0]
            n_len = math.hypot(nx, ny, nz)
            if n_len <= 0.0:
                cell_min = 0.0
            else:
                nu = (nx / n_len, ny / n_len, nz / n_len)
                for v, (n1, n2) in quad_corners:
                    v0 = pts[v]
                    e1 = (pts[n1][0] - v0[0], pts[n1][1] - v0[1], pts[n1][2] - v0[2])
                    e2 = (pts[n2][0] - v0[0], pts[n2][1] - v0[1], pts[n2][2] - v0[2])
                    l1, l2 = math.hypot(*e1), math.hypot(*e2)
                    if min(l1, l2) <= 0.0:
                        cell_min = 0.0
                        break
                    cx = e1[1] * e2[2] - e1[2] * e2[1]
                    cy = e1[2] * e2[0] - e1[0] * e2[2]
                    cz = e1[0] * e2[1] - e1[1] * e2[0]
                    sj = (cx * nu[0] + cy * nu[1] + cz * nu[2]) / (l1 * l2)
                    if sj < cell_min:
                        cell_min = sj
        elif cell.dimension == 2 and cell.element_type in (2, 9):
            for v, (n1, n2) in tri_corners:
                v0 = pts[v]
                e1 = (pts[n1][0] - v0[0], pts[n1][1] - v0[1], pts[n1][2] - v0[2])
                e2 = (pts[n2][0] - v0[0], pts[n2][1] - v0[1], pts[n2][2] - v0[2])
                l1, l2 = math.hypot(*e1), math.hypot(*e2)
                if min(l1, l2) <= 0.0:
                    cell_min = 0.0
                    break
                cx = e1[1] * e2[2] - e1[2] * e2[1]
                cy = e1[2] * e2[0] - e1[0] * e2[2]
                cz = e1[0] * e2[1] - e1[1] * e2[0]
                sj = min(1.0, inv_sin60 * math.hypot(cx, cy, cz) / (l1 * l2))
                if sj < cell_min:
                    cell_min = sj
        else:
            if cell.element_type in (5, 17):
                frames = hex_corners
            elif cell.element_type in (6, 18):
                frames = wedge_corners
            elif cell.element_type in (4, 11):
                frames = tet_corners
            else:
                continue
            for v, (n1, n2, n3) in frames:
                v0 = pts[v]
                e1 = (pts[n1][0] - v0[0], pts[n1][1] - v0[1], pts[n1][2] - v0[2])
                e2 = (pts[n2][0] - v0[0], pts[n2][1] - v0[1], pts[n2][2] - v0[2])
                e3 = (pts[n3][0] - v0[0], pts[n3][1] - v0[1], pts[n3][2] - v0[2])
                l1 = math.hypot(*e1)
                l2 = math.hypot(*e2)
                l3 = math.hypot(*e3)
                if min(l1, l2, l3) <= 0.0:
                    cell_min = 0.0
                    break
                cx = e2[1] * e3[2] - e2[2] * e3[1]
                cy = e2[2] * e3[0] - e2[0] * e3[2]
                cz = e2[0] * e3[1] - e2[1] * e3[0]
                det = e1[0] * cx + e1[1] * cy + e1[2] * cz
                sj = det / (l1 * l2 * l3)
                if sj < cell_min:
                    cell_min = sj
        if math.isfinite(cell_min):
            mins[fam] = min(mins.get(fam, math.inf), cell_min)
    return mins


def build_mesher_v3_candidate(
    mesh_result,
    *,
    solver_target: str | None = None,
    mode: str | None = None,
    order: int | None = None,
    output_dir: str | Path | None = None,
) -> MesherV3Candidate:
    """Construct a MesherV3Candidate from a completed V3 MeshResult."""
    native = mesh_result.to_native_mesh(length_unit="mm")
    resolved_solver = str(solver_target or getattr(mesh_result, "solver_target", "opencourant") or "opencourant")
    resolved_mode = str(mode or ("tied" if getattr(mesh_result, "ties", ()) else "conformal"))
    resolved_order = int(order if order is not None else max((cell.order for cell in native.elements), default=1))
    resolved_out = Path(output_dir) if output_dir is not None else Path(getattr(mesh_result, "msh_path", ".")).parent
    return MesherV3Candidate(
        mesh_result=mesh_result,
        native=native,
        solver_target=resolved_solver,
        mode=resolved_mode,
        order=resolved_order,
        output_dir=resolved_out,
    )


@dataclass(frozen=True)
class RevolvedSweepCandidate:
    """Verified multi-block Hex8 sweep candidate generated via axisymmetric partition."""

    native: object
    quality: dict
    partition: dict
    cad_volume: float
    mesh_volume: float
    metadata_path: Path
    mesh_path: Path
    backend_version: str
    boundary_cells: tuple = ()
    boundary_parts: tuple = ()

    @property
    def mesh_uuid(self) -> str:
        return self.native.mesh_uuid

    @property
    def geometry_resource_uuid(self) -> str | None:
        return self.native.geometry_resource_uuid

    @property
    def dimension(self) -> int:
        return self.native.dimension

    @property
    def length_unit(self) -> str:
        return self.native.length_unit

    @property
    def nodes(self):
        return self.native.nodes

    @property
    def cells(self):
        return (*self.boundary_cells, *self.native.elements)

    @property
    def parts(self):
        return (*self.boundary_parts, *self.native.parts)

    @property
    def assets(self):
        return self.native.assets

    def to_native_mesh(self, *, length_unit=None):
        from ..cae_core.errors import PrepError
        from ..application.mesh_candidates import _sha

        if length_unit is not None and length_unit != self.native.length_unit:
            raise PrepError("unit_mismatch", "The candidate's coordinate unit cannot be changed by relabeling.")
        if any(not Path(asset.path).is_file() or _sha(Path(asset.path)) != asset.sha256 for asset in self.native.assets):
            raise PrepError("candidate_changed", "A reviewed revolved sweep mesh asset changed.")
        return self.native


def build_revolved_sweep_candidate(raw: dict) -> RevolvedSweepCandidate:
    """Construct a verified RevolvedSweepCandidate from a GmshBackend worker result."""
    from ..application.mesh_candidates import (
        AssetDigest, CellInventory, MeshCell, MeshNode, MeshPart, NativeMesh, _sha,
    )

    nodes = tuple(
        MeshNode(int(nid), tuple(float(v) for v in xyz))
        for nid, xyz in sorted(zip(raw["mesh"]["nodes"]["ids"], raw["mesh"]["nodes"]["coordinates"]))
    )
    volume_parts = []
    surface_parts = []
    for idx, vol in enumerate(sorted(raw["volumes"], key=lambda item: item["backend_tag"]), 1):
        volume_parts.append(
            MeshPart(
                vol["uuid"],
                3,
                int(vol["backend_tag"]),
                f"Revolved sector {idx}",
                tuple(int(i) for i in vol["element_ids"]),
                tuple(vol.get("surface_uuids", ())),
            )
        )
    for idx, surf in enumerate(sorted(raw["surfaces"], key=lambda item: item["backend_tag"]), 1):
        surface_parts.append(
            MeshPart(
                surf["uuid"],
                2,
                int(surf["backend_tag"]),
                f"Boundary surface {idx}",
                tuple(int(i) for i in surf["facet_ids"]),
            )
        )
    elements_3d = []
    cells_2d = []
    inventory_counts = Counter()
    for block in raw["mesh"]["element_blocks"]:
        dim = int(block["dimension"])
        typ = int(block["element_type"])
        name = str(block["element_name"])
        order = int(block["order"])
        owner = str(block["entity_uuid"])
        inventory_counts[(dim, typ, name, order)] += len(block["ids"])
        target = elements_3d if dim == 3 else cells_2d
        for eid, conn in zip(block["ids"], block["connectivity"]):
            target.append(MeshCell(int(eid), dim, typ, name, order, tuple(int(n) for n in conn), owner))
    elements_3d.sort(key=lambda c: c.id)
    cells_2d.sort(key=lambda c: c.id)
    inventory = tuple(
        CellInventory(dim, typ, name, order, count, "physical" if dim == 3 else "boundary", True)
        for (dim, typ, name, order), count in sorted(inventory_counts.items())
    )
    asset_paths = {
        "source": Path(raw["source"]["captured_path"]).resolve(),
        "xao": Path(raw["assets"]["xao"]).resolve(),
        "msh": Path(raw["assets"]["msh"]).resolve(),
        "metadata": Path(raw["assets"]["metadata"]).resolve(),
    }
    assets = tuple(AssetDigest(kind, str(path), _sha(path)) for kind, path in asset_paths.items())
    used_nodes = {nid for cell in elements_3d for nid in cell.node_ids}
    unused = tuple(node.id for node in nodes if node.id not in used_nodes)
    native = NativeMesh(
        nodes=nodes,
        elements=tuple(elements_3d),
        parts=tuple(volume_parts),
        length_unit=str(raw["length_unit"]),
        geometry_resource_uuid=str(raw["geometry_resource_uuid"]),
        mesh_uuid=str(raw["mesh_uuid"]),
        dimension=3,
        inventory=inventory,
        omitted_boundary_cells=len(cells_2d),
        unused_node_ids=unused,
        assets=assets,
        source_kind="revolved_hex_sweep",
    )
    partition = dict(raw.get("recipe", {}).get("advanced", {}).get("applied", {}).get("partition", {}))
    quality = dict(raw.get("quality", {}))
    cad_vol = float(partition.get("original_volume") or sum(v["volume"] for v in raw["volumes"]))
    mesh_vol = float(
        sum(metrics.get("measure", 0.0) for key, metrics in quality.get("by_type", {}).items() if key in ("hex8", "hex20"))
        or sum(v.get("mesh_volume", 0.0) for v in quality.get("by_volume", {}).values())
    )
    return RevolvedSweepCandidate(
        native=native,
        quality=quality,
        partition=partition,
        cad_volume=cad_vol,
        mesh_volume=mesh_vol,
        metadata_path=asset_paths["metadata"],
        mesh_path=asset_paths["msh"],
        backend_version=str(raw["backend"]["version"]),
        boundary_cells=tuple(cells_2d),
        boundary_parts=tuple(surface_parts),
    )


def _format_revolved_failure(exc: BaseException, *, ko: bool = False) -> str:
    msg = str(exc)
    lower = msg.lower()
    if "one closed cad solid" in lower:
        return (
            "회전 다중 블록 스윕은 단일 닫힌 축대칭 솔리드만 지원합니다. 다중 파트 어셈블리는 'CAELab 메시 V3' 또는 'CAD / XAO' 모드를 사용하세요."
            if ko
            else "Revolved Multi-Block Sweep requires a single closed axisymmetric solid. Use 'CAELab Mesher V3' or 'CAD / XAO' for multi-part assemblies."
        )
    if "share one revolution axis" in lower:
        return (
            "편심 원형 모서리 감지: 모든 원통·원추 면이 단일 회전축을 공유해야 합니다. 편심 홀이 있는 형상은 'CAELab 메시 V3' 모드를 사용하세요."
            if ko
            else "Eccentric circular trims detected: all cylindrical/conical faces must share one revolution axis. Use 'CAELab Mesher V3' for off-axis features."
        )
    if "finite open through bore" in lower or "touches the axis" in lower:
        return (
            "관통 내경 없음: 회전 다중 블록 스윕에는 중심 관통 홀(환형 단면)이 필요합니다. 중실 축 형상은 'CAELab 메시 V3' 모드를 사용하세요."
            if ko
            else "No open through-bore: Revolved Multi-Block Sweep requires a finite central bore (annular cross-section). Use 'CAELab Mesher V3' for solid-center parts."
        )
    if any(
        phrase in lower
        for phrase in (
            "two circular trim edges",
            "cannot represent cad surface",
            "horizontal circular trim edges",
            "block union differs",
            "planar axial end",
            "annular material band",
            "sloped wall",
            "further face partitioning",
            "no axial span",
            "no positive axial annulus",
            "preserve the complete source skin",
            "trimmed area of cad face",
        )
    ):
        return (
            "비축대칭 형상 감지: 회전 다중 블록 스윕은 공통 Z축 원통·원추·수평 환형 면과 관통 내경으로 이루어진 축대칭 부품 전용입니다. "
            "보스·리브·비축대칭 홀·필렛이 포함된 일반 3D 부품은 'CAELab 메시 V3' 모드를 선택하세요."
            if ko
            else "Non-axisymmetric CAD geometry detected: Revolved Multi-Block Sweep requires Z-aligned coaxial cylindrical, conical, and planar annular faces with a through-bore. "
                 "Switch to 'CAELab Mesher V3' for general 3D parts with bosses, ribs, off-axis holes, or fillets."
        )
    return msg


def _format_v3_failure(error: BaseException | str, *, ko: bool = False) -> str:
    text = str(error).strip()
    lower = text.lower()
    if ko:
        if "residual opencourant volume requires tied mode" in lower:
            return (
                "OpenCourant / OpenRadioss 대상에서는 피라미드(Pyramid5) 전이 요소 없이 "
                "잔여 비구조 체적을 연결해야 하므로 경계면 연결 방식을 '타이드 접촉 인터페이스 (Tied)'로 선택하세요."
            )
        if "timestep floor" in lower:
            return (
                "OpenCourant 명시적 해석 타임스텝 하한(L_min) 미달의 미세 모서리가 감지되었습니다. "
                "경계면 연결 방식을 '타이드 접촉 인터페이스 (Tied)'로 바꾸거나 요소 크기를 조정하세요."
            )
        if "allow_tet_fallback" in lower or "structured zone" in lower:
            return (
                "현재 형상에서 순수 육면체 구조화 영역만으로 분할할 수 없습니다. "
                "'순수 사면체 대체 허용' 옵션을 켜거나 요소 크기를 조정하세요."
            )
        if "solver_element_unsupported" in lower or "wedge" in lower or "pyramid" in lower:
            return (
                "선택한 솔버(OpenRadioss/OpenCourant)는 해당 요소 계열(Wedge6·Pyramid5)을 "
                "지원하지 않습니다. CalculiX 대상 또는 Tied 모드를 사용하세요."
            )
    return text


def _count_element_families(elements) -> dict[str, int]:
    counts = {fam: 0 for fam in SOLID_ELEMENT_FAMILIES}
    for cell in elements:
        key = (cell.dimension, cell.element_type, cell.order, len(cell.node_ids))
        spec = _CELL_FAMILY_BY_GMSH.get(key)
        if spec is not None:
            fam = spec[1]
            counts[fam] = counts.get(fam, 0) + 1
    return counts


def evaluate_solver_admissibility(native_mesh, *, ko: bool = False) -> dict[str, dict]:
    """Evaluate generated NativeMesh connectivity against CalculiX 2.21 and OpenCourant / OpenRadioss."""
    from ..application.mesher_solver_gate import _CCX, _RAD
    from ..cae_core.errors import PrepError

    counts = _count_element_families(native_mesh.elements) if native_mesh is not None else {}
    pyramid_count = counts.get("Pyramid5", 0)
    wedge_count = counts.get("Wedge6", 0)

    def _unsupported_families(profile_map) -> list[str]:
        found = []
        for cell in (native_mesh.elements if native_mesh is not None else ()):
            gate_key = (cell.element_type, cell.dimension, cell.order, len(cell.node_ids))
            if gate_key not in profile_map:
                spec = _CELL_FAMILY_BY_GMSH.get((cell.dimension, cell.element_type, cell.order, len(cell.node_ids)))
                fam = spec[1] if spec else cell.element_name
                if fam not in found:
                    found.append(fam)
        return found

    tie_count = len(getattr(native_mesh, "ties", ()) or ()) if native_mesh is not None else 0
    ccx_unsupported = _unsupported_families(_CCX)
    if native_mesh is not None and native_mesh.elements and not ccx_unsupported:
        ccx_kinds = tuple(sorted({
            _CCX[(c.element_type, c.dimension, c.order, len(c.node_ids))]
            for c in native_mesh.elements
        }))
        tie_note = f", *TIE×{tie_count}" if tie_count else ""
        ccx_info = {
            "passed": True,
            "keywords": ccx_kinds,
            "rejected_families": (),
            "text": (
                f"CalculiX 2.21: 적합 ({', '.join(ccx_kinds)}{tie_note})"
                if ko
                else f"CalculiX 2.21: Admissible ({', '.join(ccx_kinds)}{tie_note})"
            ),
        }
    else:
        rejected = tuple(ccx_unsupported)
        if pyramid_count > 0:
            reason = (
                f"Pyramid5 천이 요소({pyramid_count:,}개) 미지원"
                if ko
                else f"Pyramid5 transition elements ({pyramid_count:,}) unsupported"
            )
        elif rejected:
            reason = (
                f"{', '.join(rejected)} 요소 미지원"
                if ko
                else f"{', '.join(rejected)} elements unsupported"
            )
        else:
            reason = "솔버 요소 프로파일 미충족" if ko else "Unsupported element connectivity"
        ccx_info = {
            "passed": False,
            "keywords": (),
            "rejected_families": rejected,
            "text": f"CalculiX 2.21: {'부적합' if ko else 'Rejected'} — {reason}",
        }

    # 2. OpenCourant / OpenRadioss (align straight Tet10 + general_mesher Wedge6 adoption support)
    _rad_extended = {**_RAD, (11, 3, 2, 10): "/TETRA10"}
    if getattr(native_mesh, "source_kind", None) == "general_mesher":
        _rad_extended[(6, 3, 1, 6)] = "/PENTA6"
    rad_unsupported = _unsupported_families(_rad_extended)
    curved_tet10_problem = None
    if native_mesh is not None and native_mesh.elements and not rad_unsupported:
        tet10_cells = [c for c in native_mesh.elements if c.element_type == 11]
        if tet10_cells:
            from ..application.tet10_geometry import assess_straight_tet10
            from ..cae_core.errors import PrepError
            from ..radioss.modeling import real
            coords = {n.id: n.xyz for n in native_mesh.nodes}
            for cell in tet10_cells:
                try:
                    pts = tuple(tuple(float(real(v)) for v in coords[nid]) for nid in cell.node_ids)
                except PrepError as exc:
                    curved_tet10_problem = exc.code
                    break
                problem = assess_straight_tet10(pts)["problem"]
                if problem:
                    curved_tet10_problem = problem
                    break
    if native_mesh is not None and native_mesh.elements and not rad_unsupported and curved_tet10_problem is None:
        oc_kinds = tuple(sorted({
            _rad_extended[(c.element_type, c.dimension, c.order, len(c.node_ids))]
            for c in native_mesh.elements
        }))
        tie_note = f", /INTER/TYPE2×{tie_count}" if tie_count else ""
        rad_info = {
            "passed": True,
            "keywords": oc_kinds,
            "rejected_families": (),
            "text": (
                f"OpenCourant / OpenRadioss: 적합 ({', '.join(oc_kinds)}{tie_note})"
                if ko
                else f"OpenCourant / OpenRadioss: Admissible ({', '.join(oc_kinds)}{tie_note})"
            ),
        }
    else:
        rejected = tuple(rad_unsupported)
        if curved_tet10_problem is not None:
            reason = (
                f"곡면 Tet10 — 직선 엣지 프로파일 미충족 ({curved_tet10_problem})"
                if ko
                else f"Curved Tet10 unsupported ({curved_tet10_problem})"
            )
        elif pyramid_count > 0:
            reason = (
                f"Pyramid5 천이 요소({pyramid_count:,}개) 미지원"
                if ko
                else f"Pyramid5 transition elements ({pyramid_count:,}) unsupported"
            )
        elif wedge_count > 0:
            reason = (
                f"Wedge6 쐐기 요소({wedge_count:,}개) 미지원"
                if ko
                else f"Wedge6 solid elements ({wedge_count:,}) unsupported"
            )
        elif rejected:
            reason = (
                f"{', '.join(rejected)} 요소 미지원"
                if ko
                else f"{', '.join(rejected)} elements unsupported"
            )
        else:
            reason = "솔버 요소 프로파일 미충족" if ko else "Unsupported element connectivity"
        rad_info = {
            "passed": False,
            "keywords": (),
            "rejected_families": rejected,
            "text": f"OpenCourant / OpenRadioss: {'부적합' if ko else 'Rejected'} — {reason}",
        }

    return {"calculix": ccx_info, "radioss": rad_info}


def candidate_readout_metrics(candidate, *, ko: bool = False) -> dict:
    """Compute unified element-family counts, CAD volume error, Jacobian/SICN, and solver gates."""
    from ..adapters.mesher_v3.native_export import MeshResult
    from ..application.general_mesher import GeneralMesherCandidate
    from ..application.hybrid_assembly import HybridAssemblyCandidate
    from ..application.hybrid_hex_core import HybridHexCoreCandidate
    from ..application.structured_mesh import StructuredMeshCandidate

    native = _unwrap_native_mesh(candidate)
    if native is None:
        if isinstance(candidate, StructuredMeshCandidate) or hasattr(candidate, "to_native_mesh"):
            try:
                unit = candidate.length_unit if getattr(candidate, "length_unit", "unknown") != "unknown" else "mm"
                native = candidate.to_native_mesh(length_unit=unit)
            except Exception:
                native = None

    if native is not None:
        elements = native.elements
        unit = native.length_unit
    else:
        dim = getattr(candidate, "dimension", 3)
        elements = tuple(c for c in getattr(candidate, "cells", ()) if c.dimension == dim)
        unit = getattr(candidate, "length_unit", "mm")

    family_counts = _count_element_families(elements)
    cad_volume = None
    mesh_volume = None
    rel_vol_error = None
    min_sj = None
    min_tet_sicn = None
    min_mean_ratio = None
    fallback_reason = None

    if isinstance(candidate, (MesherV3Candidate, MeshResult)):
        mres = candidate.mesh_result if isinstance(candidate, MesherV3Candidate) else candidate
        if mres.cad_volume is not None and mres.mesh_volume is not None:
            cad_volume = float(mres.cad_volume)
            mesh_volume = float(mres.mesh_volume)
            if cad_volume > 0:
                rel_vol_error = abs(mesh_volume - cad_volume) / cad_volume
        if mres.min_scaled_jacobian is not None:
            min_sj = float(mres.min_scaled_jacobian)
    elif isinstance(candidate, GeneralMesherCandidate):
        if candidate.cad_volume is not None and candidate.mesh_volume is not None:
            cad_volume = float(candidate.cad_volume)
            mesh_volume = float(candidate.mesh_volume)
            if cad_volume > 0:
                rel_vol_error = abs(mesh_volume - cad_volume) / cad_volume
        if candidate.min_scaled_jacobian is not None:
            min_sj = float(candidate.min_scaled_jacobian)
        quality_map = (candidate.summary or {}).get("quality", {})
        if isinstance(quality_map, dict):
            sicn_vals = []
            for fam_key in ("tet4", "tet10"):
                entity_map = quality_map.get(fam_key, {})
                if isinstance(entity_map, dict):
                    for entry in entity_map.values():
                        if isinstance(entry, dict) and isinstance(entry.get("sicn"), dict):
                            val = entry["sicn"].get("minimum")
                            if val is not None:
                                sicn_vals.append(float(val))
            if sicn_vals:
                min_tet_sicn = min(sicn_vals)
        hybrid_info = (candidate.summary or {}).get("hybrid", {})
        if isinstance(hybrid_info, dict):
            reg_strats = hybrid_info.get("region_strategies", {})
            if isinstance(reg_strats, dict) and hybrid_info.get("strategy") == "hex-dominant":
                tet_regions = [
                    str(tag) for tag, method in reg_strats.items()
                    if not str(method).startswith("swept") and "hex" not in str(method)
                ]
                if tet_regions:
                    fallback_reason = (
                        f"영역 {len(tet_regions)}개 사면체 대체 ({', '.join(tet_regions[:3])})"
                        if ko
                        else f"Tet fallback in {len(tet_regions)} region(s) ({', '.join(tet_regions[:3])})"
                    )
    elif isinstance(candidate, HybridHexCoreCandidate):
        cad_volume = float(candidate.cad_volume)
        mesh_volume = float(candidate.mesh_volume)
        if cad_volume > 0:
            rel_vol_error = abs(mesh_volume - cad_volume) / cad_volume
        sjs = [float(m["minimum_scaled_jacobian"]) for m in candidate.quality.values() if "minimum_scaled_jacobian" in m]
        min_sj = min(sjs) if sjs else None
        if "tet4" in candidate.quality and "minimum_sicn" in candidate.quality["tet4"]:
            min_tet_sicn = float(candidate.quality["tet4"]["minimum_sicn"])
        fallback_reason = candidate.fallback_reason
    elif isinstance(candidate, HybridAssemblyCandidate):
        parts_rep = candidate.report.get("parts", {})
        cad_volume = float(sum(p["cad_volume"] for p in parts_rep.values()))
        mesh_volume = float(sum(p["mesh_volume"] for p in parts_rep.values()))
        if cad_volume > 0:
            rel_vol_error = abs(mesh_volume - cad_volume) / cad_volume
        sjs = [
            float(m["minimum_scaled_jacobian"])
            for p in parts_rep.values()
            for m in p.get("quality", {}).values()
            if "minimum_scaled_jacobian" in m
        ]
        sicns = [
            float(p["quality"]["tet4"]["minimum_sicn"])
            for p in parts_rep.values()
            if "tet4" in p.get("quality", {}) and "minimum_sicn" in p["quality"]["tet4"]
        ]
        fallbacks = [p["fallback_reason"] for p in parts_rep.values() if p.get("fallback_reason")]
        min_sj = min(sjs) if sjs else None
        min_tet_sicn = min(sicns) if sicns else None
        fallback_reason = "; ".join(fallbacks) if fallbacks else None
    elif isinstance(candidate, RevolvedSweepCandidate):
        cad_volume = float(candidate.cad_volume)
        mesh_volume = float(candidate.mesh_volume)
        if cad_volume > 0:
            rel_vol_error = abs(mesh_volume - cad_volume) / cad_volume
        by_type = candidate.quality.get("by_type", {})
        sjs = [
            float(m["min_scaled_jacobian"])
            for k, m in by_type.items()
            if k in ("hex8", "hex20", "wedge6", "tet4", "pyramid5") and "min_scaled_jacobian" in m
        ]
        min_sj = min(sjs) if sjs else None
        if "tet4" in by_type and "min_sicn" in by_type["tet4"]:
            min_tet_sicn = float(by_type["tet4"]["min_sicn"])
    elif isinstance(candidate, StructuredMeshCandidate):
        cad_volume = float(candidate.quality.expected_measure)
        mesh_volume = float(candidate.quality.measure)
        if cad_volume > 0:
            rel_vol_error = abs(mesh_volume - cad_volume) / cad_volume
        min_sj = float(candidate.quality.minimum_scaled_jacobian)
    else:
        # Standard Gmsh MeshCandidate (Tri3 / Tet4) reports mean-ratio quality (q_rep.minimum),
        # not Scaled Jacobian or Gmsh SICN.
        q_rep = getattr(candidate, "quality", None)
        if q_rep is not None and hasattr(q_rep, "cells"):
            dim = getattr(candidate, "dimension", 3)
            target_kind = "tetra4" if dim == 3 else "triangle3"
            mr = q_rep.minimum(target_kind)
            min_mean_ratio = float(mr) if mr is not None else None
            if dim == 3:
                mesh_volume = float(sum(c.signed_measure for c in q_rep.cells if c.kind == "tetra4"))
                meta_asset = next((a for a in getattr(candidate, "assets", ()) if a.kind == "metadata"), None)
                if meta_asset and Path(meta_asset.path).is_file():
                    try:
                        meta = json.loads(Path(meta_asset.path).read_text(encoding="utf-8"))
                        vols = meta.get("volumes", ())
                        if vols:
                            cad_volume = float(sum(v["volume"] for v in vols))
                            if cad_volume > 0:
                                rel_vol_error = abs(mesh_volume - cad_volume) / cad_volume
                    except Exception:
                        pass

    gates = (
        evaluate_solver_admissibility(native, ko=ko)
        if native is not None
        else {"calculix": {"passed": False, "keywords": (), "rejected_families": (), "text": "CalculiX 2.21: —"},
              "radioss": {"passed": False, "keywords": (), "rejected_families": (), "text": "OpenCourant / OpenRadioss: —"}}
    )
    return {
        "unit": unit,
        "family_counts": family_counts,
        "cad_volume": cad_volume,
        "mesh_volume": mesh_volume,
        "relative_volume_error": rel_vol_error,
        "min_scaled_jacobian": min_sj,
        "min_tet_sicn": min_tet_sicn,
        "min_mean_ratio": min_mean_ratio,
        "fallback_reason": fallback_reason,
        "solver_gates": gates,
    }


def candidate_projection(candidate, *, dimension=None):
    """A separate preview identity; candidate picks cannot address the document."""
    from ..application.structured_mesh import StructuredMeshCandidate

    native = _unwrap_native_mesh(candidate)
    if native is not None and not isinstance(candidate, RevolvedSweepCandidate):
        target_dim = native.dimension if dimension is None else dimension
        parts = {part.uuid: index + 1 for index, part in enumerate(native.parts)}
        resource = native.geometry_resource_uuid or native.mesh_uuid
        projected_cells = []
        for cell in native.elements:
            if cell.dimension != target_dim:
                continue
            vtk_type, nodes = _cell_projection_entry(cell)
            if vtk_type is None:
                continue
            projected_cells.append({
                "id": cell.id,
                "type": vtk_type,
                "nodes": nodes,
                "part_id": parts.get(cell.part_uuid, 1),
                "resource_id": resource,
            })
        return {
            "document_id": native.mesh_uuid,
            "document_epoch": native.mesh_uuid,
            "revision": 0,
            "projection_revision": int(target_dim),
            "resource_revisions": {resource: 0},
            "node_ids": [node.id for node in native.nodes],
            "points": [node.xyz for node in native.nodes],
            "node_resources": {node.id: [resource] for node in native.nodes},
            "cells": projected_cells,
        }

    dimension = candidate.dimension if dimension is None else dimension
    parts = {part.uuid: index + 1 for index, part in enumerate(candidate.parts)}
    resource = candidate.geometry_resource_uuid or candidate.mesh_uuid
    structured = isinstance(candidate, StructuredMeshCandidate)
    cells = []
    for cell in candidate.cells:
        if cell.dimension != dimension:
            continue
        if structured and (cell.dimension, cell.element_type, cell.order, len(cell.node_ids)) == (2, 3, 1, 4):
            vtk_type, nodes = "quad", cell.node_ids
        elif structured and (cell.dimension, cell.element_type, cell.order, len(cell.node_ids)) == (3, 5, 1, 8):
            vtk_type, nodes = "hexahedron", cell.node_ids
        else:
            vtk_type, nodes = _cell_projection_entry(cell)
        cells.append({
            "id": cell.id,
            "type": vtk_type,
            "nodes": nodes,
            "part_id": parts.get(cell.part_uuid),
            "resource_id": resource,
        })
    return {
        "document_id": candidate.mesh_uuid,
        "document_epoch": candidate.mesh_uuid,
        "revision": 0,
        "projection_revision": int(dimension),
        "resource_revisions": {resource: 0},
        "node_ids": [node.id for node in candidate.nodes],
        "points": [node.xyz for node in candidate.nodes],
        "node_resources": {node.id: [resource] for node in candidate.nodes},
        "cells": cells,
    }


class _FormDialog(QDialog):
    def __init__(self, title, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(420)
        self.layout = QVBoxLayout(self)
        self.form = QFormLayout()
        self.layout.addLayout(self.form)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setObjectName("inputError")
        self.layout.addWidget(self.error)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.rejected.connect(self.reject)
        self.layout.addWidget(self.buttons)


class NewDocumentDialog(_FormDialog):
    def __init__(self, session, parent=None):
        super().__init__("New model — working units", parent)
        self.session = session
        self.name = QLineEdit()
        self.name.setPlaceholderText("Model name")
        self.form.addRow("Name", self.name)
        self.units = {}
        for key, choices in (("mass", ("Mg", "kg", "g")), ("length", ("mm", "cm", "m")), ("time", ("s", "ms"))):
            box = QComboBox()
            box.addItem("Select a unit", None)
            for choice in choices:
                box.addItem(choice, choice)
            self.units[key] = box
            self.form.addRow(key.title(), box)
        hint = QLabel("Material, load and time values use these units. Select all three before creating the model.")
        hint.setWordWrap(True)
        self.layout.insertWidget(0, hint)
        self.buttons.accepted.connect(self.apply)

    def apply(self):
        try:
            self.session.new_document(self.name.text(), {key: box.currentData() for key, box in self.units.items()})
        except Exception as exc:
            self.error.setText(str(exc))
            return False
        self.accept()
        return True


class SolverExportDialog(_FormDialog):
    def __init__(self, session, parent=None):
        super().__init__("Export Starter and Engine", parent)
        self.session = session
        self._stamp = session.describe()
        self.path = QLineEdit()
        self.path.setPlaceholderText("New folder / model_0000.rad")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self.browse)
        row = QHBoxLayout()
        row.addWidget(self.path)
        row.addWidget(browse)
        self.form.addRow("Starter file", row)
        self.end = NumericEdit(minimum=0)
        self.interval = NumericEdit(minimum=0)
        self.form.addRow("End time", self.end)
        self.form.addRow("Output interval", self.interval)
        self.case = QComboBox()
        self.case.addItem("Manual settings — all native conditions", None)
        cases = session.analysis_cases()
        self._saved_cases = {item["id"]: item for item in cases["cases"]}
        for item in cases["cases"]:
            self.case.addItem(item["name"], item["id"])
        self.form.insertRow(1, "Analysis case", self.case)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.layout.insertWidget(0, self.hint)
        self.case.currentIndexChanged.connect(self._case_changed)
        self.case.setCurrentIndex(max(0, self.case.findData(cases["active_case_id"])))
        self._case_changed()
        self.result = None
        self.buttons.accepted.connect(self.apply)

    def _case_changed(self):
        current = self.session.describe()
        if any(current.get(key) != self._stamp.get(key) for key in ("document_id", "document_epoch", "revision")):
            self.error.setText("The model changed while export was open. Close and reopen export to review the current cases.")
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            return
        case_id = self.case.currentData()
        self.end.setEnabled(case_id is None)
        self.interval.setEnabled(case_id is None)
        if case_id is None:
            self.end.clear()
            self.interval.clear()
            self.hint.setText("Manual export uses all native conditions and times in the model's declared time unit. Choose a saved analysis case to use its active conditions and settings. Export does not run a solver.")
        else:
            case = self._saved_cases[case_id]
            self.end.setText(format(case["end_time"], ".16g"))
            self.interval.setText(format(case["output_interval"], ".16g"))
            self.hint.setText(f"Saved case: {case['name']} — times in {case['time_unit']}, {len(case['condition_ids'])} active conditions. Edit this case in Analysis cases to change these settings. Export does not run a solver.")

    def browse(self):
        path, _ = QFileDialog.getSaveFileName(self, "New solver input", self.path.text(), "Radioss Starter (*_0000.rad)")
        if path:
            self.path.setText(path)

    def apply(self):
        try:
            current = self.session.describe()
            if any(current.get(key) != self._stamp.get(key) for key in ("document_id", "document_epoch", "revision")):
                raise ValueError("The model changed while export was open. Close and reopen export to review the current case.")
            if self.case.currentData() is not None:
                self.result = self.session.export_analysis_case(self.path.text(), self.case.currentData(),
                    expected_revision=self._stamp["revision"], expected_document_id=self._stamp["document_id"])
            else:
                self.result = self.session.export_solver_inputs(self.path.text(), self.end.numeric_value(), self.interval.numeric_value())
        except Exception as exc:
            self.error.setText(str(exc))
            return False
        self.accept()
        return True


_RECIPE_PRESETS = (
    ("single", "Single patch", "단일 사각 패치"),
    ("two_patch", "Two-patch flange", "2패치 플랜지"),
    ("l_bracket_3", "3-patch L-bracket", "3패치 L-브래킷"),
    ("t_gusset_4", "4-patch T-gusset", "4패치 T-거셋"),
    ("hollow_frame_4", "4-patch hollow frame", "4패치 중공 프레임"),
)


class StructuredRecipeBuilderDialog(QDialog):
    """Interactive coplanar single/multi-patch Quad4 & Sweep Hex8 recipe builder."""

    def __init__(self, parent=None, *, language=None, theme_mode=None, default_directory=None):
        super().__init__(parent)
        self.setObjectName("structuredRecipeBuilderDialog")
        self.ui_language = _resolve_dialog_language(language, parent)
        self.theme_mode = _resolve_dialog_theme(theme_mode, parent)
        self.default_directory = str(default_directory or default_asset_directory())
        self.saved_path: str | None = None
        self.setMinimumWidth(480)

        layout = QVBoxLayout(self)
        self.intro_label = QLabel()
        self.intro_label.setWordWrap(True)
        layout.addWidget(self.intro_label)

        self.form = QFormLayout()
        self.form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        layout.addLayout(self.form)

        self.preset = QComboBox()
        for key, en_label, ko_label in _RECIPE_PRESETS:
            self.preset.addItem(ko_label if self._ko() else en_label, key)
        self.form.addRow("프리셋 형상" if self._ko() else "Topology preset", self.preset)
        self._preset_label = self.form.labelForField(self.preset)

        self.mode = QComboBox()
        self.mode.addItem("평면 Quad4 (2D)" if self._ko() else "Planar Quad4 (2D)", "quad")
        self.mode.addItem("스윕 Hex8 (3D)" if self._ko() else "Sweep Hex8 (3D)", "hex")
        self.form.addRow("요소 계열" if self._ko() else "Element mode", self.mode)
        self._mode_label = self.form.labelForField(self.mode)

        self.unit = QComboBox()
        for u in ("mm", "cm", "m"):
            self.unit.addItem(u, u)
        self.form.addRow("길이 단위" if self._ko() else "Length unit", self.unit)
        self._unit_label = self.form.labelForField(self.unit)

        self.nx = NumericEdit(4, integer=True, minimum=1, maximum=10000)
        self.ny = NumericEdit(3, integer=True, minimum=1, maximum=10000)
        self.form.addRow("변 1–2 분할 (nx)" if self._ko() else "Edge 1–2 divisions (nx)", self.nx)
        self._nx_label = self.form.labelForField(self.nx)
        self.form.addRow("변 2–3 분할 (ny)" if self._ko() else "Edge 2–3 divisions (ny)", self.ny)
        self._ny_label = self.form.labelForField(self.ny)

        self.layers = NumericEdit(4, integer=True, minimum=1, maximum=10000)
        self.sweep_dz = NumericEdit(12.0, minimum=1e-9)
        self.form.addRow("스윕 층수 (layers)" if self._ko() else "Sweep layers", self.layers)
        self._layers_label = self.form.labelForField(self.layers)
        self.form.addRow("스윕 높이 (+Z)" if self._ko() else "Sweep thickness (+Z)", self.sweep_dz)
        self._dz_label = self.form.labelForField(self.sweep_dz)

        self.preview_summary = QLabel()
        self.preview_summary.setObjectName("structuredRecipePreview")
        self.preview_summary.setWordWrap(True)
        layout.addWidget(self.preview_summary)

        self.error = QLabel()
        self.error.setObjectName("inputError")
        self.error.setWordWrap(True)
        layout.addWidget(self.error)

        button_row = QHBoxLayout()
        button_row.addStretch()
        self.save_button = QPushButton()
        self.save_button.setObjectName("primaryAction")
        self.cancel_button = QPushButton()
        self.save_button.clicked.connect(self._save_and_accept)
        self.cancel_button.clicked.connect(self.reject)
        button_row.addWidget(self.save_button)
        button_row.addWidget(self.cancel_button)
        layout.addLayout(button_row)

        for combo in (self.preset, self.mode, self.unit):
            combo.currentIndexChanged.connect(self._refresh_preview)
        for field in (self.nx, self.ny, self.layers, self.sweep_dz):
            field.textChanged.connect(self._refresh_preview)

        self.apply_theme_mode(self.theme_mode)
        self.apply_ui_language(self.ui_language)
        self._refresh_preview()

    def _ko(self) -> bool:
        return self.ui_language == "ko"

    def apply_theme_mode(self, mode: str) -> None:
        self.theme_mode = "dark" if str(mode).strip().lower() == "dark" else "light"
        qss = build_stylesheet(self.theme_mode)
        if self.theme_mode == "light" and self._ko():
            qss += "\nQWidget { font-family: 'Malgun Gothic', 'Segoe UI'; }\n"
        self.setStyleSheet(qss)
        self.style().unpolish(self)
        self.style().polish(self)
        for child in self.findChildren(QWidget):
            child.style().unpolish(child)
            child.style().polish(child)
            QWidget.update(child)

    def apply_ui_language(self, lang: str) -> None:
        self.ui_language = "ko" if str(lang).strip().lower() == "ko" else "en"
        ko = self._ko()
        self.setWindowTitle("구조화 다중 패치 레시피 생성기" if ko else "Build structured mesh recipe")
        self.intro_label.setText(
            "공유 절점 위상이 검증된 평면 Quad4 / 스윕 Hex8 레시피(JSON)를 생성합니다."
            if ko
            else "Create a coplanar Quad4 or straight-sweep Hex8 recipe (JSON) with verified shared-edge topology."
        )
        with QSignalBlocker(self.preset):
            for idx, (_key, en_label, ko_label) in enumerate(_RECIPE_PRESETS):
                self.preset.setItemText(idx, ko_label if ko else en_label)
        with QSignalBlocker(self.mode):
            self.mode.setItemText(0, "평면 Quad4 (2D)" if ko else "Planar Quad4 (2D)")
            self.mode.setItemText(1, "스윕 Hex8 (3D)" if ko else "Sweep Hex8 (3D)")
        self._preset_label.setText("프리셋 형상" if ko else "Topology preset")
        self._mode_label.setText("요소 계열" if ko else "Element mode")
        self._unit_label.setText("길이 단위" if ko else "Length unit")
        self._nx_label.setText("변 1–2 분할 (nx)" if ko else "Edge 1–2 divisions (nx)")
        self._ny_label.setText("변 2–3 분할 (ny)" if ko else "Edge 2–3 divisions (ny)")
        self._layers_label.setText("스윕 층수 (layers)" if ko else "Sweep layers")
        self._dz_label.setText("스윕 높이 (+Z)" if ko else "Sweep thickness (+Z)")
        self.save_button.setText("저장 후 불러오기…" if ko else "Save & Load…")
        self.cancel_button.setText("취소" if ko else "Cancel")
        if self.theme_mode == "light":
            self.apply_theme_mode(self.theme_mode)
        self._refresh_preview()

    def build_recipe(self) -> dict:
        from ..application.structured_geometry import validate_recipe

        preset = self.preset.currentData()
        mode = self.mode.currentData()
        unit = self.unit.currentData()
        nx = self.nx.numeric_value()
        ny = self.ny.numeric_value()
        layers = None
        sweep_dz = None
        if mode == "hex":
            layers = self.layers.numeric_value()
            sweep_dz = float(self.sweep_dz.numeric_value())
            if sweep_dz <= 0:
                raise ValueError("Sweep thickness must be strictly positive")

        if preset == "single":
            spec = {
                "name": "single_patch",
                "mode": mode,
                "unit": unit,
                "corners": [
                    [0.0, 0.0, 0.0],
                    [16.0, 0.0, 0.0],
                    [16.0, 12.0, 0.0],
                    [0.0, 12.0, 0.0],
                ],
                "divisions": [nx, ny],
            }
        elif preset == "two_patch":
            spec = {
                "name": "two_patch_flange",
                "mode": mode,
                "unit": unit,
                "vertices": {
                    "v00": [0.0, 0.0, 0.0],
                    "v10": [12.0, 0.0, 0.0],
                    "v20": [24.0, 0.0, 0.0],
                    "v01": [0.0, 12.0, 0.0],
                    "v11": [12.0, 12.0, 0.0],
                    "v21": [24.0, 12.0, 0.0],
                },
                "patches": [
                    {"id": "flange_left", "corners": ["v00", "v10", "v11", "v01"], "divisions": [nx, ny]},
                    {"id": "flange_right", "corners": ["v10", "v20", "v21", "v11"], "divisions": [nx, ny]},
                ],
            }
        elif preset == "l_bracket_3":
            spec = {
                "name": "l_bracket_3patch",
                "mode": mode,
                "unit": unit,
                "vertices": {
                    "v00": [0.0, 0.0, 0.0],
                    "v10": [12.0, 0.0, 0.0],
                    "v20": [24.0, 0.0, 0.0],
                    "v01": [0.0, 12.0, 0.0],
                    "v11": [12.0, 12.0, 0.0],
                    "v21": [24.0, 12.0, 0.0],
                    "v02": [0.0, 24.0, 0.0],
                    "v12": [12.0, 24.0, 0.0],
                },
                "patches": [
                    {"id": "corner_hub", "corners": ["v00", "v10", "v11", "v01"], "divisions": [nx, ny]},
                    {"id": "arm_x", "corners": ["v10", "v20", "v21", "v11"], "divisions": [nx, ny]},
                    {"id": "arm_y", "corners": ["v01", "v11", "v12", "v02"], "divisions": [nx, ny]},
                ],
            }
        elif preset == "t_gusset_4":
            spec = {
                "name": "t_gusset_4patch",
                "mode": mode,
                "unit": unit,
                "vertices": {
                    "v10": [12.0, 0.0, 0.0],
                    "v20": [24.0, 0.0, 0.0],
                    "v01": [0.0, 12.0, 0.0],
                    "v11": [12.0, 12.0, 0.0],
                    "v21": [24.0, 12.0, 0.0],
                    "v31": [36.0, 12.0, 0.0],
                    "v02": [0.0, 24.0, 0.0],
                    "v12": [12.0, 24.0, 0.0],
                    "v22": [24.0, 24.0, 0.0],
                    "v32": [36.0, 24.0, 0.0],
                },
                "patches": [
                    {"id": "flange_left", "corners": ["v01", "v11", "v12", "v02"], "divisions": [nx, ny]},
                    {"id": "flange_center", "corners": ["v11", "v21", "v22", "v12"], "divisions": [nx, ny]},
                    {"id": "flange_right", "corners": ["v21", "v31", "v32", "v22"], "divisions": [nx, ny]},
                    {"id": "web_stem", "corners": ["v10", "v20", "v21", "v11"], "divisions": [nx, ny]},
                ],
            }
        elif preset == "hollow_frame_4":
            spec = {
                "name": "hollow_frame_4patch",
                "mode": mode,
                "unit": unit,
                "vertices": {
                    "o00": [0.0, 0.0, 0.0],
                    "o10": [20.0, 0.0, 0.0],
                    "o11": [20.0, 20.0, 0.0],
                    "o01": [0.0, 20.0, 0.0],
                    "i00": [5.0, 5.0, 0.0],
                    "i10": [15.0, 5.0, 0.0],
                    "i11": [15.0, 15.0, 0.0],
                    "i01": [5.0, 15.0, 0.0],
                },
                "patches": [
                    {"id": "frame_bottom", "corners": ["o00", "o10", "i10", "i00"], "divisions": [nx, ny]},
                    {"id": "frame_right", "corners": ["o10", "o11", "i11", "i10"], "divisions": [nx, ny]},
                    {"id": "frame_top", "corners": ["o11", "o01", "i01", "i11"], "divisions": [nx, ny]},
                    {"id": "frame_left", "corners": ["o01", "o00", "i00", "i01"], "divisions": [nx, ny]},
                ],
            }
        else:
            raise ValueError(f"Unknown structured recipe preset: {preset}")

        if mode == "hex":
            spec["vector"] = [0.0, 0.0, sweep_dz]
            spec["layers"] = layers
        validate_recipe(spec)
        return spec

    def _refresh_preview(self, *_):
        is_hex = self.mode.currentData() == "hex"
        self.layers.setVisible(is_hex)
        self._layers_label.setVisible(is_hex)
        self.sweep_dz.setVisible(is_hex)
        self._dz_label.setVisible(is_hex)
        try:
            from ..application.structured_geometry import validate_recipe

            spec = self.build_recipe()
            admission = validate_recipe(spec)
            patch_count = len(admission["singles"])
            elements = admission["expected_elements"]
            active_nodes = admission["expected_active_nodes"]
            shared_nodes = admission["expectation"].get("shared_nodes", 0)
            measure = admission["expected_measure"]
            unit = spec["unit"]
            if self._ko():
                measure_label = f"해석 부피 {measure:.6g} {unit}^3" if is_hex else f"해석 면적 {measure:.6g} {unit}^2"
                self.preview_summary.setText(
                    f"패치 {patch_count}개 · 예상 요소 {elements:,}개 · 활성 절점 {active_nodes:,}개 · "
                    f"공유 경계 절점 {shared_nodes:,}개\n{measure_label}"
                )
            else:
                measure_label = f"Analytic volume {measure:.6g} {unit}^3" if is_hex else f"Analytic area {measure:.6g} {unit}^2"
                self.preview_summary.setText(
                    f"{patch_count} patches · {elements:,} expected elements · {active_nodes:,} active nodes · "
                    f"{shared_nodes:,} shared interface nodes\n{measure_label}"
                )
            self.error.clear()
            self.save_button.setEnabled(True)
        except Exception as exc:
            self.preview_summary.setText(
                "유효한 분할 수와 양수 치수를 입력하세요." if self._ko() else "Enter valid positive divisions and sweep settings."
            )
            self.error.setText(str(exc))
            self.save_button.setEnabled(False)

    def save_recipe(self, path) -> str:
        spec = self.build_recipe()
        target = Path(path).expanduser().resolve()
        if not target.suffix:
            target = target.with_suffix(".json")
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(spec, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        target.write_text(raw, encoding="utf-8")
        self.saved_path = str(target)
        return self.saved_path

    def _save_and_accept(self):
        try:
            spec = self.build_recipe()
        except Exception as exc:
            self.error.setText(str(exc))
            return False
        default_name = f"{spec.get('name', 'structured_recipe')}_{spec['mode']}.json"
        initial = str(Path(self.default_directory) / default_name) if self.default_directory else default_name
        title = "구조화 메시 레시피 저장" if self._ko() else "Save structured mesh recipe"
        path, _ = QFileDialog.getSaveFileName(self, title, initial, "Recipe (*.json)")
        if not path:
            return False
        try:
            self.save_recipe(path)
        except Exception as exc:
            self.error.setText(str(exc))
            return False
        self.accept()
        return True


class MeshCandidatePanel(QWidget):
    """Reusable meshing & candidate review panel (hosted in a dock or MeshCandidateDialog)."""

    adopted = Signal(object)
    sessionEvent = Signal(dict)
    generationProgress = Signal(str, int, int)
    candidateStateChanged = Signal()
    closeRequested = Signal()

    def __init__(
        self,
        session,
        parent=None,
        *,
        viewport=None,
        host=None,
        backend=None,
        language=None,
        theme_mode=None,
        initial_source_kind=None,
        docked: bool = False,
        controls_provider=None,
    ):
        super().__init__(parent)
        self.setObjectName("meshCandidatePanel")
        self.session = session
        self._host = host if host is not None else parent
        self._docked = bool(docked)
        self._owns_viewport = not self._docked
        self.viewport = viewport
        self.backend = backend
        self._controls_provider = controls_provider
        self._start_hook = None
        self._completed_hook = None
        self._failed_hook = None
        self._accept_callback = None
        self._reject_callback = None
        self._unsubscribed = False
        self.ui_language = _resolve_dialog_language(language, self._host)
        self.theme_mode = _resolve_dialog_theme(theme_mode, self._host)
        self.candidate = None
        self.result = None
        self._task = None
        self._cancel = threading.Event()
        self._closing = False
        self._adopting = False
        self._reviewing = self._presenting = False
        self._running_job = False
        self._replacement_plan = None
        self._review_generation = 0
        self._task_review_generation = 0
        self._failing_criteria_ids: list[int] = []
        self._stamp = session.describe()
        self._seed_recipe = None
        self._seed_source = None
        self._geometry_vertex_ids: list[str] = []
        self.division_edits = []
        self.geometry_edits = []
        self._geometry_dirty = False

        panel_layout = QVBoxLayout(self)
        panel_layout.setContentsMargins(6 if self._docked else 8, 4 if self._docked else 6, 6 if self._docked else 8, 4 if self._docked else 6)
        panel_layout.setSpacing(4 if self._docked else 6)

        preview_bar = QHBoxLayout()
        preview_bar.setSpacing(6)
        self.preview_mode = QComboBox(self)
        self.preview_mode.addItem("물리 메시" if self._ko() else "Physical mesh", None)
        self.preview_mode.addItem("경계 표면" if self._ko() else "Boundary surfaces", 2)
        self.preview_mode.currentIndexChanged.connect(self.refresh_preview)
        preview_bar.addWidget(self.preview_mode)
        self.pick_hint = QLabel(
            "국부 세분화할 형상을 미리보기에서 클릭하세요." if self._ko()
            else "Click the preview to select an entity for local refinement.",
            self,
        )
        self.pick_hint.setWordWrap(True)
        preview_bar.addWidget(self.pick_hint, 1)
        panel_layout.addLayout(preview_bar)

        # Clean mode tab bar synchronized bidirectionally with self.source_kind
        self.mode_tabs = QTabBar(self)
        self.mode_tabs.setObjectName("meshModeTabs")
        self.mode_tabs.setExpanding(False)
        self.mode_tabs.setUsesScrollButtons(True)
        for en_tab, ko_tab in (
            ("Standard Gmsh", "표준 Gmsh"),
            ("General CAD Mesher", "범용 CAD 메셔"),
            ("Structured Recipe", "구조화 레시피"),
            ("Zone Hybrid V3", "영역 하이브리드 V3"),
            ("Revolved Sweep", "회전 스윕 (Hex8)"),
        ):
            self.mode_tabs.addTab(ko_tab if self._ko() else en_tab)
        panel_layout.addWidget(self.mode_tabs)

        self.mode_subtitle = QLabel(self)
        self.mode_subtitle.setObjectName("propertySubtitle")
        self.mode_subtitle.setWordWrap(True)
        panel_layout.addWidget(self.mode_subtitle)

        right_split = QSplitter(Qt.Orientation.Vertical, self)
        right_split.setObjectName("meshCandidateRightSplit")
        panel_layout.addWidget(right_split, 1)

        param_widget = QWidget(right_split)
        form_layout = QVBoxLayout(param_widget)
        form_layout.setContentsMargins(0, 2, 4, 4)
        form_layout.setSpacing(6)

        form = QFormLayout()
        self.form = form
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.DontWrapRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form.setHorizontalSpacing(8 if self._docked else 10)
        form.setVerticalSpacing(3 if self._docked else 5)
        form_layout.addLayout(form)
        self.source_kind = QComboBox()
        self.source_kind.addItem("CAD / XAO", "cad_gmsh")
        self.source_kind.addItem(
            "범용 CAD 메셔 (caelab-mesher Phase 1–3)" if self._ko() else "General CAD Mesher (caelab-mesher Phase 1–3)",
            "general_mesher",
        )
        self.source_kind.addItem(
            "구조화 사각 / 스윕 육면체 레시피" if self._ko() else "Structured quad / sweep hex recipe",
            "structured_recipe",
        )
        self.source_kind.addItem(
            "CAELab 메시 V3 (영역 육면체·쐐기·사면체)" if self._ko() else "CAELab Mesher V3 (Zone Hex/Wedge/Tet)",
            "mesher_v3",
        )
        self.source_kind.addItem(
            "회전 다중 블록 스윕 (Hex8)" if self._ko() else "Revolved Multi-Block Sweep (Hex8)",
            "revolved_hex_sweep",
        )
        form.addRow("소스 유형" if self._ko() else "Source type", self.source_kind)
        self._source_kind_label = form.labelForField(self.source_kind)
        self._source_kind_label.hide()
        self.source_kind.hide()

        self.source = QLineEdit()
        self.output = QLineEdit(default_asset_directory())
        for path_edit in (self.source, self.output):
            path_edit.textChanged.connect(
                lambda txt, e=path_edit: (
                    e.setToolTip(txt),
                    None if e.hasFocus() else e.setCursorPosition(0),
                )
            )
            path_edit.editingFinished.connect(lambda e=path_edit: e.setCursorPosition(0))
            path_edit.setToolTip(path_edit.text())
            path_edit.setCursorPosition(0)
        self._browse_buttons = []
        source_row = QHBoxLayout()
        source_row.addWidget(self.source)
        src_btn = QPushButton("찾아보기…" if self._ko() else "Browse…")
        src_btn.clicked.connect(self.browse_source)
        source_row.addWidget(src_btn)
        self._browse_buttons.append(src_btn)
        form.addRow("CAD / XAO", source_row)
        self.source_label = form.labelForField(source_row)

        # Source coordinate unit for BREP/STEP in Revolved mode
        self.source_unit = QComboBox()
        for unit in ("mm", "cm", "m"):
            self.source_unit.addItem(unit, unit)
        form.addRow("CAD 좌표 단위" if self._ko() else "CAD coordinate unit", self.source_unit)
        self._source_unit_label = form.labelForField(self.source_unit)

        # General CAD Mesher (caelab-mesher Phase 1-3) controls
        self.general_unit = QComboBox()
        for en_u, ko_u, val in (
            ("mm (millimeters)", "mm (밀리미터)", "mm"),
            ("cm (centimeters)", "cm (센티미터)", "cm"),
            ("m (meters)", "m (미터)", "m"),
            ("Auto from CAD file", "CAD 파일 단위 자동 감지", None),
        ):
            self.general_unit.addItem(ko_u if self._ko() else en_u, val)
        form.addRow("CAD 좌표 단위" if self._ko() else "Declared unit", self.general_unit)
        self._general_unit_label = form.labelForField(self.general_unit)

        self.general_dim_strat_widget = QWidget(self)
        dim_strat_layout = QHBoxLayout(self.general_dim_strat_widget)
        dim_strat_layout.setContentsMargins(0, 0, 0, 0)
        dim_strat_layout.setSpacing(6)
        self.general_dimension = QComboBox()
        self.general_dimension.addItem("3D 솔리드" if self._ko() else "3D solid", 3)
        self.general_dimension.addItem("2D 셸·평면" if self._ko() else "2D surface", 2)
        self.general_strategy = QComboBox()
        dim_strat_layout.addWidget(self.general_dimension, 2)
        dim_strat_layout.addWidget(self.general_strategy, 3)
        form.addRow("차원 · 전략" if self._ko() else "Dimension · Strategy", self.general_dim_strat_widget)
        self._general_dim_strat_label = form.labelForField(self.general_dim_strat_widget)

        self.general_order_msh_widget = QWidget(self)
        ord_msh_layout = QHBoxLayout(self.general_order_msh_widget)
        ord_msh_layout.setContentsMargins(0, 0, 0, 0)
        ord_msh_layout.setSpacing(6)
        self.general_order = QComboBox()
        self.general_order.addItem("1차 요소 (선형)" if self._ko() else "1st order (linear)", 1)
        self.general_order.addItem("2차 곡면 요소 (고차)" if self._ko() else "2nd order (curved)", 2)
        self.general_msh_version = QComboBox()
        self.general_msh_version.addItem("MSH 4.1", "4.1")
        self.general_msh_version.addItem("MSH 2.2 (사이드카)" if self._ko() else "MSH 2.2 (sidecar)", "2.2")
        ord_msh_layout.addWidget(self.general_order, 3)
        ord_msh_layout.addWidget(self.general_msh_version, 2)
        form.addRow("요소 차수 · 형식" if self._ko() else "Order · MSH", self.general_order_msh_widget)
        self._general_order_msh_label = form.labelForField(self.general_order_msh_widget)

        self.general_calculix = QCheckBox(
            "CalculiX (.inp) 변환 및 검증 포함" if self._ko() else "Include CalculiX (.inp) export verification"
        )
        form.addRow("", self.general_calculix)

        self.general_sizing_widget = QWidget(self)
        sizing_row = QHBoxLayout(self.general_sizing_widget)
        sizing_row.setContentsMargins(0, 0, 0, 0)
        sizing_row.setSpacing(5)
        self.general_h_max_rel = NumericEdit(minimum=0)
        self.general_h_max_rel.setMinimumWidth(52)
        self.general_h_max_rel.accept_value("0.08")
        self.general_deviation = NumericEdit(minimum=0)
        self.general_deviation.setMinimumWidth(52)
        self.general_deviation.accept_value("0.02")
        self.general_gradation = NumericEdit(minimum=0)
        self.general_gradation.setMinimumWidth(52)
        self.general_gradation.accept_value("0.25")
        self._general_hmax_cap = QLabel("h/D")
        self._general_hmax_cap.setObjectName("propertySubtitle")
        self._general_hmax_cap.setToolTip("최대 크기비 (h_max / D)" if self._ko() else "Relative max element size (h_max / D)")
        self._general_dev_cap = QLabel("δ/h")
        self._general_dev_cap.setObjectName("propertySubtitle")
        self._general_dev_cap.setToolTip("곡면 오차비 (δ / h)" if self._ko() else "Curvature deviation ratio (δ / h)")
        self._general_grad_cap = QLabel("변화율" if self._ko() else "Gradation")
        self._general_grad_cap.setObjectName("propertySubtitle")
        self._general_grad_cap.setToolTip("요소 크기 변화율 (gradation)" if self._ko() else "Element size gradation rate")
        sizing_row.addWidget(self._general_hmax_cap)
        sizing_row.addWidget(self.general_h_max_rel, 1)
        sizing_row.addWidget(self._general_dev_cap)
        sizing_row.addWidget(self.general_deviation, 1)
        sizing_row.addWidget(self._general_grad_cap)
        sizing_row.addWidget(self.general_gradation, 1)
        form.addRow("무차원 크기" if self._ko() else "Relative sizing", self.general_sizing_widget)
        self._general_sizing_label = form.labelForField(self.general_sizing_widget)

        self.general_criteria_profile = QComboBox()
        for en_p, ko_p, p_val in (
            ("General linear (general_linear)", "일반 선형 기준 (general_linear)", "general_linear"),
            ("CalculiX structural (calculix_structural)", "CalculiX 구조 기준 (calculix_structural)", "calculix_structural"),
            ("OpenRadioss explicit (radioss_explicit)", "OpenRadioss 양해법 기준 (radioss_explicit)", "radioss_explicit"),
            ("Strict linear (strict)", "엄격 선형 기준 (strict)", "strict"),
            ("None (skip criteria)", "기준 평가 안 함", None),
        ):
            self.general_criteria_profile.addItem(ko_p if self._ko() else en_p, p_val)
        form.addRow("품질 기준 프로파일" if self._ko() else "Criteria profile", self.general_criteria_profile)
        self._general_criteria_label = form.labelForField(self.general_criteria_profile)

        self.general_criteria_strict = QCheckBox(
            "기준 미충족 시 생성 차단 (엄격 모드)" if self._ko() else "Block generation on criteria failure (strict)"
        )
        form.addRow("", self.general_criteria_strict)

        self.general_controls_widget = QWidget(self)
        ctrl_row = QHBoxLayout(self.general_controls_widget)
        ctrl_row.setContentsMargins(0, 0, 0, 0)
        ctrl_row.setSpacing(6)
        self.general_controls_badge = QLabel(self.general_controls_widget)
        self.general_controls_badge.setObjectName("propertySubtitle")
        self.general_controls_badge.setWordWrap(True)
        self.general_controls_edit_button = QPushButton("상세 옵션…" if self._ko() else "Parameters…", self.general_controls_widget)
        self.general_controls_edit_button.clicked.connect(self._open_controls_dock)
        self.general_controls_edit_button.setVisible(hasattr(self._host, "open_mesh_controls"))
        ctrl_row.addWidget(self.general_controls_badge, 1)
        ctrl_row.addWidget(self.general_controls_edit_button)
        form.addRow("상세 메시 옵션" if self._ko() else "Mesh parameters", self.general_controls_widget)
        self._general_controls_label = form.labelForField(self.general_controls_widget)

        # CAELab Mesher V3 specific controls
        self.v3_solver_target = QComboBox()
        for en_lbl, ko_lbl, key in (
            ("OpenCourant / OpenRadioss (Hex8/Tet4/Type2 Tie)", "OpenCourant / OpenRadioss (Hex8·Tet4·Type2 타이드)", "opencourant"),
            ("CalculiX 2.21 (Hex/Wedge/Tet Conformal & *TIE)", "CalculiX 2.21 (Hex·Wedge·Tet 정합 및 *TIE)", "calculix"),
        ):
            self.v3_solver_target.addItem(ko_lbl if self._ko() else en_lbl, key)
        form.addRow("대상 솔버" if self._ko() else "Solver target", self.v3_solver_target)
        self._v3_solver_target_label = form.labelForField(self.v3_solver_target)

        self.v3_mode = QComboBox()
        for en_lbl, ko_lbl, key in (
            ("Conformal interface", "절점 공유 정합 (Conformal)", "conformal"),
            ("Tied interface (/INTER/TYPE2 · *TIE)", "타이드 접촉 인터페이스 (Tied)", "tied"),
        ):
            self.v3_mode.addItem(ko_lbl if self._ko() else en_lbl, key)
        form.addRow("경계면 연결 방식" if self._ko() else "Interface mode", self.v3_mode)
        self._v3_mode_label = form.labelForField(self.v3_mode)

        self.v3_order = QComboBox()
        for en_lbl, ko_lbl, val in (
            ("1st order (linear)", "1차 요소 (선형)", 1),
            ("2nd order (quadratic)", "2차 요소 (고차)", 2),
        ):
            self.v3_order.addItem(ko_lbl if self._ko() else en_lbl, val)
        form.addRow("요소 차수" if self._ko() else "Element order", self.v3_order)
        self._v3_order_label = form.labelForField(self.v3_order)

        self.allow_tet_fallback = QCheckBox(
            "구조화 영역 생성 불가 시 순수 사면체 대체 허용" if self._ko() else "Allow pure Tet fallback when structured zones fail"
        )
        form.addRow("", self.allow_tet_fallback)

        self.size = NumericEdit(minimum=0)
        self.size.setPlaceholderText("양수 목표 요소 크기" if self._ko() else "Positive target size")
        self.dimension = QComboBox()
        self.dimension.addItem("3D 사면체" if self._ko() else "3D tetrahedra", 3)
        self.dimension.addItem("2D 삼각형" if self._ko() else "2D triangles", 2)
        self.policy = QComboBox()
        for en_label, ko_label, key in (
            ("Preserve source topology", "원본 위상 유지", "preserve"),
            ("Conformal touching solids", "접촉 솔리드 정합", "conformal"),
            ("Verify independent solids", "독립 솔리드 검증", "independent"),
        ):
            self.policy.addItem(ko_label if self._ko() else en_label, key)
        form.addRow("전역 요소 크기" if self._ko() else "Global size", self.size)
        self._size_label = form.labelForField(self.size)
        form.addRow("메시 차원" if self._ko() else "Mesh", self.dimension)
        self._dimension_label = form.labelForField(self.dimension)
        form.addRow("경계면 정책" if self._ko() else "Interfaces", self.policy)
        self._policy_label = form.labelForField(self.policy)
        self.local_entity = QComboBox()
        self.local_entity.addItem("국부 세분화 없음" if self._ko() else "No local refinement", None)
        self.local_entity.currentIndexChanged.connect(self.highlight_entity)
        self.local_size = NumericEdit(minimum=0)
        form.addRow("세분화 대상" if self._ko() else "Refine entity", self.local_entity)
        self._local_entity_label = form.labelForField(self.local_entity)
        form.addRow("국부 요소 크기" if self._ko() else "Local size", self.local_size)
        self._local_size_label = form.labelForField(self.local_size)
        self.new_recipe_button = QPushButton("다중 패치 레시피 생성…" if self._ko() else "Build multi-patch recipe…")
        self.new_recipe_button.setObjectName("newStructuredRecipeButton")
        self.new_recipe_button.clicked.connect(self.build_new_recipe)
        form.addRow(self.new_recipe_button)
        self.project_recipe_button = QPushButton("프로젝트 레시피 열기…" if self._ko() else "Open project recipe…")
        self.project_recipe_button.setToolTip(
            "구조화 메시 채택 시 보관된 레시피 입력을 추출합니다."
            if self._ko()
            else "Use inputs saved when a structured mesh was adopted. Later mesh edits are not reconstructed."
        )
        self.project_recipe_button.clicked.connect(self.open_project_recipe)
        form.addRow(self.project_recipe_button)
        self.load_divisions_button = QPushButton("레시피 분할 불러오기" if self._ko() else "Load recipe divisions")
        self.load_divisions_button.clicked.connect(self.load_divisions)
        form.addRow(self.load_divisions_button)
        self.divisions = QTableWidget(0, 3)
        self.divisions.setHorizontalHeaderLabels(["패치", "변 1–2", "변 2–3"] if self._ko() else ["Patch", "Edge 1–2", "Edge 2–3"])
        self.divisions.verticalHeader().hide()
        self.divisions.verticalHeader().setDefaultSectionSize(28)
        self.divisions.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.divisions.setMinimumHeight(140)
        self.divisions.setMaximumHeight(180)
        self.divisions.setToolTip(
            "패치 모서리 순서를 따르는 분할 수이며, 공유 변은 분할 수가 일치해야 합니다."
            if self._ko()
            else "Segment counts along the patch's ordered corner edges, not global X/Y. Shared edges must agree."
        )
        form.addRow("패치 분할" if self._ko() else "Patch divisions", self.divisions)
        self._divisions_label = form.labelForField(self.divisions)
        self.layers = NumericEdit(integer=True, minimum=1, maximum=10000)
        self.layers.setAccessibleName("Shared sweep layers")
        self.layers.setToolTip(
            "전체 육면체 스윕 레시피가 공유하는 층수입니다."
            if self._ko()
            else "One sweep layer count for the whole hex recipe, shared by both patches."
        )
        self.layers.textChanged.connect(self._divisions_changed)
        form.addRow("스윕 층수" if self._ko() else "Sweep layers", self.layers)
        self._layers_label = form.labelForField(self.layers)
        self.geometry_toggle = QPushButton("단일 패치 형상 편집…" if self._ko() else "Edit single-patch geometry…")
        self.geometry_toggle.setCheckable(True)
        form.addRow(self.geometry_toggle)
        self.geometry_panel = QWidget()
        geometry_layout = QVBoxLayout(self.geometry_panel)
        geometry_layout.setContentsMargins(0, 0, 0, 0)
        self.geometry_hint = QLabel("변경한 형상을 새 레시피로 저장하세요." if self._ko() else "Save geometry changes as a new recipe.")
        self.geometry_hint.setToolTip(
            "모서리/공유 절점 순서는 입력 레시피를 따릅니다. 생성 전에 새 레시피로 저장하세요."
            if self._ko()
            else "Corner order follows the input. Save changed geometry as a new recipe before generation."
        )
        self.geometry_hint.setWordWrap(True)
        geometry_layout.addWidget(self.geometry_hint)
        self.geometry_form = QFormLayout()
        self.geometry_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        geometry_layout.addLayout(self.geometry_form)
        self.fork_button = QPushButton("새 레시피로 저장…" if self._ko() else "Save as new recipe…")
        self.fork_button.clicked.connect(self.fork_geometry)
        geometry_layout.addWidget(self.fork_button)
        self.geometry_toggle.toggled.connect(self._sync_geometry)
        form.addRow(self.geometry_panel)

        # Collapsible advanced drawer (output folder + random seed)
        self.advanced_toggle = QPushButton("▸ 고급 설정 (출력 폴더 · 시드)" if self._ko() else "▸ Advanced (asset folder · seed)")
        self.advanced_toggle.setObjectName("advancedToggle")
        self.advanced_toggle.setCheckable(True)
        form_layout.addWidget(self.advanced_toggle)
        self.advanced_panel = QWidget(self)
        adv_form = QFormLayout(self.advanced_panel)
        adv_form.setContentsMargins(6, 2, 0, 2)
        adv_form.setHorizontalSpacing(10)
        adv_form.setVerticalSpacing(4)
        out_row = QHBoxLayout()
        out_row.addWidget(self.output)
        out_btn = QPushButton("찾아보기…" if self._ko() else "Browse…")
        out_btn.clicked.connect(self.browse_output)
        out_row.addWidget(out_btn)
        self._browse_buttons.append(out_btn)
        adv_form.addRow("후보 자산 폴더" if self._ko() else "Candidate folder", out_row)
        self.output_label = adv_form.labelForField(out_row)
        self.general_seed = NumericEdit(integer=True, minimum=0)
        self.general_seed.accept_value("17")
        adv_form.addRow("난수 시드" if self._ko() else "Seed", self.general_seed)
        self._general_seed_label = adv_form.labelForField(self.general_seed)
        self.advanced_panel.hide()
        self.advanced_toggle.toggled.connect(self._toggle_advanced)
        form_layout.addWidget(self.advanced_panel)

        self.generate_button = QPushButton("후보 메시 생성" if self._ko() else "Generate candidate")
        self.generate_button.setObjectName("primaryAction")
        self.cancel_job = QPushButton("생성 취소" if self._ko() else "Cancel generation")
        self.cancel_job.setMinimumWidth(88)
        self.cancel_job.setEnabled(False)
        self.generate_button.clicked.connect(self.generate)
        self.cancel_job.clicked.connect(self._cancel.set)

        self.open_button = QPushButton("저장된 후보 열기…" if self._ko() else "Open saved candidate…")
        self.open_button.clicked.connect(self.open_candidate)
        form_layout.addWidget(self.open_button)
        form_layout.addStretch(1)
        right_split.addWidget(param_widget)

        # Keep Generate/Cancel action bar always visible between top parameters and bottom results
        gen_bar = QWidget(self)
        gen_bar_layout = QVBoxLayout(gen_bar)
        gen_bar_layout.setContentsMargins(0, 2, 4, 2)
        gen_bar_layout.setSpacing(3)
        row = QHBoxLayout()
        row.addWidget(self.generate_button, 3)
        row.addWidget(self.cancel_job, 2)
        gen_bar_layout.addLayout(row)

        # Live checkpoint progress indicator (for General CAD Mesher)
        self.progress_widget = QWidget(gen_bar)
        prog_layout = QVBoxLayout(self.progress_widget)
        prog_layout.setContentsMargins(0, 0, 0, 0)
        prog_layout.setSpacing(3)
        self.progress_bar = QProgressBar(self.progress_widget)
        self.progress_bar.setRange(0, 6)
        self.progress_bar.setValue(0)
        self.progress_stage_label = QLabel(self.progress_widget)
        self.progress_stage_label.setObjectName("propertySubtitle")
        prog_layout.addWidget(self.progress_bar)
        prog_layout.addWidget(self.progress_stage_label)
        self.progress_widget.hide()
        gen_bar_layout.addWidget(self.progress_widget)

        results_scroll = QScrollArea(right_split)
        self.results_scroll = results_scroll
        results_scroll.setFrameShape(QFrame.Shape.NoFrame)
        results_scroll.setWidgetResizable(True)
        results_widget = QWidget()
        results_layout = QVBoxLayout(results_widget)
        results_layout.setContentsMargins(0, 4, 4, 2)
        results_layout.setSpacing(6)

        self.summary = QLabel("후보 없음. 생성 자체는 모델을 변경하지 않습니다." if self._ko()
                              else "No candidate. Generation does not change the model.")
        self.summary.setWordWrap(True)
        results_layout.addWidget(self.summary)

        # Live candidate metrics & solver gate admissibility readout (unified compact card)
        self.readout_frame = QFrame(results_widget)
        self.readout_frame.setObjectName("candidateMetricsReadout")
        readout_layout = QVBoxLayout(self.readout_frame)
        readout_layout.setContentsMargins(8, 5, 8, 5)
        readout_layout.setSpacing(3)
        self.readout_title = QLabel()
        self.readout_title.setObjectName("groupTitle")
        self.family_counts_label = QLabel()
        self.family_counts_label.setObjectName("familyCountsReadout")
        self.family_counts_label.setWordWrap(True)
        self.volume_error_label = QLabel()
        self.volume_error_label.setObjectName("volumeErrorReadout")
        self.volume_error_label.setWordWrap(True)
        self.jacobian_sicn_label = QLabel()
        self.jacobian_sicn_label.setObjectName("jacobianSicnReadout")
        self.jacobian_sicn_label.setWordWrap(True)
        self.ccx_gate_badge = QLabel()
        self.ccx_gate_badge.setObjectName("ccxSolverBadge")
        self.ccx_gate_badge.setWordWrap(True)
        self.radioss_gate_badge = QLabel()
        self.radioss_gate_badge.setObjectName("radiossSolverBadge")
        self.radioss_gate_badge.setWordWrap(True)
        gate_row = QHBoxLayout()
        gate_row.setContentsMargins(0, 1, 0, 1)
        gate_row.setSpacing(6)
        gate_row.addWidget(self.ccx_gate_badge, 1)
        gate_row.addWidget(self.radioss_gate_badge, 1)
        for widget in (
            self.readout_title,
            self.family_counts_label,
            self.volume_error_label,
            self.jacobian_sicn_label,
        ):
            readout_layout.addWidget(widget)
        readout_layout.addLayout(gate_row)

        # Phase 2/3 contextual sub-section (merged cleanly inside #candidateMetricsReadout)
        self.general_phase_card = QFrame(self.readout_frame)
        self.general_phase_card.setObjectName("generalPhaseCard")
        phase_layout = QVBoxLayout(self.general_phase_card)
        phase_layout.setContentsMargins(0, 3, 0, 0)
        phase_layout.setSpacing(2)
        self.general_phase_title = QLabel()
        self.general_phase_title.setObjectName("groupTitle")
        self.general_phase_title.hide()
        self.general_hybrid_label = QLabel()
        self.general_hybrid_label.setObjectName("generalHybridReadout")
        self.general_hybrid_label.setWordWrap(True)
        self.general_high_order_label = QLabel()
        self.general_high_order_label.setObjectName("generalHighOrderReadout")
        self.general_high_order_label.setWordWrap(True)
        self.general_criteria_label = QLabel()
        self.general_criteria_label.setObjectName("generalCriteriaReadout")
        self.general_criteria_label.setWordWrap(True)
        self.highlight_failing_button = QPushButton(
            "불합격 요소 3D 강조" if self._ko() else "Highlight failing elements"
        )
        self.highlight_failing_button.clicked.connect(self._highlight_failing_criteria_cells)
        self.highlight_failing_button.hide()
        for widget in (
            self.general_phase_title,
            self.general_hybrid_label,
            self.general_high_order_label,
            self.general_criteria_label,
            self.highlight_failing_button,
        ):
            phase_layout.addWidget(widget)
        self.general_phase_card.hide()
        readout_layout.addWidget(self.general_phase_card)
        self.readout_frame.hide()
        results_layout.addWidget(self.readout_frame)

        self._timestep_report = None
        self.timestep_notice = QLabel(results_widget)
        self.timestep_notice.setObjectName("timestepNotice")
        self.timestep_notice.setWordWrap(True)
        self.timestep_notice.hide()
        results_layout.addWidget(self.timestep_notice)

        self.quality = QTableWidget(0, 4)
        self.quality.setHorizontalHeaderLabels(["요소", "유형", "품질", "상태"] if self._ko() else ["Element", "Type", "Quality", "Status"])
        self.quality.verticalHeader().hide()
        self.quality.verticalHeader().setDefaultSectionSize(20)
        self.quality.horizontalHeader().setStretchLastSection(True)
        self.quality.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.quality.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.quality.setAlternatingRowColors(True)
        self.quality.itemSelectionChanged.connect(self.highlight_quality)
        self.quality.setMaximumHeight(165)
        results_layout.addWidget(self.quality)
        adopt_form = QFormLayout()
        adopt_form.setHorizontalSpacing(10)
        adopt_form.setVerticalSpacing(4)
        self.adopt_form = adopt_form
        results_layout.addLayout(adopt_form)
        self.length = QComboBox()
        self.length.addItem("미지정 소스 단위 선언" if self._ko() else "Declare unknown source units", None)
        for unit in ("mm", "cm", "m"):
            self.length.addItem(unit, unit)
        self.material = QComboBox()
        self.section = QComboBox()
        adopt_form.addRow("길이 단위" if self._ko() else "Length unit", self.length)
        self._length_label = adopt_form.labelForField(self.length)
        adopt_form.addRow("재료" if self._ko() else "Material", self.material)
        self._material_label = adopt_form.labelForField(self.material)
        adopt_form.addRow("단면 속성" if self._ko() else "Section", self.section)
        self._section_label = adopt_form.labelForField(self.section)
        self.replace = QListWidget()
        self.replace.setMaximumHeight(85)
        adopt_form.addRow("교체할 PART\n(선택)" if self._ko() else "Replace parts\n(optional)", self.replace)
        self._replace_label = adopt_form.labelForField(self.replace)
        self._fill_references()
        self.replacement_details = QTextBrowser()
        self.replacement_details.setObjectName("cadReplacementReview")
        self.replacement_details.setMinimumHeight(110)
        results_layout.addWidget(self.replacement_details)
        self.replacement_reviewed = QCheckBox("교체 영향 검토 완료" if self._ko() else "Replacement reviewed")
        self.replacement_reviewed.setToolTip(
            "교체 대상과 재연결이 필요한 조건 대상을 검토했습니다."
            if self._ko()
            else "I reviewed the replacement and targets that will become stale."
        )
        self.replacement_reviewed.setAccessibleName("Replacement and stale targets reviewed")
        self.replacement_reviewed.toggled.connect(self._sync_adoption)
        results_layout.addWidget(self.replacement_reviewed)
        results_layout.addStretch(1)
        results_scroll.setWidget(results_widget)
        bottom_host = QWidget(right_split)
        bottom_layout = QVBoxLayout(bottom_host)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        bottom_layout.setSpacing(2)
        bottom_layout.addWidget(gen_bar)
        bottom_layout.addWidget(results_scroll, 1)
        right_split.addWidget(bottom_host)
        right_split.setStretchFactor(0, 0)
        right_split.setStretchFactor(1, 1)
        right_split.setSizes([250, 520] if self._docked else [272, 498])
        self.error = QLabel(self)
        self.error.setWordWrap(True)
        self.error.setObjectName("inputError")
        panel_layout.addWidget(self.error)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.workspace_preview_button = QPushButton(
            "워크스페이스 3D 뷰로 보내기" if self._ko() else "Inspect in workspace 3D"
        )
        self.workspace_preview_button.setObjectName("workspacePreviewButton")
        self.workspace_preview_button.clicked.connect(self.send_to_workspace_preview)
        self.workspace_preview_button.setVisible(not self._docked and hasattr(self._host, "preview_candidate_mesh"))
        self.workspace_preview_button.setEnabled(False)
        self.review_button = QPushButton("교체 검토" if self._ko() else "Review replacement")
        self.review_button.clicked.connect(self.review_replacement)
        self.adopt_button = QPushButton("후보 채택" if self._ko() else "Adopt candidate")
        self.adopt_button.setObjectName("primaryAction")
        self.adopt_button.setEnabled(False)
        self.close_button = QPushButton("닫기" if self._ko() else "Close")
        self.close_button.setVisible(not self._docked)
        self.adopt_button.clicked.connect(self.adopt)
        self.close_button.clicked.connect(self.closeRequested.emit)
        buttons.addWidget(self.workspace_preview_button)
        buttons.addWidget(self.review_button)
        buttons.addWidget(self.adopt_button)
        buttons.addWidget(self.close_button)
        panel_layout.addLayout(buttons)

        self.mode_tabs.currentChanged.connect(self._mode_tab_changed)
        self.source_kind.currentIndexChanged.connect(self._source_changed)
        self.source.textChanged.connect(self._recipe_source_changed)
        for field in (self.size, self.local_size, self.general_h_max_rel, self.general_deviation, self.general_gradation, self.general_seed):
            field.textChanged.connect(self._cad_inputs_changed)
        for field in (
            self.dimension, self.policy, self.source_unit,
            self.v3_solver_target, self.v3_mode, self.v3_order,
            self.general_unit, self.general_strategy, self.general_order,
            self.general_msh_version, self.general_criteria_profile,
        ):
            field.currentIndexChanged.connect(self._cad_inputs_changed)
        self.general_dimension.currentIndexChanged.connect(self._general_dimension_changed)
        self.general_criteria_profile.currentIndexChanged.connect(self._sync_general_criteria_strict)
        self.general_calculix.toggled.connect(self._cad_inputs_changed)
        self.general_criteria_strict.toggled.connect(self._cad_inputs_changed)
        self.allow_tet_fallback.toggled.connect(self._cad_inputs_changed)
        for field in (self.material, self.section, self.length):
            field.currentIndexChanged.connect(self._invalidate_replacement)
        self.material.currentIndexChanged.connect(self._update_timestep_notice)
        self.length.currentIndexChanged.connect(self._update_timestep_notice)
        self.replace.itemChanged.connect(self._invalidate_replacement)
        self.local_entity.currentIndexChanged.connect(self._local_selection_changed)
        self.generationProgress.connect(self._on_generation_progress, Qt.ConnectionType.QueuedConnection)
        self.sessionEvent.connect(self._session_changed)
        self._unsubscribe_fn = session.subscribe(self.sessionEvent.emit)
        self.destroyed.connect(self._unsubscribe)
        self._sync_general_strategies()
        self._sync_general_criteria_strict()
        self.refresh_controls_badge()
        if self.theme_mode == "dark" or theme_mode is not None or self._ko():
            self.apply_theme_mode(self.theme_mode)
        if initial_source_kind is not None:
            idx = self.source_kind.findData(initial_source_kind)
            if idx >= 0:
                self.source_kind.setCurrentIndex(idx)
        self._sync_mode_tabs()
        self._source_controls()
        self._sync_adoption()

    def _unsubscribe(self, *_args):
        if not getattr(self, "_unsubscribed", False):
            self._unsubscribed = True
            self._unsubscribe_fn()

    def set_controls_provider(self, provider) -> None:
        self._controls_provider = provider
        self.refresh_controls_badge()

    def _open_controls_dock(self) -> None:
        if self._host is not None and hasattr(self._host, "open_mesh_controls"):
            self._host.open_mesh_controls()

    def _active_mesh_controls(self):
        if not callable(self._controls_provider):
            return None
        controls = self._controls_provider()
        if controls is not None:
            controls.to_dict()
        return controls

    def refresh_controls_badge(self, *_args) -> None:
        ko = self._ko()
        try:
            controls = self._active_mesh_controls()
        except Exception:
            controls = None
        if controls is None:
            self.general_controls_badge.setText("전역 기준 크기 사용 (국부 규칙 없음)" if ko else "Global size only (0 local rules)")
            return
        n_rules = (
            len(controls.edge_divisions)
            + len(controls.washers)
            + len(controls.curvature)
            + len(controls.entity_sizing)
            + (1 if controls.protection is not None else 0)
        )
        self.general_controls_badge.setText(
            f"적용된 국부 크기 규칙 {n_rules}건" if ko else f"{n_rules} local sizing rule(s) active"
        )

    def _ko(self) -> bool:
        return self.ui_language == "ko"

    def _general(self) -> bool:
        return self.source_kind.currentData() == "general_mesher"

    def _v3(self) -> bool:
        return self.source_kind.currentData() == "mesher_v3"

    def _hybrid(self) -> bool:
        return (
            self.source_kind.currentData() == "hybrid_hex_core"
            or type(self.candidate).__name__ in ("HybridHexCoreCandidate", "HybridAssemblyCandidate")
        )

    def _revolved(self) -> bool:
        return self.source_kind.currentData() == "revolved_hex_sweep"

    def _mode_tab_changed(self, tab_index: int) -> None:
        if 0 <= tab_index < self.source_kind.count() and self.source_kind.currentIndex() != tab_index:
            self.source_kind.setCurrentIndex(tab_index)

    def _sync_mode_tabs(self) -> None:
        idx = self.source_kind.currentIndex()
        if 0 <= idx < self.mode_tabs.count() and self.mode_tabs.currentIndex() != idx:
            with QSignalBlocker(self.mode_tabs):
                self.mode_tabs.setCurrentIndex(idx)

    def _toggle_advanced(self, checked: bool) -> None:
        self.advanced_panel.setVisible(bool(checked))
        if self._ko():
            self.advanced_toggle.setText(
                "▾ 고급 설정 (출력 폴더 · 시드)" if checked else "▸ 고급 설정 (출력 폴더 · 시드)"
            )
        else:
            self.advanced_toggle.setText(
                "▾ Advanced (asset folder · seed)" if checked else "▸ Advanced (asset folder · seed)"
            )

    def _sync_general_strategies(self) -> None:
        dim = int(self.general_dimension.currentData() or 3)
        ko = self._ko()
        prev = self.general_strategy.currentData()
        choices = (
            (
                ("auto", "자동 (최적 전략)", "Auto (best strategy)"),
                ("tet", "사면체 (Tet)", "Tetrahedra (Tet)"),
                ("hex-dominant", "육면체 우선 (Hex-dominant)", "Hex-dominant hybrid"),
            )
            if dim == 3
            else (
                ("quad-dominant", "사각형 우선 (Quad-dominant)", "Quad-dominant"),
                ("tri", "삼각형 (Tri)", "Triangles (Tri)"),
            )
        )
        with QSignalBlocker(self.general_strategy):
            self.general_strategy.clear()
            for key, ko_lbl, en_lbl in choices:
                self.general_strategy.addItem(ko_lbl if ko else en_lbl, key)
            idx = self.general_strategy.findData(prev)
            self.general_strategy.setCurrentIndex(idx if idx >= 0 else 0)
        if dim != 3:
            self.general_calculix.setChecked(False)
            self.general_calculix.setEnabled(False)
        else:
            self.general_calculix.setEnabled(not self._running_job)

    def _general_dimension_changed(self, *_args) -> None:
        self._sync_general_strategies()
        self._cad_inputs_changed()

    def _sync_general_criteria_strict(self, *_args) -> None:
        profile = self.general_criteria_profile.currentData()
        if profile is None:
            with QSignalBlocker(self.general_criteria_strict):
                self.general_criteria_strict.setChecked(False)
            self.general_criteria_strict.setEnabled(False)
        elif profile == "strict":
            with QSignalBlocker(self.general_criteria_strict):
                self.general_criteria_strict.setChecked(True)
            self.general_criteria_strict.setEnabled(False)
        else:
            self.general_criteria_strict.setEnabled(not self._running_job)

    def _on_generation_progress(self, stage: str, completed: int, total: int) -> None:
        ko = self._ko()
        labels = {
            "cad": ("1/6 CAD 형상 분석 중…", "1/6 Analyzing CAD geometry…"),
            "surface": ("2/6 표면 메시 생성 중…", "2/6 Generating surface mesh…"),
            "volume": ("3/6 체적 메시 생성 중…", "3/6 Generating volume mesh…"),
            "surface_only": ("3/6 2D 표면 메시 마무리 중…", "3/6 Finalizing 2D surface mesh…"),
            "quality": ("4/6 요소 품질·인증 평가 중…", "4/6 Evaluating quality & certification…"),
            "linear_order": ("5/6 1차 선형 요소 검증 중…", "5/6 Verifying linear elements…"),
            "quadratic_order": ("5/6 2차 곡면 요소 Bernstein 인증 중…", "5/6 Certifying quadratic Bernstein bounds…"),
            "export": ("5/6 솔버 파일·리포트 기록 중…", "5/6 Writing mesh & report assets…"),
            "verified": ("6/6 검증 완료", "6/6 Verification complete"),
        }
        self.progress_bar.setRange(0, max(1, int(total)))
        self.progress_bar.setValue(max(0, min(int(completed), int(total))))
        ko_txt, en_txt = labels.get(stage, (f"{completed}/{total} 처리 중…", f"{completed}/{total} running…"))
        self.progress_stage_label.setText(ko_txt if ko else en_txt)
        self.progress_widget.show()

    def _active_viewport(self):
        if self._docked and self._host is not None:
            return getattr(self._host, "viewport", None)
        return self.viewport

    def _highlight_failing_criteria_cells(self) -> None:
        if self._active_viewport() is None or self.candidate is None or not self._failing_criteria_ids:
            return
        self._highlight(list(self._failing_criteria_ids))

    def _style_solver_badge(self, label: QLabel, passed: bool) -> None:
        palette = tokens_for_theme(self.theme_mode)
        bg = palette["ok_surface"] if passed else palette["bad_surface"]
        fg = palette["ok_text"] if passed else palette["bad_text"]
        bd = palette["ok_border"] if passed else palette["bad_border"]
        label.setProperty("solverAdmissible", bool(passed))
        label.setStyleSheet(
            f"background: {bg}; color: {fg}; border: 1px solid {bd}; "
            "border-radius: 2px; padding: 3px 6px; font-weight: 600; font-size: 10px;"
        )

    def send_to_workspace_preview(self) -> bool:
        host = self._host
        if self.candidate is None or host is None or not hasattr(host, "preview_candidate_mesh"):
            return False
        ko = self._ko()
        src_name = Path(self.source.text()).name if self.source.text().strip() else ""
        if self._general() or type(self.candidate).__name__ == "GeneralMesherCandidate":
            title = f"{src_name} — 범용 CAD 메셔" if ko else f"{src_name} — General CAD Mesher"
        elif isinstance(self.candidate, MesherV3Candidate) or self._v3():
            title = f"{src_name} — CAELab 메시 V3" if ko else f"{src_name} — CAELab Mesher V3"
        elif self._hybrid():
            title = f"{src_name} — 하이브리드 육면체 코어" if ko else f"{src_name} — Hybrid Hex-Core"
        elif self._revolved():
            title = f"{src_name} — 회전 다중 블록 스윕 (Hex8)" if ko else f"{src_name} — Revolved Sweep (Hex8)"
        else:
            title = src_name or None
        host.preview_candidate_mesh(self.candidate, title=title.strip(" —") if title else None)
        return True

    def apply_theme_mode(self, mode: str) -> None:
        self.theme_mode = "dark" if str(mode).strip().lower() == "dark" else "light"
        qss = build_stylesheet(self.theme_mode)
        if self.theme_mode == "light" and self._ko():
            qss += "\nQWidget { font-family: 'Malgun Gothic', 'Segoe UI'; }\n"
        self.setStyleSheet(qss)
        self.style().unpolish(self)
        self.style().polish(self)
        for child in self.findChildren(QWidget):
            child.style().unpolish(child)
            child.style().polish(child)
            QWidget.update(child)
        for ve in self.geometry_edits:
            _style_vector_edit(ve, self.theme_mode)
        if self._owns_viewport and self.viewport is not None and hasattr(self.viewport, "set_theme_mode"):
            self.viewport.set_theme_mode(self.theme_mode)
        self._update_timestep_notice()
        if self.candidate is not None and self.readout_frame.isVisible():
            self._update_readout_card(self.candidate)

    def apply_ui_language(self, lang: str) -> None:
        self.ui_language = "ko" if str(lang).strip().lower() == "ko" else "en"
        ko = self._ko()
        with QSignalBlocker(self.preview_mode):
            self.preview_mode.setItemText(0, "물리 메시" if ko else "Physical mesh")
            self.preview_mode.setItemText(1, "경계 표면" if ko else "Boundary surfaces")
        with QSignalBlocker(self.mode_tabs):
            for i, (en_tab, ko_tab) in enumerate((
                ("Standard Gmsh", "표준 Gmsh"),
                ("General CAD Mesher", "범용 CAD 메셔"),
                ("Structured Recipe", "구조화 레시피"),
                ("Zone Hybrid V3", "영역 하이브리드 V3"),
                ("Revolved Sweep", "회전 스윕 (Hex8)"),
            )):
                self.mode_tabs.setTabText(i, ko_tab if ko else en_tab)
        with QSignalBlocker(self.source_kind):
            self.source_kind.setItemText(1, "범용 CAD 메셔 (caelab-mesher Phase 1–3)" if ko else "General CAD Mesher (caelab-mesher Phase 1–3)")
            self.source_kind.setItemText(2, "구조화 사각 / 스윕 육면체 레시피" if ko else "Structured quad / sweep hex recipe")
            self.source_kind.setItemText(
                3,
                "CAELab 메시 V3 (영역 육면체·쐐기·사면체)" if ko else "CAELab Mesher V3 (Zone Hex/Wedge/Tet)",
            )
            self.source_kind.setItemText(
                4,
                "회전 다중 블록 스윕 (Hex8)" if ko else "Revolved Multi-Block Sweep (Hex8)",
            )
        with QSignalBlocker(self.general_unit):
            self.general_unit.setItemText(0, "mm (밀리미터)" if ko else "mm (millimeters)")
            self.general_unit.setItemText(1, "cm (센티미터)" if ko else "cm (centimeters)")
            self.general_unit.setItemText(2, "m (미터)" if ko else "m (meters)")
            self.general_unit.setItemText(3, "CAD 파일 단위 자동 감지" if ko else "Auto from CAD file")
        with QSignalBlocker(self.general_dimension):
            self.general_dimension.setItemText(0, "3D 솔리드" if ko else "3D solid")
            self.general_dimension.setItemText(1, "2D 셸·평면" if ko else "2D surface")
        self._sync_general_strategies()
        with QSignalBlocker(self.general_order):
            self.general_order.setItemText(0, "1차 요소 (선형)" if ko else "1st order (linear)")
            self.general_order.setItemText(1, "2차 곡면 요소 (고차)" if ko else "2nd order (curved)")
        with QSignalBlocker(self.general_msh_version):
            self.general_msh_version.setItemText(0, "MSH 4.1")
            self.general_msh_version.setItemText(1, "MSH 2.2 (사이드카)" if ko else "MSH 2.2 (sidecar)")
        self.general_calculix.setText(
            "CalculiX (.inp) 변환 및 검증 포함" if ko else "Include CalculiX (.inp) export verification"
        )
        self._general_hmax_cap.setText("h/D")
        self._general_hmax_cap.setToolTip("최대 크기비 (h_max / D)" if ko else "Relative max element size (h_max / D)")
        self._general_dev_cap.setText("δ/h")
        self._general_dev_cap.setToolTip("곡면 오차비 (δ / h)" if ko else "Curvature deviation ratio (δ / h)")
        self._general_grad_cap.setText("변화율" if ko else "Gradation")
        self._general_grad_cap.setToolTip("요소 크기 변화율 (gradation)" if ko else "Element size gradation rate")
        with QSignalBlocker(self.general_criteria_profile):
            self.general_criteria_profile.setItemText(0, "일반 선형 기준 (general_linear)" if ko else "General linear (general_linear)")
            self.general_criteria_profile.setItemText(1, "CalculiX 구조 기준 (calculix_structural)" if ko else "CalculiX structural (calculix_structural)")
            self.general_criteria_profile.setItemText(2, "OpenRadioss 양해법 기준 (radioss_explicit)" if ko else "OpenRadioss explicit (radioss_explicit)")
            self.general_criteria_profile.setItemText(3, "엄격 선형 기준 (strict)" if ko else "Strict linear (strict)")
            self.general_criteria_profile.setItemText(4, "기준 평가 안 함" if ko else "None (skip criteria)")
        self.general_criteria_strict.setText(
            "기준 미충족 시 생성 차단 (엄격 모드)" if ko else "Block generation on criteria failure (strict)"
        )
        self._general_unit_label.setText("CAD 좌표 단위" if ko else "Declared unit")
        self._general_dim_strat_label.setText("차원 · 전략" if ko else "Dimension · Strategy")
        self._general_order_msh_label.setText("요소 차수 · 형식" if ko else "Order · MSH")
        self._general_sizing_label.setText("무차원 크기" if ko else "Relative sizing")
        self._general_criteria_label.setText("품질 기준 프로파일" if ko else "Criteria profile")
        self._general_controls_label.setText("상세 메시 옵션" if ko else "Mesh parameters")
        self.general_controls_edit_button.setText("상세 옵션…" if ko else "Parameters…")
        self.refresh_controls_badge()
        self._general_seed_label.setText("난수 시드" if ko else "Seed")
        self._toggle_advanced(self.advanced_toggle.isChecked())
        self.highlight_failing_button.setText("불합격 요소 3D 강조" if ko else "Highlight failing elements")
        with QSignalBlocker(self.v3_solver_target):
            self.v3_solver_target.setItemText(
                0,
                "OpenCourant / OpenRadioss (Hex8·Tet4·Type2 타이드)" if ko else "OpenCourant / OpenRadioss (Hex8/Tet4/Type2 Tie)",
            )
            self.v3_solver_target.setItemText(
                1,
                "CalculiX 2.21 (Hex·Wedge·Tet 정합 및 *TIE)" if ko else "CalculiX 2.21 (Hex/Wedge/Tet Conformal & *TIE)",
            )
        with QSignalBlocker(self.v3_mode):
            self.v3_mode.setItemText(0, "절점 공유 정합 (Conformal)" if ko else "Conformal interface")
            self.v3_mode.setItemText(1, "타이드 접촉 인터페이스 (Tied)" if ko else "Tied interface (/INTER/TYPE2 · *TIE)")
        with QSignalBlocker(self.v3_order):
            self.v3_order.setItemText(0, "1차 요소 (선형)" if ko else "1st order (linear)")
            self.v3_order.setItemText(1, "2차 요소 (고차)" if ko else "2nd order (quadratic)")
        self._source_kind_label.setText("소스 유형" if ko else "Source type")
        self.output_label.setText("후보 자산 폴더" if ko else "Candidate folder")
        self._source_unit_label.setText("CAD 좌표 단위" if ko else "CAD coordinate unit")
        self._v3_solver_target_label.setText("대상 솔버" if ko else "Solver target")
        self._v3_mode_label.setText("경계면 연결 방식" if ko else "Interface mode")
        self._v3_order_label.setText("요소 차수" if ko else "Element order")
        self.allow_tet_fallback.setText(
            "구조화 영역 생성 불가 시 순수 사면체 대체 허용" if ko else "Allow pure Tet fallback when structured zones fail"
        )
        for btn in self._browse_buttons:
            btn.setText("찾아보기…" if ko else "Browse…")
        self.size.setPlaceholderText("양수 목표 요소 크기" if ko else "Positive target size")
        with QSignalBlocker(self.dimension):
            self.dimension.setItemText(0, "3D 사면체" if ko else "3D tetrahedra")
            self.dimension.setItemText(1, "2D 삼각형" if ko else "2D triangles")
        with QSignalBlocker(self.policy):
            self.policy.setItemText(0, "원본 위상 유지" if ko else "Preserve source topology")
            self.policy.setItemText(1, "접촉 솔리드 정합" if ko else "Conformal touching solids")
            self.policy.setItemText(2, "독립 솔리드 검증" if ko else "Verify independent solids")
        self._size_label.setText("전역 요소 크기" if ko else "Global size")
        self._dimension_label.setText("메시 차원" if ko else "Mesh")
        self._policy_label.setText("경계면 정책" if ko else "Interfaces")
        self._local_size_label.setText("국부 요소 크기" if ko else "Local size")
        self.new_recipe_button.setText("다중 패치 레시피 생성…" if ko else "Build multi-patch recipe…")
        self.project_recipe_button.setText("프로젝트 레시피 열기…" if ko else "Open project recipe…")
        self.load_divisions_button.setText("레시피 분할 불러오기" if ko else "Load recipe divisions")
        self.divisions.setHorizontalHeaderLabels(["패치", "변 1–2", "변 2–3"] if ko else ["Patch", "Edge 1–2", "Edge 2–3"])
        self._divisions_label.setText("패치 분할" if ko else "Patch divisions")
        self._layers_label.setText("스윕 층수" if ko else "Sweep layers")
        self.geometry_hint.setText("변경한 형상을 새 레시피로 저장하세요." if ko else "Save geometry changes as a new recipe.")
        self.fork_button.setText("새 레시피로 저장…" if ko else "Save as new recipe…")
        self.generate_button.setText("후보 메시 생성" if ko else "Generate candidate")
        self.cancel_job.setText("생성 취소" if ko else "Cancel generation")
        self.open_button.setText("저장된 후보 열기…" if ko else "Open saved candidate…")
        with QSignalBlocker(self.length):
            self.length.setItemText(0, "미지정 소스 단위 선언" if ko else "Declare unknown source units")
        self._length_label.setText("길이 단위" if ko else "Length unit")
        self._material_label.setText("재료" if ko else "Material")
        self._section_label.setText("단면 속성" if ko else "Section")
        self._replace_label.setText("교체할 PART\n(선택)" if ko else "Replace parts\n(optional)")
        self.replacement_reviewed.setText("교체 영향 검토 완료" if ko else "Replacement reviewed")
        self.workspace_preview_button.setText("워크스페이스 3D 뷰로 보내기" if ko else "Inspect in workspace 3D")
        self.review_button.setText("교체 검토" if ko else "Review replacement")
        self.close_button.setText("닫기" if ko else "Close")
        if self._seed_recipe is not None and self.geometry_edits:
            if "patches" in self._seed_recipe:
                for row_idx, vid in enumerate(self._geometry_vertex_ids):
                    lbl = self.geometry_form.itemAt(row_idx, QFormLayout.ItemRole.LabelRole)
                    if lbl and lbl.widget():
                        lbl.widget().setText(f"절점 {vid}" if ko else f"Vertex {vid}")
                if self._seed_recipe.get("mode") == "hex":
                    lbl = self.geometry_form.itemAt(len(self._geometry_vertex_ids), QFormLayout.ItemRole.LabelRole)
                    if lbl and lbl.widget():
                        lbl.widget().setText("스윕 벡터" if ko else "Sweep vector")
            else:
                for row_idx in range(len(self.geometry_edits)):
                    lbl = self.geometry_form.itemAt(row_idx, QFormLayout.ItemRole.LabelRole)
                    if lbl and lbl.widget():
                        lbl.widget().setText(
                            (f"모서리 {row_idx + 1}" if row_idx < 4 else "스윕 벡터")
                            if ko
                            else (f"Corner {row_idx + 1}" if row_idx < 4 else "Sweep vector")
                        )
        if self.candidate is None:
            self.summary.setText("후보 없음. 생성 자체는 모델을 변경하지 않습니다." if ko else "No candidate. Generation does not change the model.")
            self._fill_references()
        else:
            self.present_candidate(self.candidate)
        self._source_controls()
        self._sync_adoption()
        if self.theme_mode == "light":
            self.apply_theme_mode(self.theme_mode)

    def build_new_recipe(self):
        if self._task is not None or self._running_job:
            return False
        builder = StructuredRecipeBuilderDialog(
            self,
            language=self.ui_language,
            theme_mode=self.theme_mode,
            default_directory=self.output.text(),
        )
        if builder.exec() and builder.saved_path:
            self.source.setText(builder.saved_path)
            return self.load_divisions()
        return False

    def _sync_geometry(self):
        multi = bool(self._seed_recipe and "patches" in self._seed_recipe)
        supported = bool(self._structured() and self._seed_recipe and self._seed_recipe.get("mode") in ("quad", "hex"))
        ko = self._ko()
        if multi:
            self.geometry_toggle.setText("공유 절점 형상 편집…" if ko else "Edit shared-vertex geometry…")
            self.geometry_toggle.setToolTip(
                "공유 절점 ID별 좌표를 편집하고 새 레시피로 저장합니다."
                if ko
                else "Edit shared vertex coordinates by ID and save as a new recipe file."
            )
        else:
            self.geometry_toggle.setText("단일 패치 형상 편집…" if ko else "Edit single-patch geometry…")
            self.geometry_toggle.setToolTip(
                "모서리 순서를 유지하며 새 레시피 파일로 저장합니다."
                if ko
                else "Fixed corner order; save as a new recipe file."
            )
        self.geometry_toggle.setVisible(self._structured())
        self.geometry_toggle.setEnabled(supported and not self._running_job)
        self.geometry_panel.setVisible(supported and self.geometry_toggle.isChecked())
        self.geometry_panel.setEnabled(not self._running_job)
        self.generate_button.setEnabled(not self._running_job and not self._geometry_dirty)

    def _geometry_changed(self):
        try:
            points = [list(editor.numeric_value()) for editor in self.geometry_edits]
            if "patches" in self._seed_recipe:
                base_points = [list(self._seed_recipe["vertices"][vid]) for vid in self._geometry_vertex_ids]
            else:
                base_points = [list(c) for c in self._seed_recipe["corners"]]
            expected = [*base_points, *([list(self._seed_recipe["vector"])] if self._seed_recipe["mode"] == "hex" else [])]
            self._geometry_dirty = points != expected
        except ValueError:
            self._geometry_dirty = True
        self._invalidate_candidate()
        if self._ko():
            self.summary.setText(
                "형상이 변경되었습니다. 후보 생성 전에 새 레시피로 저장하세요."
                if self._geometry_dirty
                else "형상이 복원되었습니다. 채택 전에 새 후보를 생성해 품질을 확인하세요."
            )
        else:
            self.summary.setText(
                "Geometry changed. Save it as a new recipe before generating a new candidate."
                if self._geometry_dirty
                else "Geometry restored. Generate a new candidate to check quality before adoption."
            )

    def _current_recipe(self):
        from ..application.structured_geometry import validate_recipe
        recipe = deepcopy(self._seed_recipe)
        for patch, edits in zip(recipe.get("patches", [recipe]), self.division_edits):
            patch["divisions"] = [edit.numeric_value() for edit in edits]
        if recipe["mode"] == "hex":
            recipe["layers"] = self.layers.numeric_value()
        validate_recipe(recipe)
        return recipe

    def fork_geometry(self):
        if self._task is not None or not self.geometry_edits:
            return False
        try:
            from ..application.structured_geometry import validate_recipe
            from ..application.structured_mesh import fork_geometry_recipe, fork_vertex_recipe
            base, origin = self._current_recipe(), self._seed_source
            title = "새 형상 레시피 저장" if self._ko() else "New geometry recipe"
            if "patches" in base:
                vertex_edits = {
                    vid: editor.numeric_value()
                    for vid, editor in zip(self._geometry_vertex_ids, self.geometry_edits)
                }
                vector = self.geometry_edits[-1].numeric_value() if base["mode"] == "hex" else None
                edited = deepcopy(base)
                for vid, point in vertex_edits.items():
                    edited["vertices"][vid] = list(point)
                if vector is not None:
                    edited["vector"] = list(vector)
                validate_recipe(edited)
                path, _ = QFileDialog.getSaveFileName(self, title, "", "Recipe (*.json)")
                if not path:
                    return False
                forked = fork_vertex_recipe(base, origin, path, vertex_edits=vertex_edits, vector=vector)
            else:
                corners = [editor.numeric_value() for editor in self.geometry_edits[:4]]
                vector = self.geometry_edits[4].numeric_value() if base["mode"] == "hex" else None
                edited = deepcopy(base)
                edited["corners"] = [list(point) for point in corners]
                if vector is not None:
                    edited["vector"] = list(vector)
                validate_recipe(edited)
                path, _ = QFileDialog.getSaveFileName(self, title, "", "Recipe (*.json)")
                if not path:
                    return False
                forked = fork_geometry_recipe(base, origin, path, corners=corners, vector=vector)
            self.source.setText(forked)
            if not self.load_divisions():
                return False
            self.summary.setText(
                "새 형상 레시피가 저장되었습니다. 채택 전에 새 후보를 생성해 품질을 확인하세요."
                if self._ko()
                else "New geometry recipe saved. Generate a new candidate to check quality before adoption."
            )
            return True
        except Exception as exc:
            self._show_error(exc)
            return False

    def _selected_parts(self):
        return [
            self.replace.item(row).data(Qt.ItemDataRole.UserRole)
            for row in range(self.replace.count())
            if not (self._structured() or self._hybrid() or self._revolved() or self._general())
            and self.replace.item(row).checkState() == Qt.CheckState.Checked
        ]

    def _candidate_supports_session_adoption(self) -> bool:
        if self.candidate is None:
            return False
        if type(self.candidate).__name__ == "GeneralMesherCandidate":
            elements = getattr(self.candidate.native, "elements", ())
            return bool(elements) and all(c.element_type in (2, 3, 4, 5, 6) for c in elements)
        if isinstance(self.candidate, MesherV3Candidate):
            elements = getattr(self.candidate.native, "elements", ())
            return bool(elements) and all(c.element_type in (2, 3, 4, 5, 11) for c in elements)
        if self._hybrid() or self._revolved():
            return False
        q = getattr(self.candidate, "quality", None)
        return bool(q is not None and getattr(q, "passed", False))

    def _sync_adoption(self):
        replacement = bool(self._selected_parts())
        has_candidate = not self._running_job and self._task is None and self.candidate is not None
        ready = has_candidate and self._candidate_supports_session_adoption()
        self.workspace_preview_button.setVisible(not self._docked and hasattr(self._host, "preview_candidate_mesh"))
        self.workspace_preview_button.setEnabled(has_candidate and not self._docked and hasattr(self._host, "preview_candidate_mesh"))
        self.review_button.setVisible(replacement)
        self.review_button.setEnabled(ready)
        self.replacement_details.setVisible(replacement)
        self.replacement_reviewed.setVisible(replacement)
        self.replacement_reviewed.setEnabled(ready and self._replacement_plan is not None)
        if self._ko():
            self.adopt_button.setText("교체 적용" if replacement else "후보 채택")
        else:
            self.adopt_button.setText("Apply replacement" if replacement else "Adopt candidate")
        if type(self.candidate).__name__ == "GeneralMesherCandidate" and has_candidate and not ready:
            self.adopt_button.setToolTip(
                "2차 곡면 요소(Tet10·Hex20·Wedge15·Tri6·Quad8)는 CalculiX(.inp) 및 중립 MSH 검증용입니다. "
                "OpenRadioss(.rad) 세션 채택을 위해서는 1차 요소(선형)로 생성하세요."
                if self._ko()
                else "Quadratic curved elements are verified for CalculiX/MSH. Generate with 1st-order (linear) to adopt into OpenRadioss."
            )
        elif isinstance(self.candidate, MesherV3Candidate) and has_candidate and not ready:
            self.adopt_button.setToolTip(
                "현재 후보에는 CalculiX 전용 요소(Wedge6/2차 요소 등)가 포함되어 OpenRadioss(.rad) 세션 채택이 차단됩니다. "
                "OpenRadioss 채택을 위해서는 대상 솔버를 'OpenCourant / OpenRadioss'로 생성하세요."
                if self._ko()
                else "Candidate contains CalculiX-only elements (e.g. Wedge6 or quadratic blocks). Generate with target='opencourant' to adopt into OpenRadioss session."
            )
        elif (self._hybrid() or self._revolved()) and has_candidate:
            self.adopt_button.setToolTip(
                "중립 MSH 4.1 자산이 생성되었습니다. 아래 솔버 적합성 판정 및 워크스페이스 3D 단면 검사를 확인하세요."
                if self._ko()
                else "Neutral MSH 4.1 assets verified. Check solver gate admissibility below or inspect in Workspace 3D."
            )
        else:
            self.adopt_button.setToolTip("")
        self.adopt_button.setEnabled(
            ready
            and (
                not replacement
                or (self._replacement_plan is not None and self.replacement_reviewed.isChecked())
            )
        )

    def _invalidate_replacement(self, *_):
        if self._presenting:
            return
        self._review_generation += 1
        if self._replacement_plan is not None:
            self.session.cancel_cad_mesh_replacement(self._replacement_plan["plan_id"])
        self._replacement_plan = None
        self.replacement_details.clear()
        self.replacement_reviewed.setChecked(False)
        self._sync_adoption()

    def _session_changed(self, event):
        if not self._adopting and any(event.get(key) != self._stamp.get(key)
                for key in ("document_id", "revision", "document_epoch")):
            self._invalidate_replacement()
            if self._docked and self._task is None:
                self._stamp = self.session.describe()
                self._fill_references()

    def _finished(self, _):
        self._invalidate_replacement()
        self._unsubscribe()

    def _cad_inputs_changed(self, *_):
        if self._presenting or self._structured():
            return
        self._invalidate_candidate(keep_entities=not (self._hybrid() or self._revolved()))
        self.summary.setText(
            "메시 입력이 변경되었습니다. 채택 전에 새 후보를 생성해 품질을 확인하세요."
            if self._ko()
            else "Mesh inputs changed. Generate a new candidate to check quality before adoption."
        )

    def _local_selection_changed(self, *_):
        if self._presenting:
            return
        self._invalidate_replacement()
        if not (self._structured() or self._hybrid() or self._revolved()) and self.local_size.text().strip():
            self._cad_inputs_changed()

    def _structured(self):
        return self.source_kind.currentData() == "structured_recipe"

    def _sync_source_unit_lock(self):
        ext = Path(self.source.text().strip()).suffix.lower()
        mm_locked = ext in (".step", ".stp", ".iges", ".igs")
        if mm_locked:
            idx = self.source_unit.findData("mm")
            if idx >= 0 and self.source_unit.currentIndex() != idx:
                with QSignalBlocker(self.source_unit):
                    self.source_unit.setCurrentIndex(idx)
        self.source_unit.setEnabled(not self._running_job and not mm_locked)

    def _source_controls(self):
        kind = self.source_kind.currentData()
        structured = kind == "structured_recipe"
        general = kind == "general_mesher"
        v3 = kind == "mesher_v3"
        revolved = kind == "revolved_hex_sweep"
        cad_gmsh = kind == "cad_gmsh"
        ko = self._ko()
        self._sync_mode_tabs()

        self.size.setVisible(cad_gmsh or v3 or revolved)
        self.form.labelForField(self.size).setVisible(cad_gmsh or v3 or revolved)
        for widget in (self.dimension, self.policy, self.local_size):
            widget.setVisible(cad_gmsh)
            self.form.labelForField(widget).setVisible(cad_gmsh)

        # General CAD Mesher controls visibility
        for widget, lbl in (
            (self.general_unit, self._general_unit_label),
            (self.general_dim_strat_widget, self._general_dim_strat_label),
            (self.general_order_msh_widget, self._general_order_msh_label),
            (self.general_sizing_widget, self._general_sizing_label),
            (self.general_criteria_profile, self._general_criteria_label),
        ):
            widget.setVisible(general)
            lbl.setVisible(general)
        self.general_calculix.setVisible(general)
        self.general_criteria_strict.setVisible(general)
        self.general_controls_widget.setVisible(general)
        self._general_controls_label.setVisible(general)
        self.general_seed.setVisible(general)
        self._general_seed_label.setVisible(general)
        if general:
            self._sync_general_strategies()
            self._sync_general_criteria_strict()
            self.refresh_controls_badge()

        self.source_unit.setVisible(revolved)
        self._source_unit_label.setVisible(revolved)
        for widget, lbl in (
            (self.v3_solver_target, self._v3_solver_target_label),
            (self.v3_mode, self._v3_mode_label),
            (self.v3_order, self._v3_order_label),
        ):
            widget.setVisible(v3)
            lbl.setVisible(v3)
        self.allow_tet_fallback.setChecked(False)
        self.allow_tet_fallback.setVisible(False)
        if v3 or revolved:
            self._sync_source_unit_lock()
        if v3:
            mm_idx = self.length.findData("mm")
            if mm_idx >= 0 and self.length.currentIndex() != mm_idx:
                with QSignalBlocker(self.length):
                    self.length.setCurrentIndex(mm_idx)

        show_adopt_refs = cad_gmsh or structured or v3 or general
        for widget, lbl in (
            (self.length, self._length_label),
            (self.material, self._material_label),
            (self.section, self._section_label),
        ):
            widget.setVisible(show_adopt_refs)
            lbl.setVisible(show_adopt_refs)
        self.replace.setVisible(cad_gmsh)
        self.adopt_form.labelForField(self.replace).setVisible(cad_gmsh)

        if ko:
            if general:
                self.source_label.setText("CAD 형상 (STEP·BREP·IGES)")
                self.form.labelForField(self.local_entity).setText("파트 강조" if self.viewport else "파트")
                self.mode_subtitle.setText(
                    "무차원 크기 제어·하이브리드 육면체/사각형·2차 Bernstein 곡면 인증·품질 기준 평가를 지원하는 범용 CAD 메셔입니다."
                )
            elif structured:
                self.source_label.setText("메시 레시피 (JSON)")
                self.form.labelForField(self.local_entity).setText("패치 강조" if self.viewport else "패치")
                self.mode_subtitle.setText(
                    "JSON 레시피 기반 평면 Quad4 / 스윕 Hex8 구조화 메시를 생성하고 분할 수·형상을 편집합니다."
                )
            elif v3:
                self.source_label.setText("CAD 형상 (STEP)")
                self.form.labelForField(self.local_entity).setText("솔리드·셸 파트 강조")
                self.mode_subtitle.setText(
                    "Pyramid5·옥트리 없는 V3 영역 메시(Hex8·Wedge6·Tet4 / Quad4·Tri3 및 타이드 접촉)를 생성합니다."
                )
            elif revolved:
                self.source_label.setText("축대칭 CAD (STEP / BREP)")
                self.form.labelForField(self.local_entity).setText("회전 섹터 강조")
                self.mode_subtitle.setText(
                    "Z축 관통 홀을 가진 축대칭 원통·원추 솔리드를 4분할 환형 블록으로 분할하여 순수 Hex8 스윕 메시를 생성합니다."
                )
            else:
                self.source_label.setText("CAD / XAO")
                self.form.labelForField(self.local_entity).setText("세분화 대상")
                self.mode_subtitle.setText(
                    "표준 Gmsh 2D 삼각형 / 3D 사면체 메시를 생성하고 국부 요소 크기를 지정합니다."
                )
        else:
            if general:
                self.source_label.setText("CAD geometry (STEP / BREP / IGES)")
                self.form.labelForField(self.local_entity).setText("Highlight part" if self.viewport else "Part")
                self.mode_subtitle.setText(
                    "caelab-mesher Phase 1–3: dimensionless sizing, hex/quad-dominant hybrid, quadratic Bernstein certification, and criteria audit."
                )
            elif structured:
                self.source_label.setText("Mesh recipe (JSON)")
                self.form.labelForField(self.local_entity).setText("Highlight patch" if self.viewport else "Patch")
                self.mode_subtitle.setText(
                    "Planar quad4 / sweep hex8 structured mesher with editable patch divisions and geometry."
                )
            elif v3:
                self.source_label.setText("CAD geometry (STEP)")
                self.form.labelForField(self.local_entity).setText("Highlight solid/shell part")
                self.mode_subtitle.setText(
                    "Pyramid-free V3 zone mesher (Hex8/Wedge6/Tet4 / Quad4/Tri3 and tied interfaces)."
                )
            elif revolved:
                self.source_label.setText("Axisymmetric CAD (STEP / BREP)")
                self.form.labelForField(self.local_entity).setText("Highlight sector block")
                self.mode_subtitle.setText(
                    "Partitions Z-aligned axisymmetric annular solids into 4-sector multi-block sweep Hex8 elements."
                )
            else:
                self.source_label.setText("CAD / XAO")
                self.form.labelForField(self.local_entity).setText("Refine entity")
                self.mode_subtitle.setText(
                    "Standard Gmsh 2D triangle / 3D tetrahedral mesh with per-entity local sizing."
                )

        self.preview_mode.setVisible(cad_gmsh or revolved)
        self.open_button.setVisible(cad_gmsh or structured)
        self.new_recipe_button.setVisible(structured)
        self.load_divisions_button.setVisible(structured)
        self.project_recipe_button.setVisible(structured)
        self.divisions.setVisible(structured and self._seed_recipe is not None)
        self.form.labelForField(self.divisions).setVisible(structured and self._seed_recipe is not None)
        hex_layers = structured and self._seed_recipe is not None and self._seed_recipe.get("mode") == "hex"
        self.layers.setVisible(hex_layers)
        self.form.labelForField(self.layers).setVisible(hex_layers)
        self._sync_geometry()
        self.candidateStateChanged.emit()
        if ko:
            if general:
                self.pick_hint.setText("3D 미리보기에서 파트를 클릭해 강조하고 단면 절단·요소 계열 색상을 확인하세요.")
            elif structured:
                self.pick_hint.setText(
                    "평면 quad4 / 스윕 hex8. 레시피 분할을 불러와 분할 수, 스윕 층수 및 공유 절점 형상을 편집할 수 있습니다. "
                    + ("미리보기는 모델을 변경하지 않습니다." if self.viewport else "3D 미리보기가 비활성화되어 있습니다.")
                )
            elif v3:
                self.pick_hint.setText(
                    "Pyramid5·옥트리 없는 V3 영역 메시(Hex8·Wedge6·Tet4 / Quad4·Tri3 및 /INTER/TYPE2 타이드)를 생성하고 단면·솔버 게이트·세션 채택을 실행합니다."
                )
            elif revolved:
                self.pick_hint.setText(
                    "Z축 관통 홀을 가진 축대칭 원통·원추 CAD 솔리드를 4분할 환형 블록으로 자동 분할하여 순수 Hex8 스윕 메시를 생성합니다."
                )
            else:
                self.pick_hint.setText("국부 세분화할 형상을 미리보기에서 클릭하세요.")
        else:
            if general:
                self.pick_hint.setText("Click parts in the 3D view and use section cut / element-family coloring to inspect.")
            elif structured:
                self.pick_hint.setText(
                    "Planar quad4 / sweep hex8. Load recipe divisions to edit segment counts and hex layers; units and geometry stay in the recipe. "
                    + ("Preview does not change the model." if self.viewport else "3D preview is disabled.")
                )
            elif v3:
                self.pick_hint.setText(
                    "Pyramid-free V3 zone mesher (Hex8/Wedge6/Tet4 / Quad4/Tri3 and /INTER/TYPE2 ties) with section slice, solver gates, and session adoption."
                )
            elif revolved:
                self.pick_hint.setText(
                    "Automatically partitions a Z-aligned axisymmetric annular solid into 4-sector multi-block sweep Hex8 elements."
                )
            else:
                self.pick_hint.setText("Click the preview to select an entity for local refinement.")
        self.quality.setSelectionMode(
            QTableWidget.SelectionMode.NoSelection
            if (structured or v3 or revolved or general)
            else QTableWidget.SelectionMode.ExtendedSelection
        )

    def _source_changed(self):
        self.source.clear()
        self._clear_divisions()
        self._invalidate_candidate()
        self._sync_mode_tabs()
        self._source_controls()

    def _invalidate_candidate(self, *, keep_entities=False):
        had_candidate = self.candidate is not None
        self._invalidate_replacement()
        self.candidate = None
        self._failing_criteria_ids = []
        self._timestep_report = None
        self.timestep_notice.clear()
        self.timestep_notice.hide()
        self.error.clear()
        self.quality.setRowCount(0)
        self.quality.setMinimumHeight(0)
        self.quality.setMaximumHeight(165)
        self.readout_frame.hide()
        self.general_phase_card.hide()
        self.highlight_failing_button.hide()
        self.summary.setText(
            "후보 없음. 생성 자체는 모델을 변경하지 않습니다."
            if self._ko()
            else "No candidate. Generation does not change the model."
        )
        if not keep_entities:
            self.local_entity.blockSignals(True)
            self.local_entity.clear()
            if self._ko():
                self.local_entity.addItem(
                    "선택된 항목 없음" if (self._structured() or self._hybrid() or self._revolved() or self._general()) else "국부 세분화 없음",
                    None,
                )
            else:
                self.local_entity.addItem(
                    "No part selected" if (self._structured() or self._v3() or self._hybrid() or self._revolved() or self._general()) else "No local refinement",
                    None,
                )
            self.local_entity.blockSignals(False)
        if self._docked:
            if had_candidate and self._host is not None and getattr(self._host, "_candidate_preview", None):
                self._host.clear_candidate_preview()
        elif self.viewport:
            self.viewport.set_mesh({"points": [], "node_ids": [], "cells": []})
        if not self._presenting:
            self._fill_references()
        self._running(False)

    def _clear_divisions(self):
        self._seed_recipe = self._seed_source = None
        self._geometry_vertex_ids = []
        self.division_edits = []
        self.divisions.setRowCount(0)
        self.layers.blockSignals(True)
        self.layers.accept_value("")
        self.layers.blockSignals(False)
        self._geometry_dirty = False
        self.geometry_edits = []
        while self.geometry_form.rowCount():
            self.geometry_form.removeRow(0)
        self.geometry_toggle.blockSignals(True)
        self.geometry_toggle.setChecked(False)
        self.geometry_toggle.blockSignals(False)
        self.geometry_panel.hide()

    def _recipe_source_changed(self):
        if self._presenting:
            return
        if self._hybrid() or self._revolved():
            self._sync_source_unit_lock()
        if self._structured():
            self._clear_divisions()
            self._invalidate_candidate()
            self._source_controls()
        else:
            self._invalidate_candidate()

    def _set_divisions(self, recipe, source):
        self._clear_divisions()
        if recipe.get("mode") not in ("quad", "hex"):
            return
        self._seed_recipe = deepcopy(recipe)
        self._seed_source = source
        ko = self._ko()
        if "patches" in recipe:
            self._geometry_vertex_ids = sorted(recipe["vertices"])
            for vid in self._geometry_vertex_ids:
                editor = VectorEdit(recipe["vertices"][vid], unit=recipe["unit"])
                _style_vector_edit(editor, self.theme_mode)
                editor.draftChanged.connect(self._geometry_changed)
                self.geometry_edits.append(editor)
                self.geometry_form.addRow(f"절점 {vid}" if ko else f"Vertex {vid}", editor)
            if recipe["mode"] == "hex":
                vec_editor = VectorEdit(recipe["vector"], unit=recipe["unit"])
                _style_vector_edit(vec_editor, self.theme_mode)
                vec_editor.draftChanged.connect(self._geometry_changed)
                self.geometry_edits.append(vec_editor)
                self.geometry_form.addRow("스윕 벡터" if ko else "Sweep vector", vec_editor)
        else:
            self._geometry_vertex_ids = []
            points = [*recipe["corners"], *([recipe["vector"]] if recipe["mode"] == "hex" else [])]
            for index, point in enumerate(points):
                editor = VectorEdit(point, unit=recipe["unit"])
                _style_vector_edit(editor, self.theme_mode)
                editor.draftChanged.connect(self._geometry_changed)
                self.geometry_edits.append(editor)
                label = (
                    (f"모서리 {index + 1}" if index < 4 else "스윕 벡터")
                    if ko
                    else (f"Corner {index + 1}" if index < 4 else "Sweep vector")
                )
                self.geometry_form.addRow(label, editor)
        if recipe["mode"] == "hex":
            self.layers.blockSignals(True)
            self.layers.accept_value(recipe["layers"])
            self.layers.blockSignals(False)
        patches = recipe.get("patches", [recipe])
        self.divisions.setRowCount(len(patches))
        for row, patch in enumerate(patches):
            item = QTableWidgetItem(patch.get("id") or recipe.get("name") or "Patch 1")
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            item.setToolTip(item.text())
            self.divisions.setItem(row, 0, item)
            edits = []
            for column, value in enumerate(patch["divisions"], 1):
                edit = NumericEdit(value, integer=True, minimum=1, maximum=10000)
                edit.setAccessibleName(f"{item.text()} edge {column}–{column + 1} divisions")
                edit.textChanged.connect(self._divisions_changed)
                self.divisions.setCellWidget(row, column, edit)
                edits.append(edit)
            self.division_edits.append(edits)

    def _divisions_changed(self):
        self._invalidate_candidate()
        if self._ko():
            self.summary.setText(
                "형상이 변경되었습니다. 후보 생성 전에 새 레시피로 저장하세요."
                if self._geometry_dirty
                else "분할 수가 변경되었습니다. 채택 전에 새 후보를 생성해 품질을 확인하세요."
            )
        else:
            self.summary.setText(
                "Geometry changed. Save it as a new recipe before generating a new candidate."
                if self._geometry_dirty
                else "Divisions changed. Generate a new candidate to check quality before adoption."
            )

    def load_divisions(self):
        from ..application.structured_mesh import read_recipe_input
        from ..application.structured_geometry import validate_recipe
        self._clear_divisions()
        self._invalidate_candidate()
        try:
            recipe, source = read_recipe_input(self.source.text())
            validate_recipe(recipe)
            self._set_divisions(recipe, source)
        except Exception as exc:
            self._show_error(exc)
            self._source_controls()
            return False
        self._source_controls()
        return True

    def open_project_recipe(self):
        if self._task is not None:
            return False
        try:
            records = self.session.structured_mesh_recipes()
            if not records:
                self._show_error("This project has no archived structured recipes. Earlier projects require their external recipe files.")
                return False
            choices = [f"{index + 1}. {record['name']} ({record['mode']}, {record['length_unit']})"
                       for index, record in enumerate(records)]
            choice, accepted = QInputDialog.getItem(self, "Project generation inputs", "Recipe saved at adoption", choices, 0, False)
            if not accepted:
                return False
            parent = QFileDialog.getExistingDirectory(self, "Extract inputs into a new child folder", self.output.text())
            if not parent:
                return False
            selected = records[choices.index(choice)]
            result = self.session.export_structured_recipe(selected["id"], Path(parent) / ("recipe-" + str(uuid4())),
                expected_document_id=selected["document_id"], expected_document_epoch=selected["document_epoch"],
                expected_revision=selected["revision"])
            self.source.setText(result["recipe_path"])
            self.output.setText(parent)
            if not self.load_divisions():
                return False
            self.summary.setText("Adoption-time recipe extracted. Generate a new candidate to check current geometry and quality. Later mesh edits are not reconstructed.")
            return True
        except Exception as exc:
            self._show_error(exc)
            return False

    def _show_error(self, error):
        if self._revolved():
            self.error.setText(_format_revolved_failure(error if isinstance(error, BaseException) else RuntimeError(str(error)), ko=self._ko()))
        elif self._v3():
            self.error.setText(_format_v3_failure(error, ko=self._ko()))
        else:
            self.error.setText(str(error))
        self.candidateStateChanged.emit()

    def _candidate_element_kind(self) -> str | None:
        if self.candidate is not None:
            native = _unwrap_native_mesh(self.candidate)
            if native is not None and any(
                getattr(cell, "element_type", None) == 11 or getattr(cell, "kind", None) == "tetra10"
                for cell in getattr(native, "elements", ())
            ):
                return "tetra10"
            if any(
                getattr(cell, "kind", None) == "tetra10" or getattr(cell, "element_type", None) == 11
                for cell in getattr(self.candidate, "cells", ())
            ):
                return "tetra10"
            return None
        if self._v3() and int(self.v3_order.currentData() or 1) == 2:
            return "tetra10"
        return None

    def _fill_references(self):
        prev_mat = self.material.currentData()
        prev_sec = self.section.currentData()
        placeholder = "객체 선택" if self._ko() else "Select an object"
        for box in (self.material, self.section):
            box.blockSignals(True)
            box.clear()
            box.addItem(placeholder, None)
        self.replace.blockSignals(True)
        self.replace.clear()
        if not self.session.describe().get("document_id"):
            for box in (self.material, self.section):
                box.blockSignals(False)
            self.replace.blockSignals(False)
            return
        element_kind = self._candidate_element_kind()
        for card in self.session.assignable_materials(element_kind=element_kind):
            label = f"{card['title'] or card['keyword']}  [{card['keyword']}]"
            self.material.addItem(label, card["id"])
        cand_dim = getattr(self.candidate, "dimension", None)
        allowed = ("SHELL", "TYPE1") if cand_dim == 2 else ("SOLID", "TYPE14") if cand_dim else ("SHELL", "TYPE1", "SOLID", "TYPE14")
        for card in self.session.list_cards():
            words = card["keyword"].upper().split("/")
            label = f"{card['title'] or card['keyword']}  [{card['keyword']}]"
            if len(words) >= 4 and words[1] == "PROP" and words[2] in allowed:
                self.section.addItem(label, card["id"])
            if len(words) >= 3 and words[1] == "PART":
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, card["id"])
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Unchecked)
                self.replace.addItem(item)
        for box, prev in ((self.material, prev_mat), (self.section, prev_sec)):
            if prev is not None and (idx := box.findData(prev)) >= 0:
                box.setCurrentIndex(idx)
            box.blockSignals(False)
        self.replace.blockSignals(False)

    def browse_source(self):
        if self._structured():
            title, filt = ("구조화 메시 레시피" if self._ko() else "Structured mesh recipe"), "Recipe (*.json)"
        elif self._general():
            title, filt = ("CAD 형상 (STEP·BREP·IGES)" if self._ko() else "CAD geometry (STEP / BREP / IGES)"), "CAD (*.step *.stp *.brep *.brp *.iges *.igs)"
        elif self._v3():
            title, filt = ("CAD 형상 (STEP)" if self._ko() else "CAD geometry (STEP)"), "STEP CAD (*.step *.stp)"
        elif self._revolved():
            title, filt = ("축대칭 CAD 솔리드" if self._ko() else "Axisymmetric CAD solid"), "CAD (*.step *.stp *.brep *.brp *.iges *.igs)"
        else:
            title, filt = ("CAD 형상" if self._ko() else "CAD geometry"), "CAD (*.step *.stp *.brep *.brp *.iges *.igs *.xao)"
        path, _ = QFileDialog.getOpenFileName(self, title, self.source.text(), filt)
        if path:
            self.source.setText(path)

    def browse_output(self):
        path = QFileDialog.getExistingDirectory(self, "후보 자산 폴더" if self._ko() else "Keep candidate assets", self.output.text())
        if path:
            self.output.setText(path)

    def _running(self, value):
        self._running_job = value
        for widget in (
            *self._browse_buttons,
            self.mode_tabs,
            self.source_kind,
            self.generate_button,
            self.open_button,
            self.source,
            self.output,
            self.size,
            self.dimension,
            self.policy,
            self.local_entity,
            self.local_size,
            self.v3_solver_target,
            self.v3_mode,
            self.v3_order,
            self.allow_tet_fallback,
            self.general_unit,
            self.general_dimension,
            self.general_strategy,
            self.general_order,
            self.general_msh_version,
            self.general_calculix,
            self.general_h_max_rel,
            self.general_deviation,
            self.general_gradation,
            self.general_criteria_profile,
            self.general_criteria_strict,
            self.general_seed,
            self.material,
            self.section,
            self.replace,
            self.preview_mode,
            self.quality,
            self.new_recipe_button,
            self.project_recipe_button,
            self.load_divisions_button,
            self.divisions,
            self.layers,
        ):
            widget.setEnabled(not value)
        self._sync_source_unit_lock()
        cand_unit = getattr(self.candidate, "length_unit", None)
        cand_dim = getattr(self.candidate, "dimension", None)
        is_v3_cand = isinstance(self.candidate, MesherV3Candidate) or self._v3()
        is_gen_cand = type(self.candidate).__name__ == "GeneralMesherCandidate" or self._general()
        if is_gen_cand and not value:
            self._sync_general_strategies()
            self._sync_general_criteria_strict()
        self.length.setEnabled(not value and bool(self.candidate and cand_unit == "unknown"))
        self.preview_mode.setEnabled(not value and bool(self.candidate and cand_dim == 3 and not is_v3_cand and not is_gen_cand and not self._hybrid()))
        self.cancel_job.setEnabled(value)
        if not value:
            self.progress_widget.hide()
        self._sync_adoption()
        if self._structured():
            for widget in (self.size, self.dimension, self.policy, self.local_size, self.length, self.replace, self.preview_mode):
                widget.setEnabled(False)
        elif is_v3_cand or is_gen_cand:
            for widget in (self.dimension, self.policy, self.local_size, self.length, self.replace, self.preview_mode):
                widget.setEnabled(False)
        elif self._revolved():
            for widget in (self.dimension, self.policy, self.local_size, self.length, self.replace):
                widget.setEnabled(False)
        self._sync_geometry()
        self.candidateStateChanged.emit()

    def _start(self, function):
        if self._start_hook is not None:
            return self._start_hook(function)
        return self._start_impl(function)

    def _start_impl(self, function):
        if self._task is not None:
            return False
        if not self._adopting and not self._reviewing:
            self._invalidate_replacement()
            self.candidate = None
            self._failing_criteria_ids = []
            self.quality.setRowCount(0)
            self.readout_frame.hide()
            self.general_phase_card.hide()
            self.highlight_failing_button.hide()
            self.local_entity.clear()
            self.local_entity.addItem("국부 세분화 없음" if self._ko() else "No local refinement", None)
            if self._general():
                self.progress_bar.setRange(0, 6)
                self.progress_bar.setValue(0)
                self.progress_stage_label.setText(
                    "0/6 범용 CAD 메셔 준비 중…" if self._ko() else "0/6 Preparing general CAD mesher…"
                )
                self.progress_widget.show()
            self.summary.setText(
                "후보를 생성하거나 검사하는 중입니다. 모델은 변경되지 않았습니다."
                if self._ko()
                else "Generating or inspecting a candidate. The model is unchanged."
            )
            if not self._docked and self.viewport:
                self.viewport.set_mesh({"points": [], "node_ids": [], "cells": []})
        self.error.clear()
        self._cancel.clear()
        self._running(True)
        task = FileTask(function)
        self._task = task
        task.signals.complete.connect(self._dispatch_completed)
        task.signals.failed.connect(self._dispatch_failed)
        QThreadPool.globalInstance().start(task)
        return True

    def _dispatch_completed(self, candidate):
        if self._completed_hook is not None:
            self._completed_hook(candidate)
        else:
            self._completed(candidate)

    def _dispatch_failed(self, exc):
        if self._failed_hook is not None:
            self._failed_hook(exc)
        else:
            self._failed(exc)

    def generate(self):
        if self._geometry_dirty:
            self._show_error("Save changed geometry as a new recipe before generation.")
            return False
        if self._general():
            ko = self._ko()
            try:
                source = self.source.text().strip()
                output = self.output.text().strip()
                if not source:
                    raise ValueError(
                        "메시를 생성할 CAD 파일(STEP·BREP·IGES) 경로를 지정하세요."
                        if ko
                        else "Choose a CAD file (STEP / BREP / IGES) to mesh."
                    )
                if not output:
                    raise ValueError(
                        "후보 자산을 보관할 폴더를 지정하세요."
                        if ko
                        else "Choose a folder to keep candidate assets."
                    )
                h_max_rel = float(self.general_h_max_rel.numeric_value())
                dev_over_h = float(self.general_deviation.numeric_value())
                gradation = float(self.general_gradation.numeric_value())
                if h_max_rel <= 0 or dev_over_h <= 0 or gradation <= 0:
                    raise ValueError(
                        "무차원 크기 비율(h/D, δ/h, 변화율)은 모두 양수여야 합니다."
                        if ko
                        else "Relative sizing ratios (h_max_rel, deviation/h, gradation) must be positive."
                    )
                seed = int(self.general_seed.numeric_value()) if self.general_seed.text().strip() else 17
                from ..application.general_mesher import GeneralMeshOptions, generate_general_mesh_candidate

                controls = self._active_mesh_controls()
                opts = GeneralMeshOptions(
                    dimension=int(self.general_dimension.currentData() or 3),
                    strategy=str(self.general_strategy.currentData() or "auto"),
                    order=int(self.general_order.currentData() or 1),
                    msh_version=str(self.general_msh_version.currentData() or "4.1"),
                    calculix=bool(self.general_calculix.isChecked()),
                    h_max_rel=h_max_rel,
                    deviation_over_h=dev_over_h,
                    gradation=gradation,
                    seed=seed,
                    declared_unit=self.general_unit.currentData(),
                    criteria_profile=self.general_criteria_profile.currentData(),
                    criteria_strict=bool(self.general_criteria_strict.isChecked()),
                    controls=controls,
                )
            except Exception as exc:
                self._show_error(exc)
                return False

            def run_general():
                base_dir = Path(output)
                base_dir.mkdir(parents=True, exist_ok=True)
                run_dir = base_dir / f"run_{uuid4().hex[:8]}"
                return generate_general_mesh_candidate(
                    source,
                    run_dir,
                    opts,
                    progress=lambda stage, done, total: self.generationProgress.emit(str(stage), int(done), int(total)),
                    cancel_event=self._cancel,
                )

            return self._start(run_general)

        if self._structured():
            source, output = self.source.text(), self.output.text()
            recipe, origin = None, self._seed_source
            if self._seed_recipe is not None:
                try:
                    recipe = self._current_recipe()
                except Exception as exc:
                    self._show_error(exc)
                    return False

            def generate_recipe():
                from ..application.structured_mesh import read_recipe_input, generate_structured_mesh
                original, current = read_recipe_input(source)
                if origin is not None and current != origin:
                    raise ValueError("The original recipe changed after review. Load its divisions again.")
                edited = original if recipe is None else recipe
                if not isinstance(edited, dict) or edited.get("mode") not in ("quad", "hex"):
                    raise ValueError("Choose a quad or sweep hex recipe; other families are not connected to adoption.")
                if edited != original:
                    return generate_structured_mesh(edited, output, source_recipe=current, cancel_event=self._cancel)
                return generate_structured_mesh(edited, output, recipe_path=source, cancel_event=self._cancel)

            return self._start(generate_recipe)

        if self._v3():
            ko = self._ko()
            try:
                source = self.source.text().strip()
                output = self.output.text().strip()
                if not source:
                    raise ValueError(
                        "메시를 생성할 STEP CAD 파일 경로를 지정하세요."
                        if ko
                        else "Choose a STEP CAD file to mesh."
                    )
                if not output:
                    raise ValueError(
                        "후보 자산을 보관할 폴더를 지정하세요."
                        if ko
                        else "Choose a folder to keep candidate assets."
                    )
                try:
                    size = float(self.size.numeric_value())
                except ValueError as exc:
                    msg = "전역 목표 요소 크기는 0보다 큰 유한 실수여야 합니다." if ko else str(exc)
                    if ko:
                        self.size.set_error(msg)
                    raise ValueError(msg) from exc
                if size <= 0:
                    raise ValueError(
                        "전역 목표 요소 크기는 0보다 커야 합니다."
                        if ko
                        else "Target element size must be strictly positive."
                    )
                solver_target = str(self.v3_solver_target.currentData())
                mode = str(self.v3_mode.currentData())
                order = int(self.v3_order.currentData())
                fallback = bool(self.allow_tet_fallback.isChecked())
            except Exception as exc:
                self._show_error(exc)
                return False

            def run_v3():
                from uuid import uuid4
                from ..adapters.mesher_v3.pipeline import generate as generate_v3

                out_dir = Path(output)
                if (out_dir / "candidate.msh").exists():
                    out_dir = out_dir / f"v3_{uuid4().hex[:8]}"
                res = generate_v3(
                    source,
                    out_dir,
                    size,
                    order,
                    mode,
                    solver_target,
                    False,
                    cancel_event=self._cancel,
                )
                return build_mesher_v3_candidate(
                    res,
                    solver_target=solver_target,
                    mode=mode,
                    order=order,
                    output_dir=out_dir,
                )

            return self._start(run_v3)

        if self._revolved():
            from ..adapters.gmsh_backend import GmshBackend
            ko = self._ko()
            try:
                try:
                    size = float(self.size.numeric_value())
                except ValueError as exc:
                    msg = "전역 목표 요소 크기는 0보다 큰 유한 실수여야 합니다." if ko else str(exc)
                    if ko:
                        self.size.set_error(msg)
                    raise ValueError(msg) from exc
                if size <= 0:
                    raise ValueError(
                        "전역 목표 요소 크기는 0보다 커야 합니다."
                        if ko
                        else "Global target size must be strictly positive."
                    )
                source = self.source.text().strip()
                output = self.output.text().strip()
                if not source:
                    raise ValueError(
                        "축대칭 CAD 솔리드 파일 경로를 지정하세요."
                        if ko
                        else "Choose an axisymmetric CAD solid file to mesh."
                    )
                if not output:
                    raise ValueError(
                        "후보 자산을 보관할 폴더를 지정하세요."
                        if ko
                        else "Choose a folder to keep candidate assets."
                    )
                ext = Path(source).suffix.lower()
                expected_unit = "mm" if ext in (".step", ".stp", ".iges", ".igs") else self.source_unit.currentData()
            except Exception as exc:
                self._show_error(exc)
                return False
            backend = self.backend or GmshBackend()

            def run_revolved():
                raw = backend.generate(
                    source,
                    output,
                    size,
                    dimension=3,
                    structured_blocks=True,
                    block_partition="revolved",
                    quality_diagnostics=True,
                    expected_coordinate_length_unit=expected_unit,
                    cancel_event=self._cancel,
                )
                return build_revolved_sweep_candidate(raw)

            return self._start(run_revolved)

        from ..adapters.gmsh_backend import GmshBackend
        from ..application.mesh_candidates import read_mesh_candidate
        try:
            size = self.size.numeric_value()
            if not self.output.text().strip():
                raise ValueError("Choose a folder to keep candidate assets.")
            source, output = self.source.text(), self.output.text()
            dimension, policy = self.dimension.currentData(), self.policy.currentData()
            local = {self.local_entity.currentData(): self.local_size.numeric_value()} if self.local_entity.currentData() else {}
        except Exception as exc:
            self._show_error(exc)
            return False
        backend = self.backend or GmshBackend()
        return self._start(lambda: read_mesh_candidate(backend.generate(source, output, size,
            dimension=dimension, interface_policy=policy, local_sizes=local, cancel_event=self._cancel)))

    def open_candidate(self, path=None):
        if not isinstance(path, (str, Path)):
            path, _ = QFileDialog.getOpenFileName(self, "Saved candidate", "", "Candidate metadata (*.json)")
        if path:
            if self._structured():
                def read_recipe_candidate():
                    from ..application.structured_mesh import read_structured_mesh_candidate
                    candidate = read_structured_mesh_candidate(path, cancel_event=self._cancel)
                    if candidate.dimension not in (2, 3):
                        raise ValueError("Only planar quad4 and sweep hex8 candidates can be adopted here.")
                    return candidate
                return self._start(read_recipe_candidate)
            from ..application.mesh_candidates import read_mesh_candidate
            return self._start(lambda: read_mesh_candidate(path))
        return False

    def _completed(self, candidate):
        self._task = None
        if self._adopting:
            self._adopting = False
            self.result = candidate
            self.adopted.emit(self.result)
            if self._docked:
                self.close_button.setEnabled(True)
                self._running(False)
                self.summary.setText(
                    "후보 메시가 모델에 채택되었습니다." if self._ko() else "Candidate mesh adopted into the model."
                )
                if self._host is not None and hasattr(self._host, "refresh_document"):
                    self._host.refresh_document(rebuild_viewport=True)
                    if self.result and self.result.get("mesh_relationships", {}).get("stale_targets"):
                        if hasattr(self._host, "open_prepared_mesh"):
                            dlg = self._host.open_prepared_mesh()
                            if dlg is not None and hasattr(dlg, "tabs"):
                                dlg.tabs.setCurrentIndex(1)
            elif callable(self._accept_callback):
                self._accept_callback()
            return
        if self._reviewing:
            self._reviewing = False
            current = self.session.describe()
            if (self._closing or self._cancel.is_set() or self._task_review_generation != self._review_generation or
                    any(candidate[key] != current[key] for key in ("document_id", "revision", "document_epoch"))):
                self.session.cancel_cad_mesh_replacement(candidate["plan_id"])
                self._running(False)
                if self._closing:
                    if callable(self._reject_callback):
                        self._reject_callback()
                else:
                    self._show_error("The model or replacement inputs changed. Review the replacement again.")
                return
            self._replacement_plan = candidate
            lines = [f"Model nodes: {candidate['old_node_count']} → {candidate['node_count']}",
                     f"Model elements: {candidate['old_element_count']} → {candidate['element_count']}",
                     "Replacement and stale markers form one Undo.", "", "Targets that will become stale:"]
            lines += [f"{candidate['target_labels'][key]} · {value['family']} · {len(value['members'])} old members"
                      for key, value in candidate["stale_targets"].items()]
            if not candidate["stale_targets"]:
                lines.append("None")
            lines += ["", "Affected conditions:"]
            for condition in candidate["affected_conditions"]:
                lines.append(candidate["condition_labels"][condition["card_id"]])
            if not candidate["affected_conditions"]:
                lines.append("None")
            lines += ["", "Old groups and conditions remain unchanged. Analysis export stays blocked until every stale target is explicitly reconnected. New boundary nodes are not added automatically; review the physical region and load distribution after reconnection."]
            self.replacement_details.setPlainText("\n".join(lines))
            self.replacement_reviewed.setChecked(True)
            self._running(False)
            return
        if self._closing:
            if callable(self._reject_callback):
                self._reject_callback()
            return
        if self._cancel.is_set():
            self._running(False)
            self.summary.setText("생성이 취소되었습니다. 모델은 변경되지 않았습니다." if self._ko() else "Generation cancelled. The model is unchanged.")
            return
        self.present_candidate(candidate)
        self._running(False)

    def _failed(self, exc):
        stale = getattr(exc, "code", None) in ("document_conflict", "revision_conflict", "document_epoch_conflict")
        if stale:
            self.candidate = None
            self.quality.setRowCount(0)
            self.readout_frame.hide()
            if self._docked:
                if self._host is not None and getattr(self._host, "_candidate_preview", None):
                    self._host.clear_candidate_preview()
            elif self.viewport:
                self.viewport.set_mesh({"points": [], "node_ids": [], "cells": []})
        self._task = None
        self._adopting = self._reviewing = False
        self.close_button.setEnabled(True)
        self._invalidate_replacement()
        self._running(False)
        if self._closing:
            if callable(self._reject_callback):
                self._reject_callback()
            return
        if getattr(exc, "code", None) in ("generation_cancelled", "cancelled"):
            self.summary.setText("생성이 취소되었습니다. 모델은 변경되지 않았습니다." if self._ko() else "Generation cancelled. The model is unchanged.")
            return
        if stale:
            self.summary.setText(
                "대상 모델이 변경되었습니다. 채택 전에 후보를 다시 열거나 생성하세요."
                if self._ko()
                else "The target model changed. Reopen or regenerate the candidate before adoption."
            )
        elif self.candidate is None:
            self.summary.setText(
                "승인된 후보가 없습니다. 모델은 변경되지 않았습니다."
                if self._ko()
                else "No candidate was accepted. The model is unchanged."
            )
        self._show_error(exc)

    def _update_readout_card(self, candidate) -> dict:
        ko = self._ko()
        metrics = candidate_readout_metrics(candidate, ko=ko)
        is_general = type(candidate).__name__ == "GeneralMesherCandidate"
        fc = metrics["family_counts"]
        primary_parts = [f"{fam}: {fc[fam]:,}" for fam in ("Hex8", "Wedge6", "Pyramid5", "Tet4") if fc.get(fam, 0) > 0]
        for extra in ("Tet10", "Hex20", "Wedge15", "Quad8", "Tri6", "Quad4", "Tri3"):
            if fc.get(extra, 0) > 0:
                primary_parts.append(f"{extra}: {fc[extra]:,}")

        self.readout_title.setText(
            "품질 · 체적 오차 · 솔버 게이트 적합성"
            if (ko and is_general)
            else "Quality · volume accuracy · solver admissibility"
            if is_general
            else "요소 구성 · 체적 오차 · 솔버 게이트 적합성"
            if ko
            else "Element inventory · volume accuracy · solver admissibility"
        )
        prefix = "요소 계열 수: " if ko else "Cells by family: "
        self.family_counts_label.setText(prefix + "  ·  ".join(primary_parts))
        # General CAD Mesher displays family counts in the single dedicated table below (zero duplication).
        self.family_counts_label.setVisible(not is_general and bool(primary_parts))

        rel_err = metrics["relative_volume_error"]
        cad_v = metrics["cad_volume"]
        mesh_v = metrics["mesh_volume"]
        unit = metrics["unit"]
        if rel_err is not None and cad_v is not None and mesh_v is not None:
            if ko:
                self.volume_error_label.setText(
                    f"상대 CAD 체적 오차: {rel_err * 100:.3f}% ({rel_err:.3e})  ·  "
                    f"CAD {cad_v:.6g} {unit}³ / 메시 {mesh_v:.6g} {unit}³"
                )
            else:
                self.volume_error_label.setText(
                    f"Relative CAD volume error: {rel_err * 100:.3f}% ({rel_err:.3e})  ·  "
                    f"CAD {cad_v:.6g} {unit}³ / Mesh {mesh_v:.6g} {unit}³"
                )
            self.volume_error_label.show()
        else:
            self.volume_error_label.hide()

        sj = metrics["min_scaled_jacobian"]
        sicn = metrics["min_tet_sicn"]
        mr = metrics.get("min_mean_ratio")
        if mr is not None and sj is None and sicn is None:
            if ko:
                self.jacobian_sicn_label.setText(f"최소 평균비 (Mean ratio): {mr:.4f}  ·  최소 스케일드 야코비안: —")
            else:
                self.jacobian_sicn_label.setText(f"Min mean ratio: {mr:.4f}  ·  Min scaled Jacobian: —")
        elif is_general and sicn is None:
            sj_str = "—" if sj is None else f"{sj:.4f}"
            if ko:
                self.jacobian_sicn_label.setText(f"최소 스케일드 야코비안: {sj_str}")
            else:
                self.jacobian_sicn_label.setText(f"Min scaled Jacobian: {sj_str}")
        else:
            sj_str = "—" if sj is None else f"{sj:.4f}"
            sicn_str = "—" if sicn is None else f"{sicn:.4f}"
            if ko:
                self.jacobian_sicn_label.setText(f"최소 스케일드 야코비안: {sj_str}  ·  최소 사면체 SICN: {sicn_str}")
            else:
                self.jacobian_sicn_label.setText(f"Min scaled Jacobian: {sj_str}  ·  Min Tet SICN: {sicn_str}")

        ccx_gate = metrics["solver_gates"]["calculix"]
        rad_gate = metrics["solver_gates"]["radioss"]
        self.ccx_gate_badge.setText(ccx_gate["text"])
        self._style_solver_badge(self.ccx_gate_badge, ccx_gate["passed"])
        self.radioss_gate_badge.setText(rad_gate["text"])
        self._style_solver_badge(self.radioss_gate_badge, rad_gate["passed"])
        self.readout_frame.show()
        return metrics

    def _update_general_phase_card(self, candidate) -> None:
        summary = getattr(candidate, "summary", None) or {}
        if not isinstance(summary, dict):
            self.general_phase_card.hide()
            return
        ko = self._ko()
        hybrid_info = summary.get("hybrid")
        high_order = summary.get("high_order")
        criteria = summary.get("criteria_evaluation")
        has_any = any(isinstance(block, dict) and block for block in (hybrid_info, high_order, criteria))
        if not has_any:
            self.general_phase_card.hide()
            self._failing_criteria_ids = []
            self.highlight_failing_button.hide()
            return

        self.general_phase_title.setText(
            "메싱 인증 · 하이브리드 · 기준 평가 요약" if ko else "Mesher certification · hybrid · criteria summary"
        )

        if isinstance(hybrid_info, dict) and hybrid_info:
            strat = str(hybrid_info.get("strategy") or "")
            reg_strats = hybrid_info.get("region_strategies") or {}
            if strat == "quad-dominant":
                frac = float(hybrid_info.get("quad_area_fraction", 0.0)) * 100.0
                txt = (
                    f"2D 사각형 우선 구성: 사각 요소 면적 비율 {frac:.1f}%"
                    if ko
                    else f"2D Quad-dominant: quadrilateral area fraction {frac:.1f}%"
                )
            else:
                frac = float(hybrid_info.get("hex_volume_fraction", 0.0)) * 100.0
                swept_cnt = sum(1 for v in reg_strats.values() if str(v).startswith("swept") or "hex" in str(v))
                fb_cnt = max(0, len(reg_strats) - swept_cnt)
                if ko:
                    fb_txt = f" · 사면체 대체 {fb_cnt}개 영역" if fb_cnt else " · 전 영역 스윕/육면체 적용"
                    txt = f"3D 하이브리드: 육면체 체적 비율 {frac:.1f}% (스윕/육면체 {swept_cnt}개 영역{fb_txt})"
                else:
                    fb_txt = f" · {fb_cnt} tet-fallback region(s)" if fb_cnt else " · full hex/sweep coverage"
                    txt = f"3D Hybrid: hexahedral volume fraction {frac:.1f}% ({swept_cnt} hex/swept region(s){fb_txt})"
            self.general_hybrid_label.setText(txt)
            self.general_hybrid_label.show()
        else:
            self.general_hybrid_label.hide()

        if isinstance(high_order, dict) and high_order:
            cert = int(high_order.get("certified_cells", 0))
            exact = int(high_order.get("exact_field_cells", 0))
            damped = len(high_order.get("damped_nodes") or {})
            gap_h = float(high_order.get("max_target_gap_over_h", 0.0))
            if ko:
                ho_txt = (
                    f"2차 곡면 Bernstein 양의 야코비안 인증: {cert:,}개 요소 (정밀 적분 {exact:,}개) · "
                    f"중점 곡률 감쇠 절점 {damped:,}개 · 최대 CAD 간극/h {gap_h:.2e}"
                )
            else:
                ho_txt = (
                    f"Quadratic Bernstein certification: {cert:,} cells ({exact:,} exact-field) · "
                    f"damped midside nodes {damped:,} · max CAD gap/h {gap_h:.2e}"
                )
            self.general_high_order_label.setText(ho_txt)
            self.general_high_order_label.show()
        else:
            self.general_high_order_label.hide()

        if isinstance(criteria, dict) and criteria:
            cname = str(criteria.get("criteria_name") or "")
            qidx = float(criteria.get("quality_index", 0.0))
            sc = criteria.get("status_counts") or {}
            off = int(criteria.get("off_count", 0))
            failing_ids = [int(i) for i in (criteria.get("failing_element_ids") or ())]
            self._failing_criteria_ids = failing_ids
            if ko:
                crit_txt = (
                    f"품질 기준 ({cname}) · 종합 지수 {qidx:.3f} — "
                    f"이상 {sc.get('ideal', 0):,} / 양호 {sc.get('good', 0):,} / "
                    f"주의 {sc.get('warn', 0):,} / 불합격 {off:,}"
                )
            else:
                crit_txt = (
                    f"Criteria ({cname}) · quality index {qidx:.3f} — "
                    f"ideal {sc.get('ideal', 0):,} / good {sc.get('good', 0):,} / "
                    f"warn {sc.get('warn', 0):,} / fail {off:,}"
                )
            self.general_criteria_label.setText(crit_txt)
            self.general_criteria_label.show()
            self.highlight_failing_button.setVisible(bool(failing_ids) and self.viewport is not None)
        else:
            self._failing_criteria_ids = []
            self.general_criteria_label.hide()
            self.highlight_failing_button.hide()

        self.general_phase_card.show()

    def _update_timestep_notice(self):
        if not hasattr(self, "timestep_notice"):
            return
        if self.candidate is None:
            self._timestep_report = None
            self.timestep_notice.clear()
            self.timestep_notice.hide()
            return
        from ..application.explicit_timestep import estimate_candidate_timestep, timestep_notice_style

        unit = self.length.currentData() or getattr(self.candidate, "length_unit", None)
        report = estimate_candidate_timestep(
            self.candidate,
            self.session,
            material_id=self.material.currentData(),
            length_unit=unit,
        )
        self._timestep_report = report
        if report is None:
            self.timestep_notice.clear()
            self.timestep_notice.hide()
            return
        self.timestep_notice.setText(report.summary_ko if self._ko() else report.summary_en)
        self.timestep_notice.setStyleSheet(timestep_notice_style(report.severity, self.theme_mode))
        self.timestep_notice.show()

    def present_candidate(self, candidate):
        self._invalidate_replacement()
        self._presenting = True
        try:
            self._present_candidate(candidate)
        finally:
            self._presenting = False
        self._update_timestep_notice()
        self._sync_adoption()
        self.candidateStateChanged.emit()

    def _present_candidate(self, candidate):
        from ..adapters.mesher_v3.native_export import MeshResult
        from ..application.general_mesher import GeneralMesherCandidate
        from ..application.hybrid_assembly import HybridAssemblyCandidate
        from ..application.hybrid_hex_core import HybridHexCoreCandidate
        from ..application.structured_mesh import StructuredMeshCandidate

        if isinstance(candidate, MeshResult):
            candidate = build_mesher_v3_candidate(candidate)

        structured = isinstance(candidate, StructuredMeshCandidate)
        general = isinstance(candidate, GeneralMesherCandidate)
        v3 = isinstance(candidate, MesherV3Candidate)
        hybrid = isinstance(candidate, (HybridHexCoreCandidate, HybridAssemblyCandidate))
        revolved = isinstance(candidate, RevolvedSweepCandidate)
        ko = self._ko()

        if structured and candidate.dimension not in (2, 3):
            self.candidate = None
            self.summary.setText(
                "지원되지 않는 레시피 유형입니다. 평면 Quad4 및 스윕 Hex8만 채택할 수 있습니다."
                if ko
                else "Unsupported recipe family. Only planar quad4 and sweep hex8 are connected to adoption."
            )
            self.adopt_button.setEnabled(False)
            return

        target_kind = (
            "structured_recipe"
            if structured
            else "general_mesher"
            if general
            else "mesher_v3"
            if (v3 or hybrid)
            else "revolved_hex_sweep"
            if revolved
            else "cad_gmsh"
        )
        self.source_kind.blockSignals(True)
        idx = self.source_kind.findData(target_kind)
        if idx >= 0:
            self.source_kind.setCurrentIndex(idx)
        self.source_kind.blockSignals(False)
        self._clear_divisions()
        self._source_controls()
        if v3:
            mm_idx = self.length.findData("mm")
            if mm_idx >= 0 and self.length.currentIndex() != mm_idx:
                with QSignalBlocker(self.length):
                    self.length.setCurrentIndex(mm_idx)
        if general:
            with QSignalBlocker(self.length):
                u_idx = self.length.findData(candidate.length_unit)
                if u_idx >= 0:
                    self.length.setCurrentIndex(u_idx)
            opts = getattr(candidate, "options", None)
            if opts is not None:
                with QSignalBlocker(self.general_dimension):
                    d_idx = self.general_dimension.findData(opts.dimension)
                    if d_idx >= 0:
                        self.general_dimension.setCurrentIndex(d_idx)
                self._sync_general_strategies()
                with QSignalBlocker(self.general_strategy):
                    s_idx = self.general_strategy.findData(opts.strategy)
                    if s_idx >= 0:
                        self.general_strategy.setCurrentIndex(s_idx)
                with QSignalBlocker(self.general_order):
                    o_idx = self.general_order.findData(opts.order)
                    if o_idx >= 0:
                        self.general_order.setCurrentIndex(o_idx)
                with QSignalBlocker(self.general_msh_version):
                    m_idx = self.general_msh_version.findData(opts.msh_version)
                    if m_idx >= 0:
                        self.general_msh_version.setCurrentIndex(m_idx)
                with QSignalBlocker(self.general_calculix):
                    self.general_calculix.setChecked(bool(opts.calculix))
                with QSignalBlocker(self.general_unit):
                    gu_idx = self.general_unit.findData(opts.declared_unit)
                    if gu_idx >= 0:
                        self.general_unit.setCurrentIndex(gu_idx)
                with QSignalBlocker(self.general_h_max_rel):
                    self.general_h_max_rel.accept_value(str(opts.h_max_rel))
                with QSignalBlocker(self.general_deviation):
                    self.general_deviation.accept_value(str(opts.deviation_over_h))
                with QSignalBlocker(self.general_gradation):
                    self.general_gradation.accept_value(str(opts.gradation))
                with QSignalBlocker(self.general_criteria_profile):
                    cp_idx = self.general_criteria_profile.findData(opts.criteria_profile)
                    if cp_idx >= 0:
                        self.general_criteria_profile.setCurrentIndex(cp_idx)
                with QSignalBlocker(self.general_criteria_strict):
                    self.general_criteria_strict.setChecked(bool(opts.criteria_strict))
                self._sync_general_criteria_strict()
        self.candidate = candidate
        self._stamp = self.session.describe()
        self._fill_references()

        if general or v3 or hybrid or revolved:
            native = candidate.native
            metrics = self._update_readout_card(candidate)
            self._update_general_phase_card(candidate)
            node_cnt = len(native.nodes)
            elem_cnt = len(native.elements)
            part_cnt = len(native.parts)
            tie_cnt = len(getattr(native, "ties", ()) or ())
            fallback_note = ""
            if metrics["fallback_reason"]:
                fallback_note = (
                    f"\n사면체 대체 적용: {metrics['fallback_reason']}"
                    if ko
                    else f"\nTet fallback applied: {metrics['fallback_reason']}"
                )
            if ko:
                if general:
                    strat_lbl = getattr(candidate.options, "strategy", "auto")
                    ord_lbl = f"{getattr(candidate.options, 'order', 1)}차"
                    mode_tag = f"범용 CAD 메셔 완료 ({strat_lbl} · {ord_lbl})"
                elif v3:
                    mode_tag = f"CAELab 메시 V3 검증 완료 (타이드 {tie_cnt:,}쌍)" if tie_cnt else "CAELab 메시 V3 검증 완료"
                elif hybrid:
                    mode_tag = "하이브리드 육면체 코어 검증 완료"
                else:
                    mode_tag = "회전 다중 블록 스윕(Hex8) 검증 완료"
                self.summary.setText(
                    f"절점 {node_cnt:,}개 · {native.dimension}D 요소 {elem_cnt:,}개 · 파트 {part_cnt:,}개\n"
                    f"{mode_tag} · 단위: {native.length_unit}.{fallback_note}"
                )
            else:
                if general:
                    strat_lbl = getattr(candidate.options, "strategy", "auto")
                    ord_lbl = f"order {getattr(candidate.options, 'order', 1)}"
                    mode_tag = f"General CAD Mesher verified ({strat_lbl} · {ord_lbl})"
                elif v3:
                    mode_tag = f"CAELab Mesher V3 verified ({tie_cnt:,} tied pairs)" if tie_cnt else "CAELab Mesher V3 verified"
                elif hybrid:
                    mode_tag = "Hybrid Hex-Core verified"
                else:
                    mode_tag = "Revolved Multi-Block Sweep (Hex8) verified"
                self.summary.setText(
                    f"{node_cnt:,} nodes · {native.dimension}D elements {elem_cnt:,} · {part_cnt:,} parts\n"
                    f"{mode_tag} · Units: {native.length_unit}.{fallback_note}"
                )

            self.local_entity.clear()
            self.local_entity.addItem("선택된 항목 없음" if ko else "No part selected", None)
            parts_for_combo = candidate.parts if revolved else native.parts
            for part in parts_for_combo:
                self.local_entity.addItem(f"{part.name} ({part.dimension}D)", part.uuid)

            self.quality.setColumnHidden(3, False)
            rows = []
            if general:
                if ko:
                    self.quality.setHorizontalHeaderLabels(["요소 계열", "개수", "비율", "최소 야코비안"])
                else:
                    self.quality.setHorizontalHeaderLabels(["Family", "Count", "Share", "Min Jacobian"])
                total_elems = max(1, sum(metrics["family_counts"].values()))
                fam_sj = candidate.min_family_scaled_jacobians or _family_min_scaled_jacobians(native)
                for fam, cnt in metrics["family_counts"].items():
                    if cnt > 0:
                        share = f"{(cnt / total_elems) * 100:.1f}%"
                        sj_txt = f"{fam_sj[fam]:.4f}" if fam in fam_sj else "—"
                        rows.append((fam, f"{cnt:,}", share, sj_txt))
            elif v3:
                if ko:
                    self.quality.setHorizontalHeaderLabels(["요소 계열", "개수", "최소 야코비안", "최대 종횡비"])
                else:
                    self.quality.setHorizontalHeaderLabels(["Family", "Count", "Min Jacobian", "Max aspect"])
                fam_sj = _family_min_scaled_jacobians(native)
                fallback_sj = f"{candidate.min_scaled_jacobian:.4f}" if candidate.min_scaled_jacobian is not None else "—"
                for fam, cnt in metrics["family_counts"].items():
                    if cnt > 0:
                        sj_txt = f"{fam_sj[fam]:.4f}" if fam in fam_sj else (fallback_sj if len([1 for v in metrics["family_counts"].values() if v > 0]) == 1 else "—")
                        rows.append((fam, f"{cnt:,}", sj_txt, "—"))
                # Hide empty aspect column for V3 so no column is filled with dashes
                self.quality.setColumnHidden(3, True)
            elif isinstance(candidate, HybridHexCoreCandidate):
                if ko:
                    self.quality.setHorizontalHeaderLabels(["요소 계열", "개수", "최소 야코비안", "최대 종횡비"])
                else:
                    self.quality.setHorizontalHeaderLabels(["Family", "Count", "Min Jacobian", "Max aspect"])
                for fam_key, qrow in candidate.quality.items():
                    rows.append((
                        _canonical_family_label(fam_key),
                        f"{qrow['count']:,}",
                        f"{qrow['minimum_scaled_jacobian']:.4f}",
                        f"{qrow['max_edge_aspect_ratio']:.3f}",
                    ))
            elif isinstance(candidate, HybridAssemblyCandidate):
                if ko:
                    self.quality.setHorizontalHeaderLabels(["요소 계열", "개수", "최소 야코비안", "최대 종횡비"])
                else:
                    self.quality.setHorizontalHeaderLabels(["Family", "Count", "Min Jacobian", "Max aspect"])
                agg = {}
                for p in candidate.report.get("parts", {}).values():
                    for fam_key, qrow in p.get("quality", {}).items():
                        canon = _canonical_family_label(fam_key)
                        cur = agg.setdefault(canon, {"count": 0, "sj": math.inf, "ar": 0.0})
                        cur["count"] += int(qrow["count"])
                        cur["sj"] = min(cur["sj"], float(qrow["minimum_scaled_jacobian"]))
                        cur["ar"] = max(cur["ar"], float(qrow["max_edge_aspect_ratio"]))
                for canon, cur in agg.items():
                    rows.append((canon, f"{cur['count']:,}", f"{cur['sj']:.4f}", f"{cur['ar']:.3f}"))
            else:
                if ko:
                    self.quality.setHorizontalHeaderLabels(["요소 계열", "개수", "최소 야코비안", "최대 종횡비"])
                else:
                    self.quality.setHorizontalHeaderLabels(["Family", "Count", "Min Jacobian", "Max aspect"])
                for fam_key, qrow in candidate.quality.get("by_type", {}).items():
                    canon = _canonical_family_label(fam_key)
                    if canon not in SOLID_ELEMENT_FAMILIES:
                        continue
                    rows.append((
                        canon,
                        f"{qrow['count']:,}",
                        f"{qrow['min_scaled_jacobian']:.4f}",
                        f"{qrow['max_edge_aspect_ratio']:.3f}",
                    ))
            rows.sort(key=lambda item: _family_sort_key(item[0]))
            self.quality.setRowCount(len(rows))
            for r_idx, vals in enumerate(rows):
                for c_idx, val in enumerate(vals):
                    self.quality.setItem(r_idx, c_idx, QTableWidgetItem(str(val)))
            self.quality.resizeColumnsToContents()
            header_h = max(24, self.quality.horizontalHeader().sizeHint().height())
            fit_h = max(96, min(165, header_h + max(1, len(rows)) * 20 + 8))
            self.quality.setMinimumHeight(fit_h)
            self.quality.setMaximumHeight(fit_h)
            self.preview_mode.setCurrentIndex(0)
            self.preview_mode.setEnabled(revolved)
            self.refresh_preview()
            return

        self.quality.setColumnHidden(3, False)
        self.general_phase_card.hide()

        physical = [cell for cell in candidate.cells if cell.dimension == candidate.dimension]
        excluded = len(candidate.cells) - len(physical)
        minimum = candidate.quality.minimum(("quad4" if candidate.dimension == 2 else "hex8") if structured else "triangle3" if candidate.dimension == 2 else "tetra4")
        minimum_text = "unavailable" if minimum is None else f"{minimum:.4f}"
        if ko:
            verdict = "통과" if candidate.quality.passed else "차단됨 — 문제 요소를 확인하세요"
            metric_label = "최소 스케일드 야코비안" if structured else "최소 품질"
            self.summary.setText(
                f"절점 {len(candidate.nodes)}개 · 물리 요소 {len(physical)}개 · PART {len([p for p in candidate.parts if p.dimension == candidate.dimension])}개\n"
                f"{metric_label} {minimum_text} · {verdict}\n저차원 경계 셀 {excluded}개는 채택에서 제외됩니다. 단위: {candidate.length_unit}."
            )
        else:
            verdict = "Passed" if candidate.quality.passed else "Blocked — inspect flagged elements"
            self.summary.setText(
                f"{len(candidate.nodes)} nodes · {len(physical)} physical elements · {len([p for p in candidate.parts if p.dimension == candidate.dimension])} parts\n"
                f"{'Minimum scaled Jacobian' if structured else 'Minimum quality'} {minimum_text} · {verdict}\n{excluded} lower-dimensional cells excluded from adoption. Units: {candidate.length_unit}."
            )
        self._update_readout_card(candidate)
        self.length.setCurrentIndex(max(0, self.length.findData(candidate.length_unit)))
        self.length.setEnabled(candidate.length_unit == "unknown")
        self.local_entity.clear()
        if ko:
            self.local_entity.addItem("선택된 패치 없음" if structured else "국부 세분화 없음", None)
        else:
            self.local_entity.addItem("No patch selected" if structured else "No local refinement", None)
        for part in candidate.parts:
            self.local_entity.addItem(f"{part.name} ({part.dimension}D)", part.uuid)
        xao = next((asset.path for asset in candidate.assets if asset.kind == "xao"), None)
        if xao:
            self.source.setText(xao)
            self.policy.setCurrentIndex(0)
        if structured:
            from ..application.mesh_candidates import AssetDigest
            source = next((asset for asset in candidate.assets if asset.kind == "source_recipe"),
                          next(asset for asset in candidate.assets if asset.kind == "recipe"))
            self.source.blockSignals(True)
            self.source.setText(source.path)
            self.source.blockSignals(False)
            self._set_divisions(json.loads(candidate.recipe_json), AssetDigest("source_recipe", source.path, source.sha256))
            self._source_controls()
        self.dimension.setCurrentIndex(self.dimension.findData(candidate.dimension))
        if structured:
            from ..application.structured_geometry import CONTRACT
            quality = candidate.quality
            quad = candidate.dimension == 2
            self.preview_mode.setCurrentIndex(0)
            if ko:
                self.quality.setHorizontalHeaderLabels(["범위", "지표", "값", "판정 기준"])
                rows = [("전체 메시", "최소 스케일드 야코비안", f"{quality.minimum_scaled_jacobian:.6g}",
                         f">= {CONTRACT['quad_min_corner_signed_scaled_jacobian' if quad else 'hex_min_sampled_scaled_jacobian']}"),
                        ("전체 메시", "최대 모서리 종횡비", f"{quality.maximum_edge_aspect_ratio:.6g}",
                         f"<= {CONTRACT['quad_max_edge_aspect_ratio' if quad else 'hex_max_edge_aspect_ratio']}"),
                        ("전체 메시", f"면적 ({candidate.length_unit}^2)" if quad else f"부피 ({candidate.length_unit}^3)",
                         f"{quality.measure:.8g}", f"이론값 {quality.expected_measure:.8g}")]
            else:
                self.quality.setHorizontalHeaderLabels(["Scope", "Metric", "Value", "Admission"])
                rows = [("Whole mesh", "Min scaled Jacobian", f"{quality.minimum_scaled_jacobian:.6g}",
                         f">= {CONTRACT['quad_min_corner_signed_scaled_jacobian' if quad else 'hex_min_sampled_scaled_jacobian']}"),
                        ("Whole mesh", "Max edge aspect", f"{quality.maximum_edge_aspect_ratio:.6g}",
                         f"<= {CONTRACT['quad_max_edge_aspect_ratio' if quad else 'hex_max_edge_aspect_ratio']}"),
                        ("Whole mesh", f"Area ({candidate.length_unit}^2)" if quad else f"Volume ({candidate.length_unit}^3)",
                         f"{quality.measure:.8g}", f"Expected {quality.expected_measure:.8g}")]
            self.quality.setRowCount(len(rows))
            for row, values in enumerate(rows):
                for col, value in enumerate(values):
                    self.quality.setItem(row, col, QTableWidgetItem(value))
            self.quality.resizeColumnsToContents()
            header_h = max(24, self.quality.horizontalHeader().sizeHint().height())
            fit_h = max(96, min(165, header_h + max(1, len(rows)) * 20 + 8))
            self.quality.setMinimumHeight(fit_h)
            self.quality.setMaximumHeight(fit_h)
            self.quality.setToolTip("Whole-candidate metrics, not individual element quality. Patch selection highlights physical elements.")
            self.refresh_preview()
            self._running(False)
            return
        self.quality.setHorizontalHeaderLabels(["요소", "유형", "품질", "상태"] if ko else ["Element", "Type", "Quality", "Status"])
        unsupported = candidate.quality.unsupported_ids[:100]
        rows = sorted(candidate.quality.cells, key=lambda item: (item.problem is None, item.q))[:100 - len(unsupported)]
        self.quality.setRowCount(len(rows) + len(unsupported))
        for row, item in enumerate(rows, len(unsupported)):
            for col, value in enumerate((item.element_id, item.kind, f"{item.q:.5g}", item.problem or "OK")):
                self.quality.setItem(row, col, QTableWidgetItem(str(value)))
        for row, identifier in enumerate(unsupported):
            for col, value in enumerate((identifier, "Unsupported", "—", "Unsupported element type")):
                self.quality.setItem(row, col, QTableWidgetItem(str(value)))
        self.quality.resizeColumnsToContents()
        header_h = max(24, self.quality.horizontalHeader().sizeHint().height())
        fit_h = max(96, min(165, header_h + max(1, len(rows) + len(unsupported)) * 20 + 8))
        self.quality.setMinimumHeight(fit_h)
        self.quality.setMaximumHeight(fit_h)
        self.quality.setToolTip("Up to 100 worst elements; full inventory is preserved in candidate metadata.")
        self.preview_mode.setEnabled(candidate.dimension == 3)
        if candidate.dimension != 3:
            self.preview_mode.setCurrentIndex(0)
        self.refresh_preview()
        self.adopt_button.setEnabled(candidate.quality.passed)

    def refresh_preview(self):
        if self.candidate is None:
            return
        cand_dim = getattr(self.candidate, "dimension", 3) if not self._hybrid() else 3
        dimension = self.preview_mode.currentData() or cand_dim
        projection = candidate_projection(self.candidate, dimension=dimension)
        if self._docked and self._host is not None and hasattr(self._host, "preview_candidate_mesh"):
            ko = self._ko()
            src_name = Path(self.source.text()).name if self.source.text().strip() else ""
            if self._general() or type(self.candidate).__name__ == "GeneralMesherCandidate":
                title = f"{src_name} — 범용 CAD 메셔" if ko else f"{src_name} — General CAD Mesher"
            elif isinstance(self.candidate, MesherV3Candidate) or self._v3():
                title = f"{src_name} — CAELab 메시 V3" if ko else f"{src_name} — CAELab Mesher V3"
            elif self._hybrid():
                title = f"{src_name} — 하이브리드 육면체 코어" if ko else f"{src_name} — Hybrid Hex-Core"
            elif self._revolved():
                title = f"{src_name} — 회전 다중 블록 스윕 (Hex8)" if ko else f"{src_name} — Revolved Sweep (Hex8)"
            else:
                title = src_name or None
            self._host.preview_candidate_mesh(projection, title=title.strip(" —") if title else None)
            vp = self._active_viewport()
        else:
            vp = self.viewport
            if vp is not None:
                vp.set_mesh(projection)
        if vp is not None and self._structured() and self.candidate.dimension == 2:
            from ..application.structured_geometry import sub, validate_recipe
            source = validate_recipe(json.loads(self.candidate.recipe_json))
            corners = source["singles"][0]["corners"]
            # An arbitrary isometric direction can be edge-on to an oblique patch.
            vp.orient_view(source["source_normal"], sub(corners[3], corners[0]))

    def _highlight(self, ids):
        vp = self._active_viewport()
        if vp is None or self.candidate is None:
            return
        native = _unwrap_native_mesh(self.candidate)
        mesh_uuid = native.mesh_uuid if native is not None else self.candidate.mesh_uuid
        geo_uuid = (native.geometry_resource_uuid if native is not None else self.candidate.geometry_resource_uuid) or mesh_uuid
        cand_dim = getattr(self.candidate, "dimension", 3) if not self._hybrid() else 3
        active_dim = int(self.preview_mode.currentData() or cand_dim)
        vp.set_selection({
            "document_id": mesh_uuid,
            "document_epoch": mesh_uuid,
            "projection_revision": active_dim,
            "revision": 0,
            "kind": "element",
            "ids": ids,
            "resource_revisions": {geo_uuid: 0},
            "refs": [{"resource_id": geo_uuid, "entity_kind": "element", "local_id": identifier} for identifier in ids],
        })

    def pick_entity(self, picked):
        candidate = self.candidate
        if candidate is None:
            return
        native = _unwrap_native_mesh(candidate)
        mesh_uuid = native.mesh_uuid if native is not None else candidate.mesh_uuid
        if picked.get("document_id") != mesh_uuid:
            return
        cells = candidate.cells if hasattr(candidate, "cells") else (native.elements if native is not None else ())
        cell = next((cell for cell in cells if cell.id == picked.get("id")), None)
        if cell is None:
            return
        self.local_entity.setCurrentIndex(self.local_entity.findData(cell.part_uuid))
        self.highlight_entity()

    def highlight_entity(self):
        if self.candidate is None:
            return
        identifier = self.local_entity.currentData()
        native = _unwrap_native_mesh(self.candidate)
        parts = self.candidate.parts if hasattr(self.candidate, "parts") else (native.parts if native is not None else ())
        part = next((part for part in parts if part.uuid == identifier), None)
        if part is None:
            self._highlight([])
            return
        cand_is_v3 = isinstance(self.candidate, MesherV3Candidate)
        cand_dim = getattr(self.candidate, "dimension", 3) if not self._hybrid() else 3
        desired = 1 if part.dimension == 2 and cand_dim == 3 and not self._hybrid() and not cand_is_v3 else 0
        if self.preview_mode.currentIndex() != desired:
            self.preview_mode.setCurrentIndex(desired)
        self._highlight(list(part.element_ids))
        vp = self._active_viewport()
        if self._ko():
            suffix = (
                ("분할 수는 레시피에서 정의됩니다." if vp else "3D 미리보기가 비활성화되어 있습니다.")
                if self._structured()
                else "단면 절단 또는 요소 계열 색상으로 내부 품질을 확인하세요."
                if (cand_is_v3 or self._hybrid() or self._revolved())
                else "국부 크기를 입력한 뒤 새 후보를 생성하세요."
            )
            self.pick_hint.setText(f"{part.name} ({part.dimension}D) 선택됨. {suffix}")
        else:
            suffix = (
                ("Seeds are defined in the recipe." if vp else "3D preview is disabled.")
                if self._structured()
                else "Use section cut or element-family coloring to inspect internal cells."
                if (cand_is_v3 or self._hybrid() or self._revolved())
                else "Enter a local size, then generate a new candidate."
            )
            self.pick_hint.setText(f"Selected {part.name} ({part.dimension}D). {suffix}")

    def highlight_quality(self):
        if (
            self._active_viewport() is None
            or self.candidate is None
            or self._structured()
            or isinstance(self.candidate, MesherV3Candidate)
            or type(self.candidate).__name__ == "GeneralMesherCandidate"
            or self._hybrid()
            or self._revolved()
        ):
            return
        ids = [int(self.quality.item(index.row(), 0).text()) for index in self.quality.selectionModel().selectedRows()]
        dimensions = {cell.dimension for cell in self.candidate.cells if cell.id in ids}
        desired = 1 if dimensions == {2} and self.candidate.dimension == 3 else 0
        if self.preview_mode.currentIndex() != desired:
            self.preview_mode.setCurrentIndex(desired)
        if len(dimensions) > 1:
            self.pick_hint.setText("Select elements from one dimension to highlight them together.")
            self._highlight([])
            return
        self._highlight(ids)

    def adopt(self):
        if self._task is not None or self.candidate is None:
            return False
        if not self._candidate_supports_session_adoption():
            return False
        try:
            length_val = (
                "mm" if isinstance(self.candidate, MesherV3Candidate)
                else self.candidate.length_unit if type(self.candidate).__name__ == "GeneralMesherCandidate"
                else self.length.currentData()
            )
            mesh = self.candidate.to_native_mesh(length_unit=length_val)
            replaced = self._selected_parts()
            material, section = self.material.currentData(), self.section.currentData()
            stamp = dict(self._stamp)
        except Exception as exc:
            self._show_error(exc)
            return False
        if replaced:
            if self._replacement_plan is None or not self.replacement_reviewed.isChecked():
                self._show_error("Review the replacement and stale targets before applying it.")
                return False
            plan = self._replacement_plan
            publish = lambda: self.session.apply_cad_mesh_replacement(plan["plan_id"],
                expected_document_id=plan["document_id"], expected_revision=plan["revision"])
        else:
            publish = lambda: self.session.adopt_mesh_candidate(mesh, material_id=material, property_id=section,
                expected_document_id=stamp["document_id"], expected_revision=stamp["revision"],
                expected_document_epoch=stamp.get("document_epoch"))
        self._adopting = True
        self._start(publish)
        self.cancel_job.setEnabled(False)
        self.close_button.setEnabled(False)
        self.summary.setText("원본 자산을 검증하고 메시를 채택하는 중…" if self._ko() else "Validating source assets and adopting the mesh…")
        return True

    def review_replacement(self):
        if self._task is not None or self.candidate is None or not self._selected_parts():
            return False
        self._invalidate_replacement()
        try:
            from ..cae_core import PrepError
            current = self.session.describe()
            if any(current[key] != self._stamp[key] for key in ("document_id", "revision", "document_epoch")):
                raise PrepError("document_conflict", "The model changed. Reopen the candidate before reviewing replacement.")
            length_val = "mm" if isinstance(self.candidate, MesherV3Candidate) else self.length.currentData()
            mesh = self.candidate.to_native_mesh(length_unit=length_val)
            parts, material, section = self._selected_parts(), self.material.currentData(), self.section.currentData()
        except Exception as exc:
            self._show_error(exc)
            return False
        self._reviewing = True
        self._task_review_generation = self._review_generation
        return self._start(lambda: self.session.plan_cad_mesh_replacement(mesh,
            replace_part_ids=parts, material_id=material, property_id=section))

    def request_close(self):
        if self._adopting:
            return
        self._invalidate_replacement()
        if self._task is not None:
            self._closing = True
            self._cancel.set()
            self.cancel_job.setEnabled(False)
            self.error.setText("메시 생성 워커를 중지하는 중…" if self._ko() else "Stopping the mesh worker…")
            return
        if callable(self._reject_callback):
            self._reject_callback()
        else:
            self.closeRequested.emit()


def _panel_prop(attr: str) -> property:
    return property(
        lambda self: getattr(self.mesh_candidate_panel, attr),
        lambda self, value: setattr(self.mesh_candidate_panel, attr, value),
    )


class MeshCandidateDialog(QDialog):
    """Backward-compatible modal dialog wrapping (MeshViewport + MeshCandidatePanel)."""

    adopted = Signal(object)
    sessionEvent = Signal(dict)
    generationProgress = Signal(str, int, int)

    candidate = _panel_prop("candidate")
    result = _panel_prop("result")
    backend = _panel_prop("backend")
    _task = _panel_prop("_task")
    _cancel = _panel_prop("_cancel")
    _closing = _panel_prop("_closing")
    _adopting = _panel_prop("_adopting")
    _reviewing = _panel_prop("_reviewing")
    _presenting = _panel_prop("_presenting")
    _running_job = _panel_prop("_running_job")
    _replacement_plan = _panel_prop("_replacement_plan")
    _review_generation = _panel_prop("_review_generation")
    _task_review_generation = _panel_prop("_task_review_generation")
    _failing_criteria_ids = _panel_prop("_failing_criteria_ids")
    _stamp = _panel_prop("_stamp")
    _seed_recipe = _panel_prop("_seed_recipe")
    _seed_source = _panel_prop("_seed_source")
    _geometry_vertex_ids = _panel_prop("_geometry_vertex_ids")
    division_edits = _panel_prop("division_edits")
    geometry_edits = _panel_prop("geometry_edits")
    _geometry_dirty = _panel_prop("_geometry_dirty")
    _timestep_report = _panel_prop("_timestep_report")
    ui_language = _panel_prop("ui_language")
    theme_mode = _panel_prop("theme_mode")

    preview_mode = _panel_prop("preview_mode")
    pick_hint = _panel_prop("pick_hint")
    mode_tabs = _panel_prop("mode_tabs")
    mode_subtitle = _panel_prop("mode_subtitle")
    form = _panel_prop("form")
    source_kind = _panel_prop("source_kind")
    source = _panel_prop("source")
    output = _panel_prop("output")
    source_unit = _panel_prop("source_unit")
    general_unit = _panel_prop("general_unit")
    general_dim_strat_widget = _panel_prop("general_dim_strat_widget")
    general_dimension = _panel_prop("general_dimension")
    general_strategy = _panel_prop("general_strategy")
    general_order_msh_widget = _panel_prop("general_order_msh_widget")
    general_order = _panel_prop("general_order")
    general_msh_version = _panel_prop("general_msh_version")
    general_calculix = _panel_prop("general_calculix")
    general_sizing_widget = _panel_prop("general_sizing_widget")
    general_h_max_rel = _panel_prop("general_h_max_rel")
    general_deviation = _panel_prop("general_deviation")
    general_gradation = _panel_prop("general_gradation")
    general_criteria_profile = _panel_prop("general_criteria_profile")
    general_criteria_strict = _panel_prop("general_criteria_strict")
    general_controls_widget = _panel_prop("general_controls_widget")
    general_controls_badge = _panel_prop("general_controls_badge")
    general_controls_edit_button = _panel_prop("general_controls_edit_button")
    general_seed = _panel_prop("general_seed")
    v3_solver_target = _panel_prop("v3_solver_target")
    v3_mode = _panel_prop("v3_mode")
    v3_order = _panel_prop("v3_order")
    allow_tet_fallback = _panel_prop("allow_tet_fallback")
    size = _panel_prop("size")
    dimension = _panel_prop("dimension")
    policy = _panel_prop("policy")
    local_entity = _panel_prop("local_entity")
    local_size = _panel_prop("local_size")
    new_recipe_button = _panel_prop("new_recipe_button")
    project_recipe_button = _panel_prop("project_recipe_button")
    load_divisions_button = _panel_prop("load_divisions_button")
    divisions = _panel_prop("divisions")
    layers = _panel_prop("layers")
    geometry_toggle = _panel_prop("geometry_toggle")
    geometry_panel = _panel_prop("geometry_panel")
    geometry_hint = _panel_prop("geometry_hint")
    geometry_form = _panel_prop("geometry_form")
    fork_button = _panel_prop("fork_button")
    advanced_toggle = _panel_prop("advanced_toggle")
    advanced_panel = _panel_prop("advanced_panel")
    generate_button = _panel_prop("generate_button")
    cancel_job = _panel_prop("cancel_job")
    open_button = _panel_prop("open_button")
    progress_widget = _panel_prop("progress_widget")
    progress_bar = _panel_prop("progress_bar")
    progress_stage_label = _panel_prop("progress_stage_label")
    results_scroll = _panel_prop("results_scroll")
    summary = _panel_prop("summary")
    readout_frame = _panel_prop("readout_frame")
    readout_title = _panel_prop("readout_title")
    family_counts_label = _panel_prop("family_counts_label")
    volume_error_label = _panel_prop("volume_error_label")
    jacobian_sicn_label = _panel_prop("jacobian_sicn_label")
    ccx_gate_badge = _panel_prop("ccx_gate_badge")
    radioss_gate_badge = _panel_prop("radioss_gate_badge")
    general_phase_card = _panel_prop("general_phase_card")
    general_phase_title = _panel_prop("general_phase_title")
    general_hybrid_label = _panel_prop("general_hybrid_label")
    general_high_order_label = _panel_prop("general_high_order_label")
    general_criteria_label = _panel_prop("general_criteria_label")
    highlight_failing_button = _panel_prop("highlight_failing_button")
    timestep_notice = _panel_prop("timestep_notice")
    quality = _panel_prop("quality")
    adopt_form = _panel_prop("adopt_form")
    length = _panel_prop("length")
    material = _panel_prop("material")
    section = _panel_prop("section")
    replace = _panel_prop("replace")
    replacement_details = _panel_prop("replacement_details")
    replacement_reviewed = _panel_prop("replacement_reviewed")
    error = _panel_prop("error")
    workspace_preview_button = _panel_prop("workspace_preview_button")
    review_button = _panel_prop("review_button")
    adopt_button = _panel_prop("adopt_button")
    close_button = _panel_prop("close_button")

    def __init__(
        self,
        session,
        parent=None,
        *,
        enable_viewport=True,
        backend=None,
        language=None,
        theme_mode=None,
        initial_source_kind=None,
        controls_provider=None,
    ):
        super().__init__(parent)
        self.session = session
        ui_language = _resolve_dialog_language(language, parent)
        theme = _resolve_dialog_theme(theme_mode, parent)
        if controls_provider is None and parent is not None and hasattr(parent, "mesh_controls_dock"):
            controls_provider = parent.mesh_controls_dock.current_controls
        self.setWindowTitle("메시 — 후보 검토 및 채택" if ui_language == "ko" else "Mesh — review candidate")
        self.setMinimumSize(820, 540)
        available = self.screen().availableGeometry()
        self.resize(min(1280, available.width() - 40), min(860, available.height() - 60))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)
        split = QSplitter(self)
        layout.addWidget(split, 1)

        viewport = None
        self.inspection_bar = None
        if enable_viewport:
            from .viewport import MeshViewport
            viewport = MeshViewport(self)
            if theme == "dark":
                viewport.set_theme_mode("dark")
            self.inspection_bar = ViewportInspectionBar(
                viewport,
                self,
                language=ui_language,
                theme_mode=theme,
            )
            viewport_host = QWidget(self)
            viewport_col = QVBoxLayout(viewport_host)
            viewport_col.setContentsMargins(0, 0, 0, 0)
            viewport_col.setSpacing(0)
            viewport_col.addWidget(self.inspection_bar)
            viewport_col.addWidget(viewport, 1)
            split.addWidget(viewport_host)

        self.mesh_candidate_panel = MeshCandidatePanel(
            session,
            self,
            viewport=viewport,
            host=parent,
            backend=backend,
            language=ui_language,
            theme_mode=theme,
            initial_source_kind=initial_source_kind,
            docked=False,
            controls_provider=controls_provider,
        )
        self.mesh_candidate_panel._start_hook = self._start
        self.mesh_candidate_panel._completed_hook = self._completed
        self.mesh_candidate_panel._failed_hook = self._failed
        self.mesh_candidate_panel._accept_callback = self.accept
        self.mesh_candidate_panel._reject_callback = lambda: super(MeshCandidateDialog, self).reject()

        if viewport is not None:
            viewport.diagnostic.connect(self.mesh_candidate_panel._show_error)
            viewport.entityPicked.connect(self.mesh_candidate_panel.pick_entity)

        self.mesh_candidate_panel.adopted.connect(self.adopted.emit)
        self.mesh_candidate_panel.sessionEvent.connect(self.sessionEvent.emit)
        self.mesh_candidate_panel.generationProgress.connect(self.generationProgress.emit)
        self.mesh_candidate_panel.closeRequested.connect(self.reject)
        self.finished.connect(self._finished)

        split.addWidget(self.mesh_candidate_panel)
        if enable_viewport:
            split.setSizes([700, 580])

        if theme == "dark" or theme_mode is not None or ui_language == "ko":
            self.apply_theme_mode(theme)

    @property
    def viewport(self):
        return self.mesh_candidate_panel.viewport

    @viewport.setter
    def viewport(self, value) -> None:
        self.mesh_candidate_panel.viewport = value

    def __getattr__(self, name: str):
        panel = self.__dict__.get("mesh_candidate_panel")
        if panel is not None and hasattr(panel, name):
            return getattr(panel, name)
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    def _start(self, function):
        return self.mesh_candidate_panel._start_impl(function)

    def _completed(self, candidate):
        self.mesh_candidate_panel._completed(candidate)

    def _failed(self, exc):
        self.mesh_candidate_panel._failed(exc)

    def apply_theme_mode(self, mode: str) -> None:
        self.mesh_candidate_panel.apply_theme_mode(mode)
        resolved = self.mesh_candidate_panel.theme_mode
        qss = build_stylesheet(resolved)
        if resolved == "light" and self.mesh_candidate_panel._ko():
            qss += "\nQWidget { font-family: 'Malgun Gothic', 'Segoe UI'; }\n"
        self.setStyleSheet(qss)
        self.style().unpolish(self)
        self.style().polish(self)
        if self.viewport is not None and hasattr(self.viewport, "set_theme_mode"):
            self.viewport.set_theme_mode(resolved)
        if self.inspection_bar is not None:
            self.inspection_bar.apply_theme_mode(resolved)

    def apply_ui_language(self, lang: str) -> None:
        self.mesh_candidate_panel.apply_ui_language(lang)
        ko = self.mesh_candidate_panel._ko()
        self.setWindowTitle("메시 — 후보 검토 및 채택" if ko else "Mesh — review candidate")
        if self.inspection_bar is not None:
            self.inspection_bar.apply_ui_language(self.mesh_candidate_panel.ui_language)
        if self.mesh_candidate_panel.theme_mode == "light":
            self.apply_theme_mode(self.mesh_candidate_panel.theme_mode)

    def _finished(self, _):
        self.mesh_candidate_panel._invalidate_replacement()
        self.mesh_candidate_panel._unsubscribe()

    def reject(self):
        self.mesh_candidate_panel.request_close()

    def closeEvent(self, event):
        if self.mesh_candidate_panel._task is not None:
            event.ignore()
            self.reject()
        else:
            vp = self.viewport
            if vp is not None and hasattr(vp, "shutdown"):
                vp.shutdown()
            super().closeEvent(event)


def _session_to_native_mesh(session):
    """Build a NativeMesh snapshot from the currently loaded PrepSession projection."""
    from ..application.mesh_candidates import (
        CellInventory, MeshCell, MeshNode, MeshPart, NativeMesh, PHYSICAL_FAMILIES,
    )
    from ..cae_core.errors import PrepError

    summary = session.describe()
    view = session.mesh_view()
    node_ids = view.get("node_ids", ())
    points = view.get("points", ())
    cells = view.get("cells", ())
    if not cells:
        return None
    length_unit = str((summary.get("units") or {}).get("length") or "mm")
    nodes = tuple(MeshNode(int(nid), tuple(float(v) for v in xyz)) for nid, xyz in zip(node_ids, points))

    type_map = {
        "triangle": 2,
        "triangle3": 2,
        "quad": 3,
        "tetra": 4,
        "tetra4": 4,
        "hexahedron": 5,
        "wedge": 6,
        "wedge6": 6,
        "triangle6": 9,
        "tetra10": 11,
        "quad8": 16,
        "hex20": 17,
        "wedge15": 18,
    }
    part_names = {
        int(p["id"]): str(p.get("name") or f"Part {p['id']}")
        for p in view.get("parts", ())
        if p.get("id") is not None
    }
    elements = []
    part_elements: dict[int, list[int]] = {}
    part_dims: dict[int, int] = {}
    for cell in cells:
        ctype = str(cell.get("type") or "").lower()
        gmsh_type = type_map.get(ctype)
        if gmsh_type is None or gmsh_type not in PHYSICAL_FAMILIES:
            raise PrepError(
                "solver_element_unsupported",
                f"CalculiX export does not support element {cell.get('id')} ({ctype}).",
            )
        fam = PHYSICAL_FAMILIES[gmsh_type]
        pid = int(cell.get("part_id") or 1)
        puuid = f"part-{pid}"
        eid = int(cell["id"])
        elements.append(
            MeshCell(
                id=eid,
                dimension=fam.dimension,
                element_type=gmsh_type,
                element_name=fam.gmsh_name,
                order=fam.order,
                node_ids=tuple(int(n) for n in cell["nodes"]),
                part_uuid=puuid,
            )
        )
        part_elements.setdefault(pid, []).append(eid)
        part_dims[pid] = max(part_dims.get(pid, fam.dimension), fam.dimension)
    parts = tuple(
        MeshPart(
            uuid=f"part-{pid}",
            dimension=part_dims[pid],
            backend_tag=pid,
            name=part_names.get(pid, f"Part {pid}"),
            element_ids=tuple(eids),
        )
        for pid, eids in sorted(part_elements.items())
    )
    inventory_counts = Counter(
        (c.dimension, c.element_type, c.element_name, c.order) for c in elements
    )
    inventory = tuple(
        CellInventory(dim, typ, name, order, count, "physical", True)
        for (dim, typ, name, order), count in sorted(inventory_counts.items())
    )
    used_nodes = {nid for c in elements for nid in c.node_ids}
    unused = tuple(n.id for n in nodes if n.id not in used_nodes)
    max_dim = max((e.dimension for e in elements), default=3)
    return NativeMesh(
        nodes=nodes,
        elements=tuple(elements),
        parts=parts,
        length_unit=length_unit,
        geometry_resource_uuid=None,
        mesh_uuid=str(summary.get("document_id") or "session-mesh"),
        dimension=max_dim,
        inventory=inventory,
        omitted_boundary_cells=0,
        unused_node_ids=unused,
        assets=(),
        source_kind="session_mesh",
    )


class MeshWorkflow(QObject):
    """Host guard and public entry points shared by all native presentations."""
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.new_action = host._action("project", "New model…", self.new_document, "Ctrl+N", action_id="file.new")
        self.general_mesh_action = host._action("mesh", "General CAD mesh (caelab-mesher)…", self.general_mesh,
                                                action_id="mesh.general_mesher")
        self.mesh_action = host._action("mesh", "CAD / mesh candidate…", self.mesh, action_id="mesh.candidate")
        self.structured_mesh_action = host._action("mesh", "Structured quad / sweep hex…", self.structured_mesh,
                                                   action_id="mesh.structured_builder")
        self.features_action = host._action("mesh", "Inspect geometry features…", self.geometry_features,
                                            action_id="mesh.geometry_features")
        self.export_action = host._action("export", "Export Starter and Engine…", self.export, action_id="file.export_solver")
        self.export_calculix_action = host._action(
            "export", "Export CalculiX mesh (.inp)…", self.export_calculix,
            action_id="file.export_calculix",
        )
        self.cases_action = host._action("card", "Analysis cases…", self.cases, action_id="model.analysis_cases")
        self.dialog = None

    def geometry_features(self):
        if self.host._busy:
            return
        from .geometry_features import GeometryFeaturesDialog
        self.dialog = GeometryFeaturesDialog(self.host, enable_viewport=self.host.viewport is not None)
        self.dialog.exec()

    def cases(self):
        if self.host._busy or not self.host._finish_pending_edits():
            return
        if not self.host.session.describe().get("document_id"):
            return
        from .analysis_cases import AnalysisCasesDialog
        self.dialog = AnalysisCasesDialog(self.host.session, self.host)
        self.dialog.exec()
        self.host.refresh_document()

    def new_document(self):
        if self.host._busy:
            return
        def create():
            self.dialog = NewDocumentDialog(self.host.session, self.host)
            if self.dialog.exec():
                self.host.refresh_document(rebuild_viewport=True)
        self.host._before_replace(create)

    def mesh(self):
        if self.host._busy or not self.host._finish_pending_edits():
            return
        if not self.host.session.describe().get("document_id"):
            self.host.statusBar().showMessage(
                "모델을 먼저 생성하거나 연 뒤 재료와 단면 속성을 준비하세요."
                if getattr(self.host, "ui_language", "en") == "ko"
                else "Create or open a model, then create its material and section first."
            )
            return
        self.dialog = MeshCandidateDialog(
            self.host.session,
            self.host,
            enable_viewport=self.host.viewport is not None,
            language=getattr(self.host, "ui_language", "en"),
            theme_mode=getattr(self.host, "theme_mode", "light"),
        )
        if self.dialog.exec():
            self.host.refresh_document(rebuild_viewport=True)
            if self.dialog.result and self.dialog.result.get("mesh_relationships", {}).get("stale_targets"):
                dialog = self.host.open_prepared_mesh()
                if dialog is not None:
                    dialog.tabs.setCurrentIndex(1)

    def general_mesh(self):
        if self.host._busy or not self.host._finish_pending_edits():
            return
        if not self.host.session.describe().get("document_id"):
            self.host.statusBar().showMessage(
                "모델을 먼저 생성하거나 연 뒤 재료와 단면 속성을 준비하세요."
                if getattr(self.host, "ui_language", "en") == "ko"
                else "Create or open a model, then create its material and section first."
            )
            return
        if hasattr(self.host, "open_mesh_micro_panel"):
            self.host.open_mesh_micro_panel(source_kind="general_mesher")
            return
        if hasattr(self.host, "open_mesh_candidate_dock"):
            self.host.open_mesh_candidate_dock(source_kind="general_mesher")
            return
        self.dialog = MeshCandidateDialog(
            self.host.session,
            self.host,
            enable_viewport=self.host.viewport is not None,
            language=getattr(self.host, "ui_language", "en"),
            theme_mode=getattr(self.host, "theme_mode", "light"),
            initial_source_kind="general_mesher",
        )
        if self.dialog.exec():
            self.host.refresh_document(rebuild_viewport=True)

    def structured_mesh(self):
        if self.host._busy or not self.host._finish_pending_edits():
            return
        if not self.host.session.describe().get("document_id"):
            self.host.statusBar().showMessage(
                "모델을 먼저 생성하거나 연 뒤 재료와 단면 속성을 준비하세요."
                if getattr(self.host, "ui_language", "en") == "ko"
                else "Create or open a model, then create its material and section first."
            )
            return
        self.dialog = MeshCandidateDialog(
            self.host.session,
            self.host,
            enable_viewport=self.host.viewport is not None,
            language=getattr(self.host, "ui_language", "en"),
            theme_mode=getattr(self.host, "theme_mode", "light"),
            initial_source_kind="structured_recipe",
        )
        if self.dialog.exec():
            self.host.refresh_document(rebuild_viewport=True)

    def export(self):
        if self.host._busy or not self.host._finish_pending_edits():
            return
        self.dialog = SolverExportDialog(self.host.session, self.host)
        if self.dialog.exec():
            result = self.dialog.result
            self.host.statusBar().showMessage(f"Exported {result['starter_path']} and {result['engine_path']}")

    def export_calculix(self, destination: str | Path | None = None) -> bool:
        if self.host._busy or not self.host._finish_pending_edits():
            return False
        from ..application.mesher_solver_gate import write_calculix_mesh_include
        from ..cae_core.errors import PrepError

        ko = getattr(self.host, "ui_language", "en") == "ko"
        summary = self.host.session.describe()
        mesh_target = None
        if summary.get("document_id") and summary.get("element_count", 0) > 0:
            try:
                mesh_target = _session_to_native_mesh(self.host.session)
            except (PrepError, OSError, ValueError) as exc:
                self.host._show_error(exc)
                return False
        if mesh_target is None and self.dialog is not None and getattr(self.dialog, "candidate", None) is not None:
            mesh_target = self.dialog.candidate
        if mesh_target is None:
            title = "CalculiX 메시 내보내기" if ko else "Export CalculiX mesh"
            msg = (
                "내보낼 활성 메시가 없습니다. 먼저 Radioss 덱/프로젝트를 열거나 메시를 생성·채택하세요."
                if ko
                else "No active mesh to export. Open a deck/project or generate and adopt a mesh first."
            )
            self.host._message_box().information(self.host, title, msg)
            self.host.statusBar().showMessage(msg, 6000)
            return False

        if destination is None:
            title = "CalculiX 메시(.inp) 내보내기" if ko else "Export CalculiX mesh (.inp)"
            default_name = f"{summary.get('name') or 'calculix_mesh'}.inp"
            path, _ = self.host._file_dialog().getSaveFileName(
                self.host,
                title,
                default_name,
                "CalculiX input (*.inp *.inc);;All files (*)",
            )
            if not path:
                return False
        else:
            path = str(destination)

        try:
            parts = write_calculix_mesh_include(mesh_target, path, overwrite=True)
        except (PrepError, OSError, ValueError) as exc:
            self.host._show_error(exc)
            return False

        self.host.statusBar().showMessage(
            f"CalculiX 메시 내보내기 완료 ({len(parts)}개 PART): {path}"
            if ko
            else f"Exported CalculiX mesh ({len(parts)} ELSET(s)): {path}",
            8000,
        )
        return True
