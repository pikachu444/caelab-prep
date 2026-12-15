"""Use the same analytic probe policies for CAD generation and evidence review."""

from caelab_mesher.adapters.gmsh_geometry import (
    BLEND_PROBE_POLICY, CONICAL_PROBE_POLICY, analytic_signed_residual, analytic_unit_normal,
    conical_blend_shape, cylinder_probe_shape, cylindrical_blend_shape,
    plan_analytic_material_probe, plan_cylinder_material_probe,
)
