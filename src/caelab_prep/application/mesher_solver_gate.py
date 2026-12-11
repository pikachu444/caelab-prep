"""Native element admissibility for the generated mesh connection.

The verified family is only one prerequisite for a structural solve. This
boundary does not handle user-authored solver inputs or choose formulations.
"""
from collections import defaultdict
import errno
import math
from numbers import Integral
import os
from pathlib import Path
from shutil import copyfileobj
import sys
from tempfile import TemporaryDirectory

from ..cae_core.errors import PrepError
from .mesh_candidates import MeshCandidate, NativeMesh, PHYSICAL_FAMILIES
from .tet10_geometry import native_tet10_nodes


# V3 imports these CAD formats through Gmsh OCC without a format override.
_V3_CAD_EXTENSIONS = (".step", ".stp", ".brep", ".iges", ".igs")

# (Gmsh type, dimension, order, full node count). The tested OpenCourant wedge
# keyword selects a thick shell, so an ordinary wedge has no entry here.
CALCULIX_ELEMENT_TYPES = {
    2: "S3", 3: "S4", 4: "C3D4", 5: "C3D8", 6: "C3D6",
    9: "S6", 11: "C3D10", 16: "S8", 17: "C3D20", 18: "C3D15",
}
_CCX = {
    (kind, family.dimension, family.order, family.width): CALCULIX_ELEMENT_TYPES[kind]
    for kind, family in PHYSICAL_FAMILIES.items() if kind in CALCULIX_ELEMENT_TYPES
}
# Gather quadratic brick and prism nodes into CCX order from Gmsh connectivity.
_CCX_SLOTS = {
    11: native_tet10_nodes(tuple(range(10))),
    17: (*range(8), 8, 11, 13, 9, 16, 18, 19, 17, 10, 12, 14, 15),
    18: (*range(6), 6, 9, 7, 12, 14, 13, 8, 10, 11),
}
# Zero-based slots in the emitted CalculiX connectivity (faces S1–S6).
_CCX_BRICK_CORNERS = (
    (0, 1, 2, 3), (4, 5, 6, 7), (0, 1, 5, 4),
    (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7),
)
_CCX_BRICK_MIDSIDES = (
    (8, 9, 10, 11), (12, 13, 14, 15), (8, 17, 12, 16),
    (9, 18, 13, 17), (10, 19, 14, 18), (11, 16, 15, 19),
)
GMSH_SLOTS_FROM_CALCULIX = {
    kind: tuple(sorted(range(len(slots)), key=slots.__getitem__))
    for kind, slots in _CCX_SLOTS.items()
}
_RAD = {(4, 3, 1, 4): "/TETRA4", (5, 3, 1, 8): "/BRICK",
        (2, 2, 1, 3): "/SH3N", (3, 2, 1, 4): "/SHELL"}
_PROFILES = {("calculix", "2.21"): _CCX, ("opencourant", "20261011"): _RAD,
             ("openradioss", "2472f27484c2f19c2300d9c18d522b297ce818eb"): _RAD}


def _generated_profile(mesh, solver, version):
    profile = _PROFILES.get((solver, version))
    if profile is None or not mesh.elements:
        raise PrepError("solver_element_unsupported", f"No generated-mesh profile for {solver} {version}, or empty mesh.")
    return profile


def _element_keyword(cell, profile, solver, version):
    key = (cell.element_type, cell.dimension, cell.order, len(cell.node_ids))
    keyword = profile.get(key)
    if keyword is None or len(set(cell.node_ids)) != len(cell.node_ids):
        raise PrepError("solver_element_unsupported",
                        f"{solver} {version} cannot export element {cell.id} ({cell.element_name}, Gmsh {cell.element_type}).")
    return keyword


def require_generated_mesh_support(mesh, *, solver, version):
    """Validate the entire physical connectivity before opening an export file."""
    profile = _generated_profile(mesh, solver, version)
    kinds = {_element_keyword(cell, profile, solver, version) for cell in mesh.elements}
    return tuple(sorted(kinds))


def _ccx_real(value):
    """Use maximum available precision within ccx 2.21's 20-character input field."""
    for precision in range(17, 0, -1):
        token = format(value, f".{precision}g")
        if len(token) <= 20:
            return token
    raise PrepError("invalid_candidate", "Coordinate cannot be encoded in a CalculiX input field.")


def _ccx_id(value):
    # CCX 2.21 reads I10 and stores the label in a signed 32-bit integer.
    return type(value) is int and 0 < value <= 2_147_483_647


