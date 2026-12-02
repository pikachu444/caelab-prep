"""Open periodic parameter charts with exact OCC curves before full-quad meshing."""

from collections import Counter
from dataclasses import replace
from math import ceil
from uuid import uuid4

import numpy as np

from ...cae_core.errors import PrepError
from .quality_audit import quality_error
from .interfaces import SeedConstraints


def _divisions(value):
    # STEP reserialization perturbs integral length/spacing and turn ratios.
    return ceil(value - 1e-8 * max(1., abs(value)))


def seed_charts(gmsh, h, *, triangular_caps=False):
    """Share even rim divisions and map bounded four-sided charts by Coons interpolation."""
    from .cusp_seeds import fit_cusp_seeds

    model = gmsh.model
    edges = {tag: set(map(int, model.getAdjacencies(1,tag)[1])) for _,tag in model.getEntities(1)}
    divisions = SeedConstraints()
    use_trim_charts = _use_trim_charts(model)
    # Shared short steps constrain their adjoining faces even on a solid
    # having no periodic CAD supports.
    profiles = _trim_size_profiles(model, h)
    cusp_edges = fit_cusp_seeds(model, h, profiles) if use_trim_charts else set()
    structured = set()
    for tag in edges:
        length = model.occ.getMass(1,tag)
        if length == 0:
            divisions.add(tag, 2, even=True)
            continue
        lo, hi = model.getParametrizationBounds(1, tag)
        probes = np.linspace(lo[0], hi[0], 9)[1:-1]
        curvature = np.asarray(model.getCurvature(1,tag,probes))
        if not np.isfinite(curvature).all():
            raise quality_error("CAD edge has singular curvature", curve=tag)
        turn = length * np.mean(np.abs(curvature))
        density = profiles[tag][1][-1] if tag in profiles else 0.
        count = max(2, _divisions(density))
        if tag not in cusp_edges:
            count = max(count, _divisions(length / h), _divisions(turn / np.deg2rad(15)))
        divisions.add(tag, count, even=True)
    for _, face in model.getEntities(2):
        _, loops = model.occ.getCurveLoops(face)
        if len(loops) != 1 or len(loops[0]) != 4:
            continue
        ring = list(map(int, loops[0]))
        if len(set(ring)) != 4 or len(set.union(*(edges[e] for e in ring))) != 4:
            continue
        opposing = [(a,b) for i,a in enumerate(ring) for b in ring[i+1:] if edges[a].isdisjoint(edges[b])]
        if len(opposing) != 2:
            continue
        for a,b in opposing:
            if a not in cusp_edges and b not in cusp_edges:
                divisions.equal(a,b)
        if cusp_edges.isdisjoint(ring):
            model.mesh.setTransfiniteSurface(face)
            structured.add(face)
        model.mesh.setRecombine(2,face)
    for edge, cells in divisions.solve().items():
        model.mesh.setTransfiniteCurve(edge, cells+1)
    free_faces = [face for _, face in model.getEntities(2)
                  if use_trim_charts or face not in structured]
    if profiles or free_faces:
        model.mesh.generate(1)
        protected = []
        for edge,(parameter,density) in profiles.items():
            ids,_,values = model.mesh.getNodes(1,edge)
            if not len(ids):
                continue
            ids = ids[np.argsort(values)]
            if edge in cusp_edges:
                # Cap fitting can slide ordinary shared nodes on their curve.
                # Preserve the first and last bounded chords at a cusp.
                protected.extend([ids[0], ids[-1]])
            positions = np.linspace(0,density[-1],len(ids)+2)[1:-1]
            u = np.interp(positions,density,parameter)
            coords = model.getValue(1,edge,u).reshape(-1,3)
            for n,param,point in zip(ids,u,coords,strict=True):
                model.mesh.setNode(int(n),point,[param])
        for face in free_faces:
            _mesh_trim_chart(gmsh, face, h, triangular_caps=triangular_caps)
        gmsh.option.setNumber("Mesh.MeshOnlyEmpty", 1)
        return tuple(protected)
    return ()


def _periodic_curves(model, surface):
    edges = [abs(e) for _, e in model.getBoundary([(2,surface)], combined=False, oriented=True)]
    return [edge for edge, count in Counter(edges).items() if count == 2]


def _use_trim_charts(model):
    """Map periodic curved solids in their original STEP parameter charts."""
    if not model.getEntities(3):
        return False
    return any(_periodic_curves(model, f) for _, f in model.getEntities(2))


