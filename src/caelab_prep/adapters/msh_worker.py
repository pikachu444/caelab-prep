"""Strict, CAD-independent preflight plus the shared Gmsh SDK MSH reader.

Format source: https://gmsh.info/doc/texinfo/#MSH-file-format and its legacy
version-2 section. Source preflight prevents duplicate IDs and extra sections
from disappearing through SDK normalization. Valid inputs are SDK-read and
compared against their complete source inventory before SDK values are returned.
The caller owns units, physical-group interpretation and document adoption.
"""
from __future__ import annotations

import json
import sys

from caelab_mesher.adapters import msh_worker as msh
from caelab_mesher.adapters.msh_worker import ELEMENT_TYPES, MshFormatError


def _check_source_profile(sections, version):
    # Partition tags and parametric coordinates would disappear from the
    # neutral reader's result. Reject them before adopting its projection.
    if version == "2.2":
        elements = msh._Section("Elements", sections["Elements"])
        for _ in range(int(elements.take())):
            _, typ, count = map(int, elements.take(3))
            if not 0 <= count <= 2:
                raise MshFormatError("Partitioned or additional MSH 2.2 element tags are unsupported")
            if typ not in ELEMENT_TYPES:
                raise MshFormatError(f"Unsupported element type {typ}")
            if any(int(tag) < 0 for tag in elements.take(count)):
                raise MshFormatError("Invalid physical or elementary tag")
            elements.take(ELEMENT_TYPES[typ][3])
    else:
        nodes = msh._Section("Nodes", sections["Nodes"])
        blocks, _, _, _ = nodes.take(4)
        for _ in range(int(blocks)):
            _, tag, parametric, count = map(int, nodes.take(4))
            if tag < 1 or parametric or count < 0:
                raise MshFormatError("Invalid node entity or unsupported parametric node coordinates")
            nodes.take(4 * count)


def read_msh(path):
    """Use the mesher reader, preserving Prep's strict source inventory."""
    sections = {}
    for name, lines in msh._sections(path):
        if name not in {"MeshFormat", "PhysicalNames", "Entities", "Nodes", "Elements", "Comments"}:
            raise MshFormatError(f"Unsupported MSH section ${name}; no data was imported")
        if name in sections and name != "Comments":
            raise MshFormatError(f"Duplicate MSH section ${name}")
        sections[name] = lines
    if not {"MeshFormat", "Nodes", "Elements"} <= sections.keys():
        raise MshFormatError("MSH requires MeshFormat, Nodes and Elements sections")
    version = msh._mesh_format(msh._Section("MeshFormat", sections["MeshFormat"]))
    _check_source_profile(sections, version)
    # Use the same captured sections for parsing and admission.
    entities = []
    nodes = msh._Section("Nodes", sections["Nodes"])
    elements = msh._Section("Elements", sections["Elements"])
    if version == "2.2":
        if "Entities" in sections:
            raise MshFormatError("Entities is supported only in MSH 4.1")
        points, _ = msh._nodes_v2(nodes)
        owners = {}
        blocks = msh._elements_v2(elements)
    else:
        if "Entities" in sections:
            entities = msh._entities(msh._Section("Entities", sections["Entities"]))
        physical = {(e["dimension"], e["tag"]): e["physical_tags"] for e in entities}
        for (_, tag), memberships in physical.items():
            if tag < 1 or len(set(memberships)) != len(memberships):
                raise MshFormatError("Invalid entity or duplicate physical group membership")
        for entity in entities:
            if any((entity["dimension"] - 1, abs(tag)) not in physical for tag in entity["boundary_tags"]):
                raise MshFormatError("Entity boundary references an absent lower-dimensional entity")
        points, owners = msh._nodes(nodes)
        blocks = msh._elements(elements, physical)
        if "Entities" in sections and any(tuple(owner) not in physical for owner in owners.values()):
            raise MshFormatError("Node block references an absent entity")
        if any(b["entity_tag"] < 1 or "Entities" in sections and
               (b["dimension"], b["entity_tag"]) not in physical for b in blocks):
            raise MshFormatError("Element block references an invalid or absent entity")

    valid_nodes = set(points["ids"])
    if not valid_nodes or not any(block["ids"] for block in blocks):
        raise MshFormatError("MSH requires nodes and elements")
    for block in blocks:
        block["physical_tags"].sort()
        width = ELEMENT_TYPES[block["element_type"]][3]
        block["nodes_per_element"] = width
        if block["element_type"] == 15:
            block["order"] = 0  # Gmsh SDK reports a point as order zero.
        if any(len(set(row)) != width or not valid_nodes.issuperset(row) for row in block["connectivity"]):
            raise MshFormatError("Invalid connectivity or missing node in element")

    names = msh._physical_names(sections["PhysicalNames"]) if "PhysicalNames" in sections else []
    groups = {(item["dimension"], item["tag"]): item["name"] for item in names}
    for record in [*entities, *blocks]:
        for tag in record["physical_tags"]:
            dim = record["dimension"]
            groups.setdefault((dim, tag), f"Physical {dim}:{tag}")
    if any(dim > 3 or tag < 1 for dim, tag in groups):
        raise MshFormatError("Invalid physical group")
    return {"format_version": version, "nodes": points, "node_entities": owners,
            "entities": entities, "blocks": [block for block in blocks if block["ids"]],
            "physical_groups": [{"dimension": dim, "tag": tag, "name": name}
                                for (dim, tag), name in sorted(groups.items())]}


