"""Take a snapshot of the final Gmsh model and export it with its public IDs.

The mesh writers produce includes. Analysis export adds material, section,
constraint, loading and output cards in N, mm, Mg and seconds.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from math import isfinite, pi, sqrt
from numbers import Integral
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import numpy as np

from ...application.mesh_candidates import (
    PHYSICAL_FAMILIES, AssetDigest, CellInventory, MeshNode, MeshPart, NativeMesh, PhysicalMeshCell, TieSurface,
)
from ...application.mesher_solver_gate import (
    CALCULIX_ELEMENT_TYPES, GMSH_SLOTS_FROM_CALCULIX, _ccx_real, _publish_new_file, _write_calculix_records,
)
from ...cae_core.errors import PrepError
from ...radioss import modeling as rad

_RAD = {2: "SH3N", 3: "SHELL", 4: "TETRA4", 5: "BRICK", 11: "TETRA10", 17: "BRIC20"}
_SHELL = {2, 3, 9, 16}
_TRI = ((0, 1), (1, 2), (2, 0))
_QUAD = ((0, 1), (1, 2), (2, 3), (3, 0))
_EDGES = {
    9: _TRI,
    16: _QUAD,
    11: _TRI + ((0, 3), (1, 3), (2, 3)),
    17: _QUAD + tuple((i + 4, j + 4) for i, j in _QUAD) + tuple((i, i + 4) for i in range(4)),
    18: _TRI + tuple((i + 3, j + 3) for i, j in _TRI) + tuple((i, i + 3) for i in range(3)),
}
_HEX_FACES = ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7))


@dataclass(frozen=True)
class ElementBlock:
    part: int
    kind: int
    tags: np.ndarray
    nodes: np.ndarray  # native CCX order, public node tags


@contextmanager
def _new_files(directory):
    """Publish completed files exclusively. Roll back published files on collision."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory) as tmp:
        stage = Path(tmp)
        yield stage
        published = []
        try:
            for source in sorted(stage.iterdir(), reverse=True):  # publish the Starter last
                destination = directory / source.name
                _publish_new_file(source, destination)
                published.append(destination)
        except BaseException:
            for path in published:
                path.unlink()
            raise


def _native_slots(properties, kind):
    _, dim, _, width, local, corners = properties
    if kind not in _EDGES:
        return np.arange(width)
    ref = np.reshape(local, (width, dim))
    slots = list(range(corners))
    for a, b in _EDGES[kind]:
        midpoint = (ref[a] + ref[b]) * 0.5
        hits = np.flatnonzero(np.linalg.norm(ref - midpoint, axis=1) < 1e-12)
        if len(hits) != 1:
            raise PrepError("solver_element_unsupported", "Missing quadratic reference edge node.")
        slots.append(int(hits[0]))
    if sorted(slots) != list(range(width)):
        raise PrepError("solver_element_unsupported", "Ambiguous quadratic edge ordering.")
    return slots


def create_result(
    gmsh,
    msh_path,
    solver_target,
    parts,
    defeature_audit,
    ties=(),
    *,
    source_digest,
    cad_volume=None,
    mesh_volume=None,
    min_scaled_jacobian=None,
):
    model = gmsh.model
    dim = model.getDimension()
    tags, xyz, _ = model.mesh.getNodes(returnParametricCoord=False)
    order = np.argsort(tags)
    tags = np.asarray(tags)[order]
    xyz = np.reshape(xyz, (-1, 3))[order]
    if not len(tags) or tags[0] <= 0 or np.any(tags[1:] == tags[:-1]) or not np.isfinite(xyz).all():
        raise PrepError("invalid_candidate", "Invalid node table in the final model.")
    blocks = []
    for _, entity in model.getEntities(dim):
        kinds, ids, connectivity = model.mesh.getElements(dim, entity)
        if not len(kinds):
            continue
        groups = model.getPhysicalGroupsForEntity(dim, entity)
        if len(groups) != 1:
            raise PrepError("invalid_candidate", f"Meshed entity {entity} must belong to exactly one physical part.")
        part = int(groups[0])
        for k, eids, nodes in zip(kinds, ids, connectivity, strict=True):
            kind = int(k)
            if kind not in CALCULIX_ELEMENT_TYPES or (solver_target == "opencourant" and kind not in _RAD):
                raise PrepError("solver_element_unsupported", f"{solver_target} cannot export Gmsh {kind}.")
            properties = model.mesh.getElementProperties(kind)
            conn = nodes.reshape(len(eids), properties[3])
            blocks.append(ElementBlock(part, kind, eids.copy(), conn[:, _native_slots(properties, kind)]))
    if not blocks:
        raise PrepError("invalid_candidate", "No top-dimensional elements.")
    element_ids = np.concatenate([b.tags for b in blocks])
    if min(element_ids) <= 0 or len(np.unique(element_ids)) != len(element_ids):
        raise PrepError("invalid_candidate", "Element IDs must be distinct and positive.")
    return MeshResult(
        Path(msh_path),
        solver_target,
        tuple(parts),
        tuple(defeature_audit),
        tuple(ties),
        tags,
        xyz,
        tuple(blocks),
        cad_volume,
        mesh_volume,
        min_scaled_jacobian,
        _identity=uuid5(NAMESPACE_URL, f"caelab:mesher-v3:{source_digest}"),
        _source_asset=AssetDigest("msh", str(msh_path), source_digest),
    )