def _trim_size_profiles(model, h):
    """Resolve physical ligaments between nonincident trim curves of each face."""
    samples = {}
    for _,face in model.getEntities(2):
        loops = model.occ.getCurveLoops(face)[1]
        if not len(loops):
            continue
        edges = np.unique(np.concatenate(loops))
        ends = {edge: set(model.getAdjacencies(1,int(edge))[1]) for edge in edges}
        for edge in edges:
            if edge in samples:
                continue
            length = model.occ.getMass(1,int(edge))
            lo,hi = model.getParametrizationBounds(1,int(edge))
            count = max(33,_divisions(16*length/h)+1)
            t = np.linspace(lo[0],hi[0],count)
            xyz = model.getValue(1,int(edge),t).reshape(-1,3)
            samples[edge] = t,xyz,np.full(len(t),h,dtype=float)
        # A periodic face can contain both sides of a thin strip on one
        # wire separated by seam occurrences. Shared vertices are genuine
        # corners and do not bound the local clearance.
        for edge in edges:
            other = [samples[e][1] for e in edges if e != edge and ends[e].isdisjoint(ends[edge])]
            if not other:
                continue
            starts = np.concatenate([p[:-1] for p in other])
            vectors = np.concatenate([np.diff(p,axis=0) for p in other])
            squared = (vectors*vectors).sum(1)
            valid = squared > 0
            starts,vectors,squared = starts[valid],vectors[valid],squared[valid]
            if not len(starts):
                continue
            _,points,room = samples[edge]
            for offset in range(0,len(points),128):
                p = points[offset:offset+128,None,:] - starts
                ratio = np.clip((p*vectors).sum(2)/squared,0.,1.)
                distance = np.linalg.norm(p-ratio[:,:,None]*vectors,axis=2).min(1)
                room[offset:offset+len(p)] = np.minimum(room[offset:offset+len(p)],.8*distance)
    # Small shared trims on one skin also prescribe nodes on the adjoining
    # skin. Carry their length scale to its opposing trim before meshing
    # either chart, including curves on a different wire of the solid.
    for _,e in model.getEntities(1):
        length = model.occ.getMass(1,e)
        if length <= np.finfo(float).eps:
            continue
        if e not in samples:
            lo,hi = model.getParametrizationBounds(1,e)
            t = np.linspace(lo[0],hi[0],max(33,_divisions(16*length/h)+1))
            xyz = model.getValue(1,e,t).reshape(-1,3)
            samples[e] = t,xyz,np.full(len(t),h,dtype=float)
        t,xyz,room = samples[e]
        if np.linalg.norm(np.ptp(xyz,axis=0)) < 1e-10*max(1.,np.abs(xyz).max()):
            continue
        lengths = np.linalg.norm(np.diff(xyz,axis=0),axis=1)
        direction = np.diff(xyz,axis=0)/np.maximum(lengths[:,None],np.finfo(float).tiny)
        turn = np.arccos(np.clip((direction[:-1]*direction[1:]).sum(1),-1,1)).sum()
        count = max(2,_divisions(length/h),_divisions(turn/np.deg2rad(15)))
        room[:] = np.minimum(room,length/(count+(count%2)))
    sites = [(xyz[room<.9*h],room[room<.9*h]) for _,xyz,room in samples.values() if np.any(room<.9*h)]
    if sites:
        position = np.concatenate([p for p,_ in sites])
        sizes = np.concatenate([s for _,s in sites])
        for _,xyz,room in samples.values():
            for j in range(0,len(xyz),64):
                distance = np.linalg.norm(xyz[j:j+64,None]-position,axis=2)
                local = (sizes + .35 * distance).min(1)
                room[j:j+len(local)] = np.minimum(room[j:j+len(local)],local)
    result = {}
    for e,(t,xyz,room) in samples.items():
        if room.min() >= h:
            continue
        if room.min() <= 64*np.finfo(float).eps*max(1.,np.abs(xyz).max()):
            raise quality_error("Distinct trim wires touch within machine precision",curve=int(e))
        ds = np.linalg.norm(np.diff(xyz,axis=0),axis=1)
        for i,step in enumerate(ds):
            room[i+1] = min(room[i+1],room[i]+.35*step)
        for i in range(len(ds)-1,-1,-1):
            room[i] = min(room[i],room[i+1]+.35*ds[i])
        result[e] = t,np.r_[0.,np.cumsum(2*ds/(room[1:]+room[:-1]))]
    return result