def _write_calculix_mesh(stream, mesh, part_sets, *, version="2.21"):
    profile = _generated_profile(mesh, "calculix", version)
    membership = {part.uuid: set(part.element_ids) for part in mesh.parts}
    if (len(membership) != len(mesh.parts) or any(
            len(membership[p.uuid]) != len(p.element_ids) or not all(map(_ccx_id, p.element_ids))
            for p in mesh.parts)):
        raise PrepError("invalid_candidate", "Duplicate mesh part identifier or invalid part membership.")
    groups = defaultdict(list)
    for cell in mesh.elements:
        keyword = _element_keyword(cell, profile, "calculix", version)
        if not _ccx_id(cell.id) or cell.id not in membership.get(cell.part_uuid, ()):
            raise PrepError("invalid_candidate", "Missing or duplicate element or part reference.")
        membership[cell.part_uuid].remove(cell.id)
        slots = _CCX_SLOTS.get(cell.element_type)
        ordered = tuple(cell.node_ids[i] for i in slots) if slots else cell.node_ids
        groups[(part_sets[cell.part_uuid], keyword, len(ordered))].append((cell.id, *ordered))
    if any(membership.values()):
        raise PrepError("invalid_candidate", "A source part contains extra or ambiguous elements.")
    blocks = ((*key, rows) for key, rows in groups.items())
    _write_calculix_records(stream, ((n.id, n.xyz) for n in mesh.nodes), blocks, mesh.ties,
                            length_unit=mesh.length_unit)


def _write_calculix_records(stream, nodes, blocks, ties, *, length_unit, node_set=None):
    """Validate and write public IDs and blocks already ordered for CalculiX."""
    if length_unit not in ("mm", "cm", "m"):
        raise PrepError("unknown_length_unit", "Declare mm, cm or m for the mesh coordinates.")
    stream.write(f"** CAELab mesh coordinates in {length_unit}\n")
    stream.write(f"*NODE,NSET={node_set}\n" if node_set else "*NODE\n")
    node_ids = set()
    encoded = {}
    for node, xyz in nodes:
        point = tuple(xyz)
        if (not _ccx_id(node) or node in node_ids or len(point) != 3
                or not all(type(value) in (int, float) and math.isfinite(value) for value in point)):
            raise PrepError("invalid_candidate", "Generated nodes require distinct positive IDs and finite coordinates.")
        node_ids.add(node)
        fields = tuple(_ccx_real(value) if value else "0" for value in point)
        if encoded.setdefault(tuple(map(float, fields)), point) != point:
            raise PrepError("invalid_candidate", "Distinct mesh coordinates coincide at CalculiX field precision.")
        stream.write(f"{node}," + ",".join(fields) + "\n")
    cell_types = {}
    used = set()
    master_connectivity = {e: None for tie in ties for e, _ in tie.master_element_sides}
    for name, keyword, width, elements in blocks:
        stream.write(f"*ELEMENT,TYPE={keyword},ELSET={name}\n")
        # CCX accepts at most sixteen fields in an element record's first line.
        fmt = ",".join(["%d"] * min(width + 1, 16))
        if width + 1 > 16:
            fmt += ",\n" + ",".join(["%d"] * (width + 1 - 16))
        fmt += "\n"
        for row in elements:
            element, *conn = row
            if (not _ccx_id(element) or element in cell_types or len(set(conn)) != width
                    or not all(type(n) is int for n in conn) or not node_ids.issuperset(conn)):
                raise PrepError("invalid_candidate", "Missing or duplicate element or node reference.")
            cell_types[element] = keyword
            if ties:
                used.update(conn)
                if element in master_connectivity:
                    master_connectivity[element] = conn
            stream.write(fmt % row)
    if not cell_types:
        raise PrepError("empty_mesh", "The mesh contains no physical elements.")
    assigned_slaves = set()
    for i, tie in enumerate(ties, 1):
        if (not tie.slave_node_tags or not tie.master_element_sides
                or any(not isinstance(n, Integral) or isinstance(n, bool) or n not in used
                       for n in tie.slave_node_tags)
                or any(not isinstance(e, Integral) or isinstance(e, bool)
                       or cell_types.get(e) not in ("C3D8", "C3D20")
                       or not isinstance(s, Integral) or isinstance(s, bool)
                       or not 1 <= s <= 6 for e, s in tie.master_element_sides)):
            raise PrepError("invalid_candidate", "A CalculiX tie references missing nodes or invalid brick sides.")
        slaves = set(tie.slave_node_tags)
        if assigned_slaves & slaves:
            raise PrepError("invalid_candidate", "A slave node belongs to multiple ties.")
        for element, side in tie.master_element_sides:
            conn = master_connectivity[element]
            slots = _CCX_BRICK_CORNERS[side - 1]
            if cell_types[element] == "C3D20":
                slots += _CCX_BRICK_MIDSIDES[side - 1]
            if any(conn[slot] in slaves for slot in slots):
                raise PrepError("invalid_candidate", "A slave node belongs to its own master face.")
        assigned_slaves.update(slaves)
        stream.write(f"*NSET,NSET=SLN{i}\n")
        for start in range(0, len(tie.slave_node_tags), 16):
            stream.write(",".join(map(str, tie.slave_node_tags[start:start + 16])) + "\n")
        stream.write(f"*SURFACE,NAME=SL{i},TYPE=NODE\nSLN{i}\n*SURFACE,NAME=MS{i},TYPE=ELEMENT\n")
        for element, side in tie.master_element_sides:
            stream.write(f"{element},S{side}\n")
        stream.write(f"*TIE,NAME=T{i}\nSL{i},MS{i}\n")