def inspect_msh(path):
    """Reuse the CAD candidate's SDK reader without fabricating CAD provenance.

    Element/node IDs are compared to the captured file, never to pre-write SDK
    memory (Gmsh writers may renumber). Per-element MSH 2.2 physical tags and
    MSH 4.1 node classification remain explicit source metadata.
    """
    source = read_msh(path)
    try:
        from ..application.mesh_candidates import _inspect_msh
        sdk = _inspect_msh(path)
    except (ImportError, OSError) as error:
        raise ValueError("Standalone MSH inspection requires the Gmsh 4.15.2 SDK: install caelab-prep[cad] and its native libraries.") from error
    expected_nodes = dict(zip(source["nodes"]["ids"], source["nodes"]["coordinates"]))
    actual_nodes = dict(zip(sdk["nodes"]["ids"], sdk["nodes"]["coordinates"]))
    if (len(actual_nodes) != len(sdk["nodes"]["ids"]) or expected_nodes != actual_nodes):
        raise ValueError("Gmsh SDK node inventory differs from the captured MSH; no data was imported")

    def cell_map(blocks, entity_key):
        result = {}
        for block in blocks:
            for identifier, connectivity in zip(block["ids"], block["connectivity"]):
                if identifier in result:
                    raise ValueError("Gmsh SDK returned duplicate element IDs")
                result[identifier] = (block["dimension"], block[entity_key], block["element_type"],
                    block["order"], block["nodes_per_element"], tuple(connectivity))
        return result

    expected_cells = cell_map(source["blocks"], "entity_tag")
    actual_cells = cell_map(sdk["element_blocks"], "backend_tag")
    if expected_cells != actual_cells:
        raise ValueError("Gmsh SDK element inventory differs from the captured MSH; no data was imported")
    expected_groups = {(group["dimension"], group["tag"]): (group["name"], set())
                       for group in source["physical_groups"]}
    for record in [*source["entities"], *source["blocks"]]:
        entity = record.get("tag", record.get("entity_tag"))
        for tag in record["physical_tags"]:
            expected_groups[(record["dimension"], tag)][1].add(entity)
    actual_groups = {(group["dimension"], group["tag"]):
        (group["name"] or f"Physical {group['dimension']}:{group['tag']}", set(group["entities"]))
        for group in sdk["physical_groups"]}
    # A declared empty physical name has no SDK entity. Preserve that declaration
    # so admission reports the missing members explicitly, rather than dropping it.
    populated = {key: value for key, value in expected_groups.items() if value[1]}
    if actual_groups != populated:
        raise ValueError("Gmsh SDK physical-group inventory differs from the captured MSH; no data was imported")
    # Return SDK numerical data in stable source order. Source-owned group tags
    # avoid turning overlapping physical groups into duplicated physical cells.
    source["nodes"] = {"ids": list(expected_nodes), "coordinates": [actual_nodes[key] for key in expected_nodes]}
    sdk_cells = {identifier: (block, connectivity) for block in sdk["element_blocks"]
                 for identifier, connectivity in zip(block["ids"], block["connectivity"])}
    for block in source["blocks"]:
        sdk_block = sdk_cells[block["ids"][0]][0]
        block["element_name"] = sdk_block["element_name"]
        block["connectivity"] = [list(sdk_cells[key][1]) for key in block["ids"]]
    return source


if __name__ == "__main__":
    try:
        result = {"ok": True, "mesh": inspect_msh(sys.argv[1])}
    except Exception as exc:
        result = {"ok": False, "error": str(exc)}
    print(json.dumps(result, allow_nan=False))
    raise SystemExit(0 if result["ok"] else 1)