def _cutting_plane(model, face, seam, radius):
    occ = model.occ
    lo, hi = model.getParametrizationBounds(1, seam)
    uv = (hi+lo)/2
    on_seam = np.asarray(model.getValue(1, seam, uv))
    along = np.asarray(model.getDerivative(1, seam, uv))
    along /= np.linalg.norm(along)
    lo, hi = model.getParametrizationBounds(2, face)
    opposite = np.asarray(model.getValue(2, face, (hi+lo)/2))
    across = opposite - on_seam
    across -= along * np.dot(along, across)
    norm = np.linalg.norm(across)
    if norm <= 1e-10 * radius:
        raise quality_error("Cannot resolve a transverse cut at CAD seam", surface=face)
    across /= norm
    p = [occ.addPoint(*(on_seam + radius*(i*along+j*across)))
         for i,j in ((-1,-1),(1,-1),(1,1),(-1,1))]
    wire = occ.addCurveLoop([occ.addLine(p[i-1], p[i]) for i in range(4)])
    return occ.addPlaneSurface([wire])


def _chart_cuts(model, face, seam, radius):
    """Intersect copies so the volume receives curves but no interior cut faces."""
    occ = model.occ
    copied = occ.copy([(2, face)])
    cutter = _cutting_plane(model, face, seam, radius)
    pieces, mapping = occ.fragment(copied, [(2,cutter)])
    occ.synchronize()
    faces = [t for d,t in mapping[0] if d == 2]
    occurrences = Counter(e for child in faces
                          for _,e in model.getBoundary([(2, child)], oriented=False))
    splitting = [(1,e) for e, count in occurrences.items() if count >= 2]
    cuts = occ.copy(splitting) if len(faces) > 1 and splitting else []
    occ.remove(pieces, recursive=True)
    occ.synchronize()
    if not cuts:
        raise quality_error("OCC could not open a periodic trimmed surface", surface=face)
    return cuts


def _signature(model, volume):
    occ = model.occ
    return occ.getMass(3, volume), np.array(occ.getCenterOfMass(3, volume))


def open_periodic_charts(gmsh, plan):
    """Keep existing part identity and full volume while introducing chart seams."""
    model = gmsh.model
    if _use_trim_charts(model):
        # A seam is visited twice by the boundary of a periodic chart. Keep
        # its signed pcurves so its two occurrences share physical node IDs.
        return plan
    occ = model.occ
    roots = [(3,int(v)) for v in plan.owner_by_volume]
    signatures = {v: _signature(model, v) for _,v in roots}
    bb = np.array(model.getBoundingBox(-1,-1))
    diagonal = np.linalg.norm(bb[3:]-bb[:3])
    cuts = []
    curved_support = False
    for _, face in model.getEntities(2):
        surface_type = model.getType(2, face)
        if surface_type == "Plane":
            continue
        curved_support = True
        seams = _periodic_curves(model, face)
        if seams:
            cuts.extend(_chart_cuts(model, face, seams[0], 2.*diagonal))
    if not curved_support:
        return plan
    if cuts:
        _, mapping = occ.fragment(roots, cuts)
        occ.synchronize()
        if any(len([1 for d,_ in row if d == 3]) != 1 for row in mapping[:len(roots)]):
            raise quality_error("Imprinting periodic chart curves changed solid multiplicity")
    current = model.getEntities(3)
    # Gmsh 4.15.2 checks the underlying support's periodic flag, including
    # bounded cylindrical patches. OCC converts each trimmed chart to its
    # equivalent rational patch before Algorithm 8/Blossom sees the surface.
    occ.convertToNURBS(current)
    occ.synchronize()
    after = {v:_signature(model, v) for _,v in model.getEntities(3)}
    remapped = {}
    for old, (mass, center) in signatures.items():
        matches = [v for v, (other, p) in after.items() if v not in remapped and
                   abs(other / mass - 1.) <= .005 and np.linalg.norm(center-p) < .001 * diagonal]
        if len(matches) != 1:
            raise quality_error("Cannot preserve part ownership after CAD chart conversion", volume=old)
        remapped[matches[0]] = plan.owner_by_volume[old]
    if set(after) != set(remapped):
        raise quality_error("CAD chart conversion left an unowned solid")
    return replace(plan, owner_by_volume=remapped, residual_volumes=tuple(sorted(remapped)))