def _rename_noreplace(source, destination):
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(source), os.fsencode(destination)
    if sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        rename = libc.renameat2
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        at_fdcwd, rename_noreplace = -100, 1
        status = rename(at_fdcwd, src, at_fdcwd, dst, rename_noreplace)
    elif sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        rename = libc.renamex_np
        rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        rename_excl = 0x00000004
        status = rename(src, dst, rename_excl)
    else:
        raise OSError(errno.ENOTSUP, "Atomic exclusive rename is unavailable.", destination)
    if status != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), destination)


def _publish_new_file(staged, path):
    # Windows rename is exclusive on the destination, including on FAT/exFAT.
    if os.name == "nt":
        os.rename(staged, path)
        return
    try:
        os.link(staged, path)
        return
    except OSError as exc:
        if exc.errno not in (errno.EOPNOTSUPP, errno.ENOSYS, errno.EPERM):
            raise
    with TemporaryDirectory(dir=path.parent, prefix=".ccx-publish-") as temporary:
        copy = Path(temporary) / path.name
        with staged.open("rb") as source, copy.open("xb") as stream:
            copyfileobj(source, stream)
        _rename_noreplace(copy, path)


def write_calculix_mesh_include(
    candidate,
    destination: str | os.PathLike[str],
    *,
    version: str = "2.21",
    length_unit: str | None = None,
    overwrite: bool = False,
) -> dict[str, str]:
    """Write a CalculiX include from a mesh candidate or a neutral NativeMesh.

    Returns part UUIDs mapped to their ELSET names. Coordinates keep their
    declared units. The caller supplies materials, sections, loads and steps.
    """
    path = Path(destination).expanduser()
    resolved = path.resolve()
    source_paths = (getattr(candidate, "msh_path", None), getattr(candidate, "original_source_path", None))
    if any(source and resolved == Path(source).resolve() for source in source_paths):
        raise PrepError("invalid_request", "The destination must differ from the source mesh assets.")
    if isinstance(candidate, NativeMesh):
        mesh = candidate
        if length_unit is not None and length_unit != mesh.length_unit:
            raise PrepError("unit_mismatch", "Changing the declared unit requires coordinate conversion.")
    elif isinstance(candidate, MeshCandidate):
        # Boundary facets aren't exported as solid elements. For each exported
        # cell outside the legacy metric, require a positive SDK Jacobian bound.
        unchecked = set(candidate.quality.unsupported_ids) - set(candidate.positive_jacobian_ids)
        unsupported = tuple(cell.id for cell in candidate.cells
                            if cell.dimension == candidate.dimension and cell.id in unchecked)
        mesh = candidate._to_native_mesh(length_unit=length_unit, unsupported_ids=unsupported)
    elif length_unit is None:
        mesh = candidate.to_native_mesh()
    else:
        mesh = candidate.to_native_mesh(length_unit=length_unit)
    if any(resolved == Path(asset.path).resolve() for asset in mesh.assets):
        raise PrepError("invalid_request", "The destination must differ from the source mesh assets.")
    if (overwrite and mesh.source_kind == "mesher_v3"
            and any(p.name.lower().endswith(_V3_CAD_EXTENSIONS) for p in (path, resolved))):
        # Persisted V3 meshes may have no CAD path. Protect CAD destinations
        # without depending on where the mesh or original CAD is now stored.
        raise PrepError("invalid_request", "V3 CalculiX export cannot overwrite a CAD destination.")
    part_sets = {part.uuid: f"PART_{index}" for index, part in enumerate(mesh.parts, 1) if part.element_ids}
    with TemporaryDirectory(dir=path.parent, prefix=".ccx-") as temporary:
        staged = Path(temporary) / "mesh.inc"
        with staged.open("w", encoding="ascii", newline="\n") as stream:
            _write_calculix_mesh(stream, mesh, part_sets, version=version)
        if overwrite:
            os.replace(staged, path)
        else:
            _publish_new_file(staged, path)
    return part_sets
