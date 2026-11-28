"""Tetrahedralize a closed linear PLC while preserving every source facet."""

from collections import defaultdict
from functools import lru_cache
from itertools import product
from uuid import uuid4

import numpy as np

from .quality_audit import point_indices, point_table, quality_error


def _validate_skin(tets, triangles):
    faces = np.concatenate([tets[:, indices] for indices in ((0,2,1),(0,1,3),(1,2,3),(2,0,3))])
    canonical = np.sort(faces, axis=1)
    _, first, counts = np.unique(canonical, axis=0, return_index=True, return_counts=True)
    if np.any(counts > 2):
        raise quality_error("Nonmanifold tetrahedral cavity fill")
    ordered = np.take_along_axis(faces, (np.argmin(faces, axis=1)[:, None]+np.arange(3)) % 3, axis=1)
    winding = np.where(ordered[:, 1] < ordered[:, 2], 1, -1)
    source = np.take_along_axis(triangles, (np.argmin(triangles, axis=1)[:, None]+np.arange(3)) % 3, axis=1)
    # Adjacent cells have opposite boundary orientation on every interior face.
    keys = np.lexsort((canonical[:,2], canonical[:,1], canonical[:,0]))
    starts = np.r_[0, np.cumsum(counts)[:-1]]
    sums = np.add.reduceat(winding[keys], starts)
    if np.any(sums[counts == 2] != 0):
        raise quality_error("Inconsistent winding inside tetrahedral cavity")
    external = ordered[first[counts == 1]]
    exterior_order = np.lexsort((external[:,2], external[:,1], external[:,0]))
    source_order = np.lexsort((source[:,2], source[:,1], source[:,0]))
    if not np.array_equal(external[exterior_order], source[source_order]):
        raise quality_error("Cavity tetrahedra changed constrained facets or their winding")


def _cavity_size(xyz, triangles, target):
    """Extend the shortest incident wall edge into the cavity at 1:5 slope."""
    if not np.isfinite(target) or target <= 0:
        raise quality_error("Invalid target size for the constrained cavity")
    local = np.full(len(xyz), np.inf)
    for k in range(3):
        a, b = triangles[:, k], triangles[:, (k + 1) % 3]
        length = np.linalg.norm(xyz[a] - xyz[b], axis=1)
        np.minimum.at(local, a, length)
        np.minimum.at(local, b, length)
    sites = np.flatnonzero(local < target)
    if not len(sites):
        return target, None
    if local[sites].min() <= 0:
        raise quality_error("Invalid size on the constrained cavity surface")

    # Outside this radius the target size is already smaller than each
    # distance cone. Bins only accelerate the exact Euclidean minimum.
    reach = 5 * target
    origin = xyz[sites].min(axis=0)
    bins = defaultdict(list)
    for node, cell in zip(sites, np.floor((xyz[sites] - origin) / reach).astype(np.int64), strict=True):
        bins[tuple(cell)].append(node)
    neighbors = tuple(product((-1, 0, 1), repeat=3))

    @lru_cache(maxsize=2048)
    def nearby(i, j, k):
        found = [node for a, b, c in neighbors for node in bins.get((i + a, j + b, k + c), ())]
        return np.asarray(found, dtype=np.intp)

    def size(dim, tag, x, y, z, lc):
        point = np.array((x, y, z))
        ids = nearby(*np.floor((point - origin) / reach).astype(np.int64))
        delta = xyz[ids] - point
        radius = np.sqrt(np.einsum("ij,ij->i", delta, delta))
        return float((local[ids] + radius / 5).min(initial=target))

    return float(local[sites].min()), size


def fill_plc(gmsh, xyz, triangles):
    """Return points, tets with the first len(xyz) nodes fixed at their PLC vertices."""
    from . import kernel_bridge

    model = gmsh.model
    parent = model.getCurrent()
    minimum = gmsh.option.getNumber("Mesh.MeshSizeMin")
    lower, sizing = _cavity_size(xyz, triangles, gmsh.option.getNumber("Mesh.MeshSizeMax"))
    model.add(uuid4().hex)
    previous = gmsh.option.getNumber("Mesh.MeshOnlyEmpty")
    algorithm = gmsh.option.getNumber("Mesh.Algorithm3D")
    try:
        facet = model.addDiscreteEntity(2)
        model.mesh.addNodes(2, facet, np.arange(1, len(xyz)+1), xyz.ravel())
        model.mesh.addElementsByType(facet, 2, [], (triangles+1).ravel())
        shell = model.geo.addSurfaceLoop([facet])
        region = model.geo.addVolume([shell])
        model.geo.synchronize()
        gmsh.option.setNumber("Mesh.MeshOnlyEmpty", 1)
        gmsh.option.setNumber("Mesh.Algorithm3D", 10)
        if sizing is not None:
            gmsh.option.setNumber("Mesh.MeshSizeMin", min(minimum, lower))
            # The Python SDK keeps its last callable globally. Capture the
            # local binding so the geometric data can be released on exit.
            model.mesh.setSizeCallback(lambda *args: sizing(*args))
        model.mesh.generate(3)
        tags, points = point_table(gmsh)
        kinds, _, cells = model.mesh.getElements(3, region)
        if list(kinds) != [4] or not np.array_equal(tags[:len(xyz)], np.arange(1, len(xyz)+1)):
            raise quality_error("Constrained fill lost PLC vertices or tetrahedra")
        if not np.array_equal(points[:len(xyz)], xyz):
            raise quality_error("Constrained fill displaced its boundary")
        tet = point_indices(tags, cells[0].reshape(-1, 4))
    finally:
        if sizing is not None:
            model.mesh.removeSizeCallback()
            sizing = None
        model.remove()
        model.setCurrent(parent)
        gmsh.option.setNumber("Mesh.MeshOnlyEmpty", previous)
        gmsh.option.setNumber("Mesh.MeshSizeMin", minimum)
        gmsh.option.setNumber("Mesh.Algorithm3D", algorithm)
    fixed = np.arange(len(points)) < len(xyz)
    points, tet = kernel_bridge.tet_opt(points, tet, fixed)
    if not np.array_equal(points[:len(xyz)], xyz):
        raise quality_error("Tetrahedron optimization displaced its constrained surface")
    _validate_skin(tet, triangles)
    return points, tet