def _trim_rows(model, face):
    """Return oriented, already seeded trim curves, with both seam occurrences."""
    boundary = [e for _,e in model.getBoundary([(2,face)],combined=False,oriented=True)]
    wires = model.occ.getCurveLoops(face)[1]
    rings = []
    offset = 0
    for wire in wires:
        signed = boundary[offset:offset+len(wire)]
        offset += len(wire)
        if Counter(map(abs,signed)) != Counter(wire):
            raise quality_error("Ambiguous periodic trimming wire", surface=face)
        ring = []
        for oriented in signed:
            edge = abs(oriented)
            if model.occ.getMass(1,edge) <= np.finfo(float).eps:
                continue  # a pole is a single CAD vertex
            ids, _, t = model.mesh.getNodes(1,edge,includeBoundary=True)
            ids, indices = np.unique(ids,return_index=True)
            if len(ids) == 1 and not len(model.mesh.getElementsByType(1,edge)[0]):
                lo,hi = model.getParametrizationBounds(1,edge)
                points = model.getValue(1,edge,np.linspace(lo[0],hi[0],9)).reshape(-1,3)
                if np.linalg.norm(np.ptp(points,axis=0)) <= 1e-10*max(1.,np.abs(points).max()):
                    continue  # collapsed parametric edge at a sphere pole
            t = t[indices]
            sort = np.argsort(t)
            ids,t = ids[sort],t[sort]
            ends = model.getAdjacencies(1,edge)[1]
            if len(ends) == 2 and ends[0] == ends[1]:
                ids = np.r_[ids,ids[0]]
                t = np.r_[t, model.getParametrizationBounds(1,edge)[1][0]]
            if len(ids) < 3 or len(ids)%2 == 0:
                raise quality_error("A chart trim needs an even number of segments", curve=edge)
            if oriented < 0:
                ids,t = ids[::-1],t[::-1]
            uv = model.reparametrizeOnSurface(1,edge,t,face).reshape(-1,2)
            ring.append((ids,uv))
        if not ring or any(a[0][-1] != b[0][0] for a,b in zip(ring,ring[1:]+ring[:1])):
            raise quality_error("Open periodic trimming wire", surface=face)
        rings.append(ring)
    return rings


