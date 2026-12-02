"""Preserve the normal sag of a quadratic trim edge on each incident CAD face."""

import numpy as np

from .quality_audit import quality_error


def _place_on_trim(model, curve, node, middle, chord, length, vectors):
    t = model.getParametrization(1, curve, middle)[0]
    speed = np.linalg.norm(model.getDerivative(1, curve, [t]))
    if speed <= 0 or not np.isfinite(speed):
        raise quality_error("Undefined trim tangent at quadratic midside", curve=curve, node=node)
    # Stay in the middle of the same element and on its bounded curve.
    shifts = np.array([.002, .005, .01, .02, .04, .08, .125])
    trial = t + length / speed * np.r_[shifts, -shifts]
    lo, hi = model.getParametrizationBounds(1, curve)
    trial = trial[(trial >= lo[0]) & (trial <= hi[0])]
    if len(trial):
        points = model.getValue(1, curve, trial).reshape(-1, 3)
        displacement = points - middle
        retained = (points - chord) @ vectors.T
        squared = (vectors * vectors).sum(-1)
        valid = (retained >= .5 * squared).all(1)
        valid &= np.linalg.norm(displacement, axis=1) <= length / 8
        if np.any(valid):
            choices = np.flatnonzero(valid)
            i = choices[np.argmin(np.linalg.norm(displacement[choices], axis=1))]
            model.mesh.setNode(node, points[i], [trial[i]])
            return
    raise quality_error("Cannot retain incident-face sag on quadratic trim", curve=curve, node=node)


def project_trim_midsides(gmsh):
    model = gmsh.model
    mesh = model.mesh
    for _, curve in model.occ.getEntities(1):
        if model.getType(1, curve) == "Line":
            continue
        _, nodes = mesh.getElementsByType(8, curve)
        if not len(nodes):
            continue
        nodes = nodes.reshape(-1, 3)
        ids, xyz, _ = mesh.getNodes(1, curve, includeBoundary=True, returnParametricCoord=False)
        order = np.argsort(ids)
        rows = xyz.reshape(-1, 3)[order[np.searchsorted(ids[order], nodes)]]
        chord = rows[:, :2].mean(1)
        length = np.linalg.norm(rows[:, 1] - rows[:, 0], axis=1)
        supports = [(1, curve), *((2, int(s)) for s in model.getAdjacencies(1, curve)[0])]
        vectors = np.stack([model.getClosestPoint(dim, tag, chord.ravel())[0].reshape(-1, 3) - chord
                            for dim, tag in supports], axis=1)
        squared = (vectors * vectors).sum(-1)
        resolved = squared > (4 * np.maximum(2e-6, 1e-6 * length))[:, None] ** 2
        displacement = rows[:, 2] - chord
        retained = (displacement[:, None, :] * vectors).sum(-1)
        for row in np.flatnonzero((resolved & (retained < .5 * squared)).any(1)):
            _place_on_trim(model, curve, int(nodes[row, 2]), rows[row, 2], chord[row],
                           length[row], vectors[row, resolved[row]])
