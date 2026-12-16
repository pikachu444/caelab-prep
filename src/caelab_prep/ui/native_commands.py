"""One classification of native actions for menus and presentation adapters."""


def command_groups(host):
    model = host.modeling.actions
    return {
        "Document": (host.open_rad_action, host.open_project_action, host.save_action, host.export_action),
        "History": (host.undo_action, host.redo_action),
        "Material": (host.edit_properties_action, model["material.create"], model["material.law2.create"]),
        "Section": (model["section.create"], model["solid_section.create"]),
        "Object": (model["object.edit"], model["object.copy"], model["object.delete"]),
        "Assignment": (model["part.assign"],),
        "Selection": tuple(model[key + ".create"] for key in
                           ("group", "element_group", "surface", "coordinate_system")),
        "Curve": (model["curve.create"],),
        "Conditions": tuple(model[key + ".create"] for key in
                            ("constraint", "load", "velocity", "contact")) + (host.mesh_workflow.cases_action,),
    }


def ribbon_modes(host):
    """Return the 8-mode engineering ribbon definition reusing existing QActions."""
    model = host.modeling.actions
    return (
        ("home", "Home · File", "홈·파일", (
            host.mesh_workflow.new_action, host.open_rad_action, host.open_project_action,
            host.source_models_action, host.save_action, host.save_as_action,
            host.undo_action, host.redo_action,
        )),
        ("geometry", "Geometry · Inspect", "형상·검토", (
            host.mesh_workflow.features_action, host.fit_action, host.iso_action,
            host.edges_action, host.hide_selected_action, host.isolate_action, host.show_all_action,
        )),
        ("mesh_create", "Mesh Generate", "메시 생성", (
            host.mesh_workflow.general_mesh_action, host.mesh_controls_action,
            host.mesh_workflow.mesh_action, host.mesh_workflow.structured_mesh_action,
            host.mesh_import.action,
        )),
        ("mesh_edit", "Mesh Edit", "메시 편집", (
            host.node_move_action, host.node_merge_action, host.shell_normal_action,
            host.edge_split_action, host.element_deletion_action,
            host.part_reassignment_action, host.prepared_mesh_action,
        )),
        ("quality", "Quality · Repair", "품질·수정", (
            host.quality_repair_action, host.mesh_workflow.features_action,
            host.node_merge_action, host.shell_normal_action,
            host.edge_split_action, host.element_deletion_action, host.reload_properties_action,
        )),
        ("material", "Material · Section", "재료·단면", (
            model["material.create"], model["material.law2.create"],
            model["section.create"], model["solid_section.create"],
            model["part.assign"], host.edit_properties_action,
        )),
        ("conditions", "BC · Load · Contact", "경계·하중·접촉", (
            model["group.create"], model["element_group.create"], model["surface.create"],
            model["coordinate_system.create"], model["curve.create"],
            model["constraint.create"], model["load.create"], model["velocity.create"], model["contact.create"],
        )),
        ("export", "Export · Verify", "내보내기·검증", (
            host.export_action, host.mesh_workflow.export_action,
            host.mesh_workflow.export_calculix_action, host.mesh_workflow.cases_action,
        )),
    )


def menu_sections(host):
    """Reuse the registered QAction instances, including their enablement/keys."""
    groups = command_groups(host)
    return (
        ("&File", ((host.mesh_workflow.new_action, host.open_rad_action, host.open_project_action),
                   (host.source_models_action,),
                   (host.save_action, host.save_as_action, host.export_action,
                    host.mesh_workflow.export_action, host.mesh_workflow.export_calculix_action),
                   (host.close_action,))),
        ("&Edit", (groups["History"], (host.reload_properties_action,))),
        ("&Model", (groups["Material"], groups["Section"], groups["Selection"],
                    groups["Object"], groups["Assignment"])),
        ("&Mesh", ((host.mesh_import.action, host.mesh_workflow.general_mesh_action,
                    host.mesh_controls_action, host.mesh_workflow.mesh_action,
                    host.mesh_workflow.structured_mesh_action, host.mesh_workflow.features_action),
                   (host.quality_repair_action, host.node_move_action, host.node_merge_action,
                    host.shell_normal_action, host.element_deletion_action,
                    host.edge_split_action, host.part_reassignment_action, host.prepared_mesh_action))),
        ("&Conditions", (groups["Curve"], groups["Conditions"])),
        ("&View", ((host.fit_action, host.fit_selected_action, host.iso_action,
                    *host.standard_view_actions, host.edges_action),
                   (host.hide_selected_action, host.isolate_action, host.show_all_action))),
    )