def _prepare_chart(model, face, rings):
    """Map the trim to physical-length chart coordinates and supply its CAD inverse."""
    low, high = model.getParametrizationBounds(2,face)
    uv = np.concatenate([uv for ring in rings for _,uv in ring])
    scale = np.linalg.norm(np.ptp(model.getValue(2,face,uv.ravel()).reshape(-1,3),axis=0))
    if model.getType(2,face) == "Sphere":
        # A stereographic patch has a regular metric at the parametric pole.
        sites = np.array([low+(high-low)*[u,v] for u in (.15,.4,.8) for v in (.2,.5,.75)])
        p = model.getValue(2,face,sites.ravel()).reshape(-1,3)
        d = p[1:]-p[0]
        center = p[0] + np.linalg.lstsq(2*d,(d*d).sum(1),rcond=None)[0]
        radius = np.linalg.norm(p[0]-center)
        vectors = (p-center)/radius
        pole = np.mean(vectors,axis=0)
        pole /= np.linalg.norm(pole)
        basis1 = vectors[0] - (vectors[0]@pole)*pole
        basis1 /= np.linalg.norm(basis1)
        basis = np.stack((basis1,np.cross(pole,basis1)))
        projected = []
        for ring in rings:
            curves = []
            for ids, params in ring:
                q = (model.getValue(2,face,params.ravel()).reshape(-1,3)-center)/radius
                denom = 1 + q @ pole
                if np.any(denom < .05):
                    raise quality_error("Spherical trim exceeds stereographic chart",surface=face)
                curves.append((ids,2*radius*(q@basis.T)/denom[:,None]))
            projected.append(curves)

        def inverse(chart):
            q = chart/(2*radius)
            r2 = (q*q).sum(1)
            xyz = center + radius*(2*q@basis+(1-r2[:,None])*pole)/(1+r2[:,None])
            param = model.getParametrization(2,face,xyz.ravel()).reshape(-1,2)
            return xyz,param
        return projected,inverse

    periods = high-low
    periodic = []
    for axis in range(2):
        # A trimmed cylinder can cross the angular seam even when its bounds
        # cover only half a revolution. The support still repeats every 2π.
        if axis == 0 and model.getType(2,face) == "Cylinder":
            periods[axis] = 2*np.pi
            periodic.append(axis)
            continue
        a = low + np.array([.25,.5,.75])[:,None]*(high-low)
        b = a.copy()
        a[:,axis], b[:,axis] = low[axis],high[axis]
        q = model.getValue(2,face,a.ravel())-model.getValue(2,face,b.ravel())
        if np.max(np.abs(q)) < 1e-8*scale:
            periodic.append(axis)
    derivative = model.getDerivative(2,face,uv.ravel()).reshape(-1,2,3)
    metric = np.linalg.cholesky(np.einsum("nid,njd->ij",derivative,derivative)/len(uv))
    metric_inv = np.linalg.inv(metric)
    projected = []
    for ring in rings:
        curves = []
        last = None
        for ids, params in ring:
            params = params.copy()
            for axis in periodic:
                period = periods[axis]
                params[:,axis] = np.unwrap(params[:,axis],period=period)
                if last is not None:
                    params[:,axis] += round((last[axis]-params[0,axis])/period)*period
            last = params[-1]
            curves.append((ids,(params-low)@metric))
        if np.linalg.norm(curves[-1][1][-1]-curves[0][1][0]) > 1e-7*scale:
            raise quality_error("Trim winds around the parameter cylinder without a seam",surface=face)
        projected.append(curves)
    if periodic and len(projected) > 1:
        centers, areas = [], []
        for ring in projected:
            q = np.concatenate([p[:-1] for _,p in ring])
            centers.append((q.min(0)+q.max(0))*.5 @ metric_inv)
            areas.append(abs(q[:,0]@np.roll(q[:,1],1)-q[:,1]@np.roll(q[:,0],1)))
        outer = centers[int(np.argmax(areas))]
        for i,ring in enumerate(projected):
            offset = np.zeros(2)
            for axis in periodic:
                offset[axis] = round((outer[axis]-centers[i][axis])/periods[axis])*periods[axis]
            projected[i] = [(ids,xy + offset@metric) for ids,xy in ring]
    def inverse(chart):
        params = low + chart @ metric_inv
        for axis in periodic:
            params[:,axis] = low[axis]+np.mod(params[:,axis]-low[axis],periods[axis])
        return model.getValue(2,face,params.ravel()).reshape(-1,3),params
    return projected,inverse