def _write_rows(stream, rows, fmt):
    for start in range(0, len(rows), 8192):
        stream.writelines(fmt % tuple(row) for row in rows[start : start + 8192])


def _calculix_rows(ids, connectivity):
    for start in range(0, len(ids), 8192):
        end = start + 8192
        yield from ((eid, *row) for eid, row in zip(ids[start:end].tolist(), connectivity[start:end].tolist()))


@dataclass(frozen=True)
class MeshResult:
    msh_path: Path
    solver_target: str
    parts: tuple
    defeature_audit: tuple
    ties: tuple[TieSurface, ...]
    node_tags: np.ndarray
    xyz: np.ndarray
    blocks: tuple[ElementBlock, ...]
    cad_volume: float | None
    mesh_volume: float | None
    min_scaled_jacobian: float | None
    _identity: UUID = field(default_factory=uuid4, repr=False, compare=False)
    _source_asset: AssetDigest | None = field(default=None, repr=False, compare=False)

    def to_native_mesh(self, *, length_unit=None) -> NativeMesh:
        """Snapshot the published physical mesh in the neutral DTO's Gmsh ordering."""
        if length_unit not in (None, "mm"):
            raise PrepError("unit_mismatch", "V3 STEP coordinates are in mm.")
        tags, points = np.asarray(self.node_tags), np.asarray(self.xyz)
        if (tags.ndim != 1 or tags.dtype.kind not in "iu" or not len(tags) or
                np.any(tags <= 0) or points.shape != (len(tags), 3) or
                points.dtype.kind not in "fiu" or not np.isfinite(points).all()):
            raise PrepError("invalid_candidate", "V3 requires positive node IDs and finite 3D coordinates.")
        nodes = tuple(MeshNode(int(tag), tuple(map(float, point))) for tag, point in zip(tags, points))
        node_ids = {node.id for node in nodes}
        if len(node_ids) != len(nodes):
            raise PrepError("invalid_candidate", "Duplicate node IDs in the V3 result.")
        part_ids = {}
        members = defaultdict(list)
        counts = Counter()
        element_types = {}
        used = set()
        cells = []
        for block in self.blocks:
            if not isinstance(block.kind, Integral) or block.kind not in PHYSICAL_FAMILIES:
                raise PrepError("solver_element_unsupported", f"Unsupported V3 element type {block.kind}.")
            family = PHYSICAL_FAMILIES[block.kind]
            ids, connectivity = np.asarray(block.tags), np.asarray(block.nodes)
            if (ids.ndim != 1 or not len(ids) or ids.dtype.kind not in "iu" or np.any(ids <= 0)
                    or connectivity.shape != (len(ids), family.width) or connectivity.dtype.kind not in "iu"
                    or isinstance(block.part, bool) or not isinstance(block.part, Integral) or block.part <= 0):
                raise PrepError("invalid_candidate", "Invalid V3 element IDs, part or connectivity table.")
            key = (family.dimension, int(block.part))
            if key not in part_ids:
                part_ids[key] = str(uuid5(self._identity, f"{family.dimension}:{block.part}"))
            if block.kind in GMSH_SLOTS_FROM_CALCULIX:
                connectivity = connectivity[:, GMSH_SLOTS_FROM_CALCULIX[block.kind]]
            for tag, row in zip(ids, connectivity):
                eid, conn = int(tag), tuple(map(int, row))
                if eid in element_types or len(set(conn)) != family.width or not node_ids.issuperset(conn):
                    raise PrepError("invalid_candidate", "Duplicate V3 element ID or invalid node references.",
                                    {"element_id": eid})
                element_types[eid] = block.kind
                used.update(conn)
                members[key].append(eid)
                cells.append(PhysicalMeshCell(eid, family.dimension, int(block.kind), family.gmsh_name,
                                              family.order, conn, part_ids[key]))
            counts[(family.dimension, int(block.kind), family.gmsh_name, family.order)] += len(ids)
        if not cells:
            raise PrepError("empty_mesh", "The V3 result contains no physical elements.")
        if self.parts and {p.original_entity for p in self.parts} != {tag for _, tag in members}:
            raise PrepError("invalid_candidate", "V3 part declarations disagree with element ownership.")
        parts = tuple(MeshPart(part_ids[key], key[0], key[1], f"Part_{key[1]}", tuple(ids))
                      for key, ids in members.items())
        inventory = tuple(CellInventory(dim, typ, name, order, count, "solid" if dim == 3 else "shell", True)
                          for (dim, typ, name, order), count in sorted(counts.items()))
        ties = []
        for tie in self.ties:
            slaves, masters = tie.slave_node_tags, tie.master_element_sides
            if not len(slaves) or not len(masters) or not used.issuperset(slaves):
                raise PrepError("invalid_candidate", "A V3 tie has empty sides or missing secondary nodes.")
            if not all(isinstance(n, Integral) and not isinstance(n, bool) for n in slaves):
                raise PrepError("invalid_candidate", "V3 tie node tags must be integers.")
            if any(not isinstance(i, Integral) or isinstance(i, bool) for pair in masters for i in pair):
                raise PrepError("invalid_candidate", "V3 tie element tags and side numbers must be integers.")
            if any(len(pair) != 2 or element_types.get(pair[0]) not in (5, 17)
                   or not 1 <= pair[1] <= 6 for pair in masters):
                raise PrepError("invalid_candidate", "A V3 tie references missing nodes or invalid brick sides.")
            ties.append(TieSurface(tuple(map(int, slaves)), tuple((int(e), int(s)) for e, s in masters)))
        return NativeMesh(nodes, tuple(cells), parts, "mm", None, str(self._identity),
                          max(p.dimension for p in parts), inventory, 0,
                          tuple(node.id for node in nodes if node.id not in used),
                          (self._source_asset,) if self._source_asset else (),
                          source_kind="mesher_v3", ties=tuple(ties))

    @property
    def interface_policy(self):
        if not self.ties:
            return "conformal"
        return "tied_inter_type2" if self.solver_target == "opencourant" else "tied_calculix"

    def _ccx_mesh(self, f):
        tags, points = np.asarray(self.node_tags), np.asarray(self.xyz)
        if (tags.ndim != 1 or not len(tags) or tags.dtype.kind not in "iu"
                or points.shape != (len(tags), 3) or points.dtype.kind not in "fiu"):
            raise PrepError("invalid_candidate", "Invalid V3 node table.")
        blocks = []
        for block in self.blocks:
            if not isinstance(block.kind, Integral) or block.kind not in CALCULIX_ELEMENT_TYPES:
                raise PrepError("solver_element_unsupported", f"CalculiX cannot export Gmsh {block.kind}.")
            width = PHYSICAL_FAMILIES[block.kind].width
            ids, connectivity = np.asarray(block.tags), np.asarray(block.nodes)
            if (ids.ndim != 1 or not len(ids) or ids.dtype.kind not in "iu"
                    or connectivity.shape != (len(ids), width) or connectivity.dtype.kind not in "iu"
                    or isinstance(block.part, bool) or not isinstance(block.part, Integral) or block.part <= 0):
                raise PrepError("invalid_candidate", "Invalid V3 element IDs, part or connectivity table.")
            blocks.append((f"P{block.part}", CALCULIX_ELEMENT_TYPES[block.kind], width,
                           _calculix_rows(ids, connectivity)))
        if self.parts and {p.original_entity for p in self.parts} != {block.part for block in self.blocks}:
            raise PrepError("invalid_candidate", "V3 part declarations disagree with element ownership.")
        nodes = zip(tags.tolist(), points.tolist())
        _write_calculix_records(f, nodes, blocks, self.ties, length_unit="mm", node_set="ALLN")

    def write_calculix(self, destination):
        path = Path(destination)
        with (
            _new_files(path.parent) as stage,
            (stage / path.name).open("w", encoding="ascii", newline="\n") as f,
        ):
            self._ccx_mesh(f)
        return path

    def _rad_mesh(self, f):
        f.write("/NODE\n")
        for n, xyz in zip(self.node_tags, self.xyz, strict=True):
            f.write(f"{n:10d}" + "".join(map(rad.real, xyz)) + "\n")
        for block in self.blocks:
            if block.kind not in _RAD:
                raise PrepError(
                    "solver_element_unsupported", f"OpenCourant cannot export {CALCULIX_ELEMENT_TYPES[block.kind]}."
                )
            f.write(f"/{_RAD[block.kind]}/{block.part}\n")
            conn = block.nodes
            if block.kind == 17:
                conn = conn[:, [*range(12), *range(16, 20), *range(12, 16)]]
            rows = np.column_stack((block.tags, conn))
            if block.kind == 11:
                fmt = "%10d\n" + "%10d" * 10
            elif block.kind == 17:
                fmt = "%10d" * 9 + "\n" + "%10d" * 8 + "\n" + "%10d" * 4
            else:
                fmt = "%10d" * rows.shape[1]
            _write_rows(f, rows, fmt + "\n")

    def write_opencourant(self, destination):
        """Write a geometry include using the part IDs from the final mesh."""
        path = Path(destination)
        with (
            _new_files(path.parent) as stage,
            (stage / path.name).open("w", encoding="ascii", newline="\n") as f,
        ):
            self._rad_mesh(f)
        return path

    def export_analysis(
        self,
        output_dir,
        *,
        support_nodes,
        nodal_forces,
        young_modulus,
        poisson_ratio,
        mass_density,
        shell_thickness_mm=None,
        ramp_time_s=None,
        hold_time_s=None,
    ):
        """Export a fixed-support linear elastic load case using public node IDs."""
        valid_ids = set(map(int, self.node_tags))
        members = {n for group in support_nodes.values() for n in group}
        if any(
            not isinstance(n, Integral) or isinstance(n, bool)
            for group in (members, nodal_forces)
            for n in group
        ):
            raise PrepError("invalid_value", "Nodal loads and supports require integral IDs.")
        supports = tuple(sorted(map(int, members)))
        if not supports or not valid_ids.issuperset(supports):
            raise PrepError("invalid_value", "Supports require existing mesh nodes.")
        if not nodal_forces or not valid_ids.issuperset(nodal_forces):
            raise PrepError("invalid_value", "Nodal loads require existing mesh nodes.")
        forces = {n: np.asarray(vector, dtype=float) for n, vector in nodal_forces.items()}
        if any(v.shape != (3,) or not np.isfinite(v).all() for v in forces.values()):
            raise PrepError("invalid_value", "A nodal load requires three finite components.")
        if (
            not isfinite(young_modulus)
            or young_modulus <= 0
            or not -1 < poisson_ratio < 0.5
            or not isfinite(mass_density)
            or mass_density <= 0
        ):
            raise PrepError("invalid_value", "Invalid isotropic elastic material.")
        shells = any(b.kind in _SHELL for b in self.blocks)
        if shells and (
            shell_thickness_mm is None or not isfinite(shell_thickness_mm) or shell_thickness_mm <= 0
        ):
            raise PrepError("invalid_value", "Specify a positive physical shell thickness in mm.")
        ccx = self.solver_target == "calculix"
        filename = "model.inp" if ccx else "model_0000.rad"
        with (
            _new_files(output_dir) as stage,
            (stage / filename).open("w", encoding="ascii", newline="\n") as f,
        ):
            if ccx:
                self._ccx_mesh(f)
                f.write(
                    f"*MATERIAL,NAME=ELASTIC_BODY\n*ELASTIC\n{_ccx_real(young_modulus)},{_ccx_real(poisson_ratio)}\n"
                )
                f.write(f"*DENSITY\n{_ccx_real(mass_density)}\n*ELSET,ELSET=ALLE\n")
                part_ids = sorted({b.part for b in self.blocks})
                for part in part_ids:
                    f.write(f"P{part}\n")
                for part in part_ids:
                    if shells:
                        f.write(
                            f"*SHELL SECTION,ELSET=P{part},MATERIAL=ELASTIC_BODY\n{_ccx_real(shell_thickness_mm)}\n"
                        )
                    else:
                        f.write(f"*SOLID SECTION,ELSET=P{part},MATERIAL=ELASTIC_BODY\n")
                f.write("*STEP\n*STATIC\n*BOUNDARY\n")
                f.writelines(f"{n},1,3,0.\n" for n in supports)
                f.write("*CLOAD\n")
                for node, vector in sorted(forces.items()):
                    for i, value in enumerate(vector, 1):
                        if value:
                            f.write(f"{node},{i},{_ccx_real(value)}\n")
                f.write("*EL PRINT,ELSET=ALLE\nS\n*NODE PRINT,NSET=ALLN\nU,RF\n*END STEP\n")
            else:
                wave_speed = sqrt(young_modulus / mass_density)
                root = self.xyz[np.searchsorted(self.node_tags, supports)].mean(axis=0)
                span = float(np.linalg.norm(self.xyz - root, axis=1).max())
                # Estimate the first bending period from the supported span. For solids,
                # an equal-volume circular section gives I/A = A/(4*pi).
                if shells:
                    gyration = shell_thickness_mm / sqrt(12.0)
                elif self.mesh_volume and self.mesh_volume > 0:
                    gyration = sqrt(self.mesh_volume / (4 * pi * span))
                else:
                    gyration = span / sqrt(12.0)
                bending_period = 2 * pi * span**2 / (1.875104**2 * wave_speed * gyration)
                period = max(4 * span / wave_speed, bending_period)
                if ramp_time_s is None:
                    ramp_time_s = 5 * period
                    if shells:
                        radius = np.linalg.norm(self.xyz - self.xyz.mean(axis=0), axis=1).max()
                        ramp_time_s = max(ramp_time_s, 800 * radius / wave_speed)
                if not isfinite(ramp_time_s) or ramp_time_s <= 0:
                    raise PrepError("invalid_value", "The load ramp time must be finite and positive.")
                hold = ramp_time_s if hold_time_s is None else hold_time_s
                if not isfinite(hold) or hold <= 0:
                    raise PrepError("invalid_value", "The settling time must be finite and positive.")
                self._rad_analysis(
                    f,
                    stage,
                    supports,
                    forces,
                    young_modulus,
                    poisson_ratio,
                    mass_density,
                    shell_thickness_mm,
                    ramp_time_s,
                    hold,
                    period,
                )
        return Path(output_dir) / filename

    def _rad_analysis(self, f, stage, supports, forces, young, poisson, density, thickness, ramp, hold, period):
        units = f"{'Mg':>20}{'mm':>20}{'s':>20}\n"
        f.write("#RADIOSS STARTER\n/BEGIN\nmodel\n      2024\n" + units * 2)
        f.write(rad.material_block(1, "Elastic material", density, young, poisson))
        for part in sorted({b.part for b in self.blocks}):
            kinds = {b.kind for b in self.blocks if b.part == part}
            if kinds <= _SHELL:
                prop = rad.shell_block(part, "Shell section", thickness)
            elif kinds in ({5}, {17}):
                # HEPH uses physical hourglass stabilization for the linear brick.
                form = 24 if kinds == {5} else 16
                strain = 1 if form == 24 else 4
                prop = (
                    f"/PROP/SOLID/{part}\nElastic brick\n"
                    + "".join(f"{i:10d}" for i in (form, strain, 0, 0, 0, 0, 1000, 1))
                    + rad.real(0)
                    + "\n"
                    + "".join(map(rad.real, (1.1, 0.05, 0.1, 0, 0)))
                    + "\n"
                    + rad.real(0) * 5
                    + "\n"
                )
            elif kinds <= {4, 5, 11}:
                prop = rad.solid_block(
                    part, "Solid section", element_family="tetra10" if 11 in kinds else "tetra4"
                )
            else:
                raise PrepError(
                    "solver_element_unsupported", f"Incompatible OpenCourant property for part {part}."
                )
            f.write(prop + f"/PART/{part}\nPart {part}\n{part:10d}{1:10d}{0:10d}\n")
        self._rad_mesh(f)
        f.write(rad.member_block("GRNOD/NODE", 1, "Fixed nodes", supports))
        f.write(rad.boundary_block(1, "Fixed translations", 1, [True] * 3, [False] * 3))
        # A smooth load ramp followed by a constant-load hold. Equilibrium is measured from solver fields.
        end = ramp + hold
        knots = [(ramp * x, x * x * x * (10 + x * (-15 + 6 * x))) for x in np.linspace(0.0, 1.0, 65)]
        f.write(rad.curve_block(1, "Quasi-static loading", [*knots, (end, 1.0)]))
        load_id = 0
        for group, (n, vector) in enumerate(sorted(forces.items()), 2):
            f.write(rad.member_block("GRNOD/NODE", group, f"Load node {n}", (int(n),)))
            for axis, value in zip("XYZ", vector, strict=True):
                if value:
                    load_id += 1
                    f.write(rad.load_block(load_id, "Nodal force", group, 1, axis, value))
        self._rad_ties(f, len(forces) + 2)
        if thickness is None:
            # Apply mass-proportional damping only after the applied load is constant.
            # C/M = 2*zeta*omega for the estimated first bending mode.
            group = len(forces) + len(self.ties) + 2
            f.write(rad.member_block("GRNOD/NODE", group, "Settling nodes", map(int, self.node_tags)))
            alpha = 2 * 0.7 * (2 * pi / period)
            f.write(
                "/DAMP/1\nConstant-load settling\n"
                + rad.real(alpha) + rad.real(0) + f"{group:10d}{0:10d}"
                + rad.real(ramp) + rad.real(end) + "\n"
            )
        f.write("/END\n")
        fields = (
            "/ANIM/SHELL/TENS/STRESS/MEMB"
            if thickness is not None and self.blocks[0].kind in _SHELL
            else "/ANIM/BRICK/TENS/STRESS"
        )
        relaxation = "/ADYREL\n" if thickness is not None else ""
        (stage / "model_0001.rad").write_text(
            f"/RUN/model/1\n{end:.14g}\n{relaxation}/PRINT/-10\n/ANIM/DT\n0 {end / 10:.14g}\n"
            f"/ANIM/VECT/DISP\n/ANIM/VECT/FEXT\n/ANIM/VECT/FREAC\n{fields}\n"
            f"/TFILE/4\n{end / 200:.14g}\n/END\n",
            encoding="ascii",
        )

    def _rad_ties(self, f, first_group):
        if not self.ties:
            return
        quads_needed = {e for tie in self.ties for e, _ in tie.master_element_sides}
        masters = {}
        for block in self.blocks:
            if block.kind == 5:
                selected = np.isin(block.tags, list(quads_needed))
                masters.update(zip(block.tags[selected], block.nodes[selected], strict=True))
        for i, tie in enumerate(self.ties, 1):
            g = first_group + i - 1
            f.write(rad.member_block("GRNOD/NODE", g, "Secondary interface nodes", tie.slave_node_tags))
            f.write(f"/SURF/SEG/{i}\nMain interface facets\n")
            for j, (e, side) in enumerate(tie.master_element_sides, 1):
                if e not in masters or not 1 <= side <= 6:
                    raise PrepError("solver_element_unsupported", "TYPE2 requires a linear brick main facet.")
                f.write(f"{j:10d}" + "".join(f"{masters[e][k]:10d}" for k in _HEX_FACES[side - 1]) + "\n")
            f.write(f"/INTER/TYPE2/{i}\nTied interface\n{g:10d}{i:10d}{0:10d}{1:10d}\n")
