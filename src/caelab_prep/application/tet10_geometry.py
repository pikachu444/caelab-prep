"""A sufficient, exact positivity test for the straight-edge Tet10 profile.

The Jacobian is affine in barycentric coordinates. A strict matrix-norm
perturbation bound relative to the corner tetrahedron certifies positive
determinant throughout the reference element; failure is not proof of inversion.
Parent shape quality and collisions between different elements remain separate.
"""
from caelab_mesher.adapters.tet10_geometry import (
    GMSH_EDGES, NATIVE_EDGES, certify_straight_tet10, native_tet10_nodes,
)


def assess_straight_tet10(points, *, ordering="gmsh"):
    """The prepared Tet10 profile: corner J>=.5, edge AR<=4 and straight validity."""
    from .surface_tet import tetra_metrics
    metrics = tetra_metrics(points[:4])
    certificate = certify_straight_tet10(points, ordering=ordering)
    problem = metrics["problem"]
    if not problem and not certificate["certified_positive"]:
        problem = "positivity_not_certified"
    if not problem and not certificate["midpoint_within_ulp_budget"]:
        problem = "nonstraight_tet10"
    if not problem and (metrics["corner_scaled_jacobian"] < .5 or metrics["edge_aspect_ratio"] > 4):
        problem = "below_straight_tet10_quality"
    return {**metrics, "problem": problem, "certificate": certificate}