def _mesh_trim_chart(gmsh, face, h, *, triangular_caps=False):
    """Run Algorithm 8 on the unwrapped trim with prescribed shared rim nodes."""
    from .trim_quality import fit_on_cad, fit_trim_band
    model = gmsh.model
    rings, inverse = _prepare_chart(model,face,_trim_rows(model,face))
    # Canonicalize local chart coordinates within the modelling tolerance
    # before Delaunay/Blossom resolves equal predicates. Source node IDs and
    # their original physical positions are retained on each shared trim.
    quantum = min(gmsh.option.getNumber("Geometry.Tolerance"), 1e-8*h)
    rings = [[(ids, np.rint(xy/quantum)*quantum) for ids, xy in ring] for ring in rings]
    parent = model.getCurrent()
    model.add("chart-" + uuid4().hex)
    try:
        geo = model.geo
        loops, curves, vertices = [], [], []
        for ring in rings:
            parts = [(ids[j:j+3],xy[j:j+3]) for ids,xy in ring for j in range(0,len(ids)-1,2)]
            xy = np.concatenate([p[:2] for _,p in parts])
            area = .5 * (xy[:,0]@np.roll(xy[:,1],-1)-xy[:,1]@np.roll(xy[:,0],-1))
            points = [geo.addPoint(*p[0],0) for _,p in parts]
            edges = []
            for j, (ids, q) in enumerate(parts):
                a,b = points[j],points[(j+1)%len(points)]
                control = 2*q[1]-(q[0]+q[2])/2
                if np.linalg.norm(control-(q[0]+q[2])/2) < 1e-9 * h:
                    edge = geo.addLine(a,b)
                else:
                    edge = geo.addBezier([a,geo.addPoint(*control,0),b])
                vertices.append((a,int(ids[0]),q[0]))
                curves.append((edge,int(ids[1]),q[1]))
                edges.append(edge)
            loops.append((area,edges))
        loops.sort(key=lambda row: -abs(row[0]))
        wires = []
        for j,(area,edges) in enumerate(loops):
            positive = j == 0
            wire = edges if (area > 0) == positive else [-e for e in reversed(edges)]
            wires.append(geo.addCurveLoop(wire))
        surface = geo.addPlaneSurface(wires)
        geo.synchronize()
        mesh = model.mesh
        for edge,_,_ in curves:
            mesh.setTransfiniteCurve(edge,3)
        mesh.setRecombine(2,surface)
        points = [p for ring in rings for _,p in ring]
        edge_mid = np.concatenate([(p[:-1]+p[1:])/2 for p in points])
        lengths = np.concatenate([np.linalg.norm(np.diff(p,axis=0),axis=1) for p in points])
        small = lengths < .9*h
        local_size = lengths[small]
        centers = edge_mid[small]
        original_min = gmsh.option.getNumber("Mesh.MeshSizeMin")
        try:
            if len(local_size):
                gmsh.option.setNumber("Mesh.MeshSizeMin",float(local_size.min()))
                def size_at(dim,entity,x,y,z,lc):
                    return min(h,float((local_size + .35*np.hypot(centers[:,0]-x,centers[:,1]-y)).min()))
                mesh.setSizeCallback(size_at)
            mesh.generate(2)
        finally:
            if len(local_size):
                mesh.removeSizeCallback()
                gmsh.option.setNumber("Mesh.MeshSizeMin",original_min)
        kinds,_,table = mesh.getElements(2,surface)
        kinds = list(map(int, kinds))
        if kinds != [3] and not (triangular_caps and kinds and set(kinds) <= {2, 3}):
            raise PrepError("incomplete_quad_surface",
                            "The prescribed trim could not be covered by quadrilaterals.",
                            {"surface": face, "element_types": kinds})
        tags,xyz,_ = mesh.getNodes(returnParametricCoord=False)
        order = np.argsort(tags)
        tags = tags[order]
        chart = xyz.reshape(-1,3)[order,:2]
        rim = np.zeros(len(tags),dtype=np.uint64)
        for dim,rows in ((0,vertices),(1,curves)):
            for entity,source_tag,exact in rows:
                ids = mesh.getNodes(dim,entity,returnParametricCoord=False)[0]
                if len(ids) != 1:
                    raise quality_error("Chart meshing changed prescribed rim divisions",surface=face)
                idx = np.searchsorted(tags,ids[0])
                rim[idx] = source_tag
                chart[idx] = exact
        used = np.unique(np.searchsorted(tags, np.concatenate(table)))
        chart, rim = chart[used], rim[used]
        patches = {}
        for kind, nodes in zip(kinds, table, strict=True):
            cells = np.searchsorted(tags[used], nodes).reshape(-1, 3 if kind == 2 else 4)
            a,b,c = chart[cells[0,:3]]
            if (b[0]-a[0])*(c[1]-a[1]) < (b[1]-a[1])*(c[0]-a[0]):
                cells = cells[:,::-1]
            patches[kind] = cells
        if kinds == [3]:
            chart, patches[3], rim = fit_trim_band(chart, patches[3], rim)
        interior = np.flatnonzero(rim == 0)
    finally:
        model.remove()
        model.setCurrent(parent)

    if kinds == [3]:
        fit_on_cad(chart, patches[3], rim, inverse, triangles=triangular_caps)
    coords,params = inverse(chart[interior])
    inside = model.isInside(2,face,params.ravel(),parametric=True) if len(params) else 0
    if inside != len(params):
        raise quality_error("Generated point escaped trimmed chart",surface=face,
                            outside=len(params)-inside,interior=len(params))
    first = model.mesh.getMaxNodeTag()+1
    node_ids = np.arange(first,first+len(interior),dtype=np.uint64)
    if len(node_ids):
        model.mesh.addNodes(2,face,node_ids,coords.ravel(),params.ravel())
        rim[interior] = node_ids
    # Plane-parameter orientation may differ from the original OCC face.
    for kind, cells in patches.items():
        world, uv = inverse(chart[cells[0]])
        normal = model.getNormal(face, uv.mean(0))
        if np.dot(np.cross(world[1]-world[0], world[-1]-world[0]), normal) < 0:
            cells = cells[:,::-1]
        model.mesh.addElementsByType(face, kind, [], rim[cells].ravel())
