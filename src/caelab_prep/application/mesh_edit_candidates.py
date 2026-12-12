"""Pure N18 sparse mesh edit candidates; no Qt, session, file or solver writes.

Ref matches public SelectionRef fields. An adapter must supply the complete
reference closure and CAS the original stamp/digest before any atomic commit.
Hex mathematics is adapted from the internally authored independent F2 oracle;
27 Jacobian samples are a bounded check, not a global warped-map proof.
"""
from __future__ import annotations
from dataclasses import dataclass, field, fields, replace
from collections.abc import Mapping, Sequence
from hashlib import sha256
from itertools import product
import json
import math
from types import MappingProxyType
from uuid import UUID


class MeshEditError(ValueError):
    def __init__(self, code, message, details=()):
        super().__init__(message); self.code=code; self.details=details


def fail(code, message, details=()): raise MeshEditError(code,message,details)
def uid(value):
    try: UUID(value)
    except (ValueError,TypeError,AttributeError): fail('invalid_identity','UUID source identity required.')
def finite(value):
    try: return type(value) in (int,float) and math.isfinite(value)
    except OverflowError: return False
def sub(a,b): return tuple(x-y for x,y in zip(a,b))
def dot(a,b): return sum(x*y for x,y in zip(a,b))
def cross(a,b): return (a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0])
def norm(a): return math.hypot(*a)
def scale(a,k): return tuple(x*k for x in a)
def point(value):
    if not isinstance(value,tuple) or len(value)!=3 or not all(finite(x) for x in value):
        fail('invalid_coordinate','Three finite immutable coordinates required.')
    return value

def encoded(value):
    if hasattr(value,'__dataclass_fields__'):
        return {f.name:encoded(getattr(value,f.name)) for f in fields(value) if not f.name.startswith('_')}
    if isinstance(value,tuple): return [encoded(x) for x in value]
    return value

def fingerprint(value): return sha256(json.dumps(encoded(value),sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True,order=True)
class Ref:
    resource_id: str
    entity_kind: str
    local_id: int | str
    def __post_init__(self):
        uid(self.resource_id)
        if self.entity_kind not in ('node','element','part','set','condition'):
            fail('invalid_reference','Unknown entity kind.')
        if self.entity_kind in ('node','element'):
            if type(self.local_id) is not int or self.local_id<1: fail('invalid_reference','Positive local native ID required.')
        elif not isinstance(self.local_id,str) or not self.local_id: fail('invalid_reference','Stable object ID required.')

@dataclass(frozen=True)
class ResourceStamp:
    resource_id: str
    state_token: str
    mesh_revision: int
    def __post_init__(self):
        uid(self.resource_id)
        if not isinstance(self.state_token,str) or not self.state_token or type(self.mesh_revision) is not int or self.mesh_revision<0:
            fail('invalid_stamp','Source token and nonnegative mesh generation required.')

@dataclass(frozen=True)
class SnapshotStamp:
    document_id: str
    revision: int
    epoch: str
    resources: tuple[ResourceStamp,...]
    def __post_init__(self):
        uid(self.document_id)
        if type(self.revision) is not int or self.revision<0 or not isinstance(self.epoch,str) or not self.epoch or not isinstance(self.resources,tuple) or any(not isinstance(r,ResourceStamp) for r in self.resources):
            fail('invalid_stamp','Document revision, opaque nonempty session epoch and immutable resource stamps required.')
        if len({r.resource_id for r in self.resources})!=len(self.resources): fail('invalid_stamp','Duplicate resource stamp.')

@dataclass(frozen=True)
class Node:
    ref: Ref
    xyz: tuple[float,float,float]
    def __post_init__(self):
        if self.ref.entity_kind!='node': fail('invalid_reference','Node reference required.')
        point(self.xyz)

@dataclass(frozen=True)
class Part:
    ref: Ref
    component_id: str
    families: tuple[str,...]
    native_scope: str

@dataclass(frozen=True)
class Cell:
    ref: Ref
    family: str
    nodes: tuple[Ref,...]
    part: Ref
    source_scope: str
    orientation_node: Ref | None = None

@dataclass(frozen=True)
class ExplicitSet:
    ref: Ref
    member_kind: str
    members: tuple[Ref,...]
    orientation_sensitive: bool = False

@dataclass(frozen=True)
class ReferenceUse:
    ref: Ref
    kind: str  # load, constraint, contact, material-axis, other supported dependency
    targets: tuple[Ref,...]  # set refs; contact roles remain ordered
    orientation_sensitive: bool = False
    per_node_value: tuple[float,float,float] | None = None

@dataclass(frozen=True)
class MeshSnapshot:
    stamp: SnapshotStamp
    length_unit: str
    nodes: tuple[Node,...]
    cells: tuple[Cell,...]
    parts: tuple[Part,...]
    sets: tuple[ExplicitSet,...] = ()
    uses: tuple[ReferenceUse,...] = ()
    dependency_closure_complete: bool = False
    _nodes: object = field(init=False,repr=False,compare=False)
    _cells: object = field(init=False,repr=False,compare=False)
    _parts: object = field(init=False,repr=False,compare=False)
    _sets: object = field(init=False,repr=False,compare=False)
    _digest: str = field(init=False,repr=False,compare=False)
    def __post_init__(self):
        if not isinstance(self.stamp,SnapshotStamp): fail('invalid_stamp','Typed snapshot stamp required.')
        if self.length_unit not in ('mm','cm','m') or self.dependency_closure_complete is not True:
            fail('incomplete_snapshot','Known length units and complete dependency closure are required.')
        resources={r.resource_id for r in self.stamp.resources}
        for name in ('nodes','cells','parts','sets','uses'):
            values=getattr(self,name)
            cls={'nodes':Node,'cells':Cell,'parts':Part,'sets':ExplicitSet,'uses':ReferenceUse}[name]
            if not isinstance(values,tuple) or any(not isinstance(x,cls) for x in values): fail('mutable_snapshot','Typed immutable snapshot tuples required.')
            if len({x.ref for x in values})!=len(values): fail('ambiguous_reference','Duplicate scoped entity IDs.')
            if any(x.ref.resource_id not in resources for x in values): fail('unstamped_resource','Every entity owner needs a source stamp.')
            if name!='uses': object.__setattr__(self,'_'+name,MappingProxyType({x.ref:x for x in values}))
        for part in self.parts:
            if part.ref.entity_kind!='part' or not isinstance(part.component_id,str) or not part.component_id or not isinstance(part.families,tuple) or not part.families or any(not isinstance(f,str) for f in part.families) or not isinstance(part.native_scope,str) or not part.native_scope:
                fail('invalid_part','Part component, native scope and supported families required.')
        for cell in self.cells:
            if cell.ref.entity_kind!='element' or not isinstance(cell.nodes,tuple) or any(not isinstance(r,Ref) for r in cell.nodes) or not isinstance(cell.part,Ref) or cell.part not in self._parts or not isinstance(cell.source_scope,str) or not cell.source_scope:
                fail('invalid_cell','Typed element/connectivity/part required.')
            if len(set(cell.nodes))!=len(cell.nodes) or (cell.family in ARITY and len(cell.nodes)!=ARITY[cell.family]): fail('invalid_connectivity','Baseline topology must have distinct supported-arity nodes.')
            if cell.orientation_node is not None and (cell.family!='BEAM' or not isinstance(cell.orientation_node,Ref)): fail('invalid_orientation','Only BEAM has an orientation-only node.')
            if cell.family not in self._parts[cell.part].families: fail('part_family','Element family incompatible with assigned part.')
            if any(n not in self._nodes for n in cell.nodes) or (cell.orientation_node is not None and cell.orientation_node not in self._nodes):
                fail('dangling_connectivity','Node owner/reference not present in snapshot.')
        for group in self.sets:
            if group.ref.entity_kind!='set' or group.member_kind not in ('node','element','part') or not isinstance(group.members,tuple) or type(group.orientation_sensitive) is not bool:
                fail('invalid_set','Typed immutable explicit membership required.')
            if any(not isinstance(r,Ref) for r in group.members): fail('invalid_set','Typed membership references required.')
            if len(set(group.members))!=len(group.members): fail('invalid_set','Duplicate explicit members.')
            index={'node':self._nodes,'element':self._cells,'part':self._parts}[group.member_kind]
            if any(r not in index for r in group.members): fail('dangling_set','Baseline explicit set must resolve.')
        for use in self.uses:
            if use.ref.entity_kind!='condition' or use.kind not in ('load','constraint','contact','material-axis','connection') or type(use.orientation_sensitive) is not bool or not isinstance(use.targets,tuple) or any(not isinstance(r,Ref) or r not in self._sets for r in use.targets):
                fail('invalid_use','Dependency targets must resolve to explicit sets.')
            if use.kind=='contact' and len(use.targets)!=2: fail('invalid_use','Contact requires ordered two-side target sets.')
            if use.per_node_value is not None:
                point(use.per_node_value)
                if any(self._sets[r].member_kind!='node' for r in use.targets): fail('invalid_use','Per-node value requires explicit node sets.')
        # All public payloads are deeply immutable; seal once per snapshot.
        object.__setattr__(self,'_digest',fingerprint(self))
    @property
    def digest(self): return self._digest

@dataclass(frozen=True)
class Quality:
    element: Ref
    metric: str
    value: float
    signed_measure: float
    problems: tuple[str,...] = ()

@dataclass(frozen=True)
class Impact:
    target: Ref
    reasons: tuple[str,...]
    previous_cardinality: int
    surviving_cardinality: int
    projected_cardinality_after_mapping: int
    previous_resultant: tuple[float,float,float] | None = None
    projected_resultant_after_mapping: tuple[float,float,float] | None = None
    status: str = 'requires_explicit_reconnection'

@dataclass(frozen=True)
class MergeApproval:
    source: Ref
    keeper: Ref
    cross_components: bool = False
    contacts: tuple[Ref,...] = ()
    cross_resources: bool = False
    def __post_init__(self):
        if any(not isinstance(r,Ref) or r.entity_kind!='node' for r in (self.source,self.keeper)) or type(self.cross_components) is not bool or type(self.cross_resources) is not bool:
            fail('invalid_merge_approval','Approval needs exact node references and boolean crossing permissions.')
        if not isinstance(self.contacts,tuple) or any(not isinstance(r,Ref) or r.entity_kind!='condition' for r in self.contacts) or len(set(self.contacts))!=len(self.contacts):
            fail('invalid_merge_approval','Immutable distinct contact references required.')

@dataclass(frozen=True)
class MeshEditCandidate:
    operation: str
    base: MeshSnapshot
    source_digest: str
    node_updates: tuple[Node,...] = ()
    cell_updates: tuple[Cell,...] = ()
    set_updates: tuple[ExplicitSet,...] = ()
    removed_nodes: tuple[Ref,...] = ()
    removed_cells: tuple[Ref,...] = ()
    merge_map: tuple[tuple[Ref,Ref],...] = ()
    merge_tolerance: float | None = None
    merge_approvals: tuple[MergeApproval,...] = ()
    orphan_policy: str | None = None
    new_orphans: tuple[Ref,...] = ()
    affected_resources: tuple[str,...] = ()
    mesh_revision_resources: tuple[str,...] = ()
    quality_before: tuple[Quality,...] = ()
    quality_after: tuple[Quality,...] = ()
    impacts: tuple[Impact,...] = ()
    added_nodes: tuple[Node,...] = ()
    added_cells: tuple[Cell,...] = ()
    split_cells: tuple[tuple[Ref,tuple[Ref,...]],...] = ()
    @property
    def source_stamp(self): return self.base.stamp
    def iter_nodes(self):
        changed={x.ref:x for x in self.node_updates};removed=set(self.removed_nodes)
        for item in self.base.nodes:
            if item.ref not in removed: yield changed.get(item.ref,item)
        yield from self.added_nodes
    def iter_cells(self):
        changed={x.ref:x for x in self.cell_updates};removed=set(self.removed_cells)
        for item in self.base.cells:
            if item.ref not in removed: yield changed.get(item.ref,item)
        yield from self.added_cells
    def iter_sets(self):
        changed={x.ref:x for x in self.set_updates}
        for item in self.base.sets: yield changed.get(item.ref,item)
    def assert_current(self,stamp,source_digest):
        if stamp!=self.source_stamp or source_digest!=self.source_digest:
            fail('stale_mesh_candidate','Document/epoch/source token/mesh generation or geometry changed.')


ARITY={'TRUSS':2,'BEAM':2,'SH3N':3,'SHELL':4,'TETRA4':4,'BRICK':8}
HEX_SIGNS=((-1,-1,-1),(1,-1,-1),(1,1,-1),(-1,1,-1),(-1,-1,1),(1,-1,1),(1,1,1),(-1,1,1))
HEX_FACES=((0,3,2,1),(4,5,6,7),(0,1,5,4),(1,2,6,5),(2,3,7,6),(3,0,4,7))

def _hex_jacobian(p,xi,eta,zeta):
    p=[sub(x,p[0]) for x in p]
    derivatives=[(sx*(1+sy*eta)*(1+sz*zeta)/8,sy*(1+sx*xi)*(1+sz*zeta)/8,sz*(1+sx*xi)*(1+sy*eta)/8) for sx,sy,sz in HEX_SIGNS]
    columns=[tuple(sum(p[i][k]*derivatives[i][j] for i in range(8)) for k in range(3)) for j in range(3)]
    determinant=dot(columns[0],cross(columns[1],columns[2]));denominator=math.prod(norm(x) for x in columns)
    return determinant,determinant/denominator if denominator else 0.

# Morph-only conservative surface policy: no corner normal may tilt more than
# 30 degrees from the bilinear center normal. This is not a solver acceptance limit.
MORPH_QUAD_MAX_NORMAL_ANGLE_DEGREES = 30.0


def _quad_tangents(p,xi,eta):
    signs=((-1,-1),(1,-1),(1,1),(-1,1))
    derivatives=[(sx*(1+sy*eta)/4,sy*(1+sx*xi)/4) for sx,sy in signs]
    origin=p[0];relative=[sub(x,origin) for x in p]
    return tuple(tuple(sum(relative[i][k]*derivatives[i][j] for i in range(4))
                       for k in range(3)) for j in range(2))


def _quad_center_normal(p):
    return cross(*_quad_tangents(p,0.,0.))


def _warped_quad_quality(p):
    reference=_quad_center_normal(p);length=norm(reference)
    if length<=1e-12: return 0.,0.,['inverted_or_degenerate']
    normal=scale(reference,1/length);values=[];problems=[]
    cosine_limit=math.cos(math.radians(MORPH_QUAD_MAX_NORMAL_ANGLE_DEGREES))
    for xi,eta in ((0.,0.),(-1.,-1.),(1.,-1.),(1.,1.),(-1.,1.)):
        a,b=_quad_tangents(p,xi,eta);area_vector=cross(a,b)
        magnitude=norm(area_vector);signed=dot(area_vector,normal);den=norm(a)*norm(b)
        values.append(signed/den if den else 0.)
        if signed<=1e-12: problems.append('inverted_or_degenerate')
        if magnitude and signed/magnitude<cosine_limit-1e-12: problems.append('excessive_quad_warpage')
    # Exact signed area projected onto the center-normal plane.
    return min(values),4*length,problems


def _quality(cell,lookup,*,allow_warped_quads=False):
    try: return _quality_impl(cell,lookup,allow_warped_quads=allow_warped_quads)
    except (OverflowError,ZeroDivisionError):
        return Quality(cell.ref,'geometry',0.,0.,('nonfinite_geometry',))

def _quality_impl(cell,lookup,*,allow_warped_quads=False):
    if cell.family not in ARITY: return Quality(cell.ref,'unsupported',0,0,('unsupported_quality_profile',))
    if len(cell.nodes)!=ARITY[cell.family] or len(set(cell.nodes))!=len(cell.nodes):
        return Quality(cell.ref,'connectivity',0,0,('repeated_or_wrong_connectivity',))
    try: p=[lookup(r).xyz for r in cell.nodes]
    except KeyError: return Quality(cell.ref,'connectivity',0,0,('dangling_connectivity',))
    edges=[sub(b,a) for i,a in enumerate(p) for b in p[i+1:]];size=max(map(norm,edges),default=0)
    if not size or not math.isfinite(size): return Quality(cell.ref,'geometry',0,0,('degenerate_or_nonfinite',))
    s=[scale(sub(x,p[0]),1/size) for x in p];problems=[];q=1.;measure=0.;metric=''
    if cell.family in ('TRUSS','BEAM'):
        metric='normalized_length';measure=norm(sub(p[1],p[0]));q=measure/size
        if cell.orientation_node is not None and cell.orientation_node not in cell.nodes:
            v=sub(lookup(cell.orientation_node).xyz,p[0]);v_length=norm(v)
            if not v_length or not math.isfinite(v_length):
                problems.append('degenerate_beam_orientation')
            else:
                axis=tuple(x/measure for x in sub(p[1],p[0]))
                direction=tuple(x/v_length for x in v)
                sine=norm(cross(axis,direction))
                if not math.isfinite(sine) or sine<=1e-12: problems.append('degenerate_beam_orientation')
    elif cell.family=='SH3N':
        area=norm(cross(s[1],s[2]))/2;den=sum(dot(sub(a,b),sub(a,b)) for i,a in enumerate(s) for b in s[i+1:])
        q=4*math.sqrt(3)*area/den;measure=area*size*size;metric='triangle_mean_ratio'
        if area<=1e-12: problems.append('degenerate')
    elif cell.family=='TETRA4':
        volume=dot(s[1],cross(s[2],s[3]))/6;den=sum(dot(sub(a,b),sub(a,b)) for i,a in enumerate(s) for b in s[i+1:])
        q=12*(3*abs(volume))**(2/3)/den;measure=volume*size**3;metric='tet_mean_ratio'
        if volume<=1e-12: problems.append('inverted_or_degenerate')
    elif cell.family=='SHELL':
        if allow_warped_quads:
            q,measure,quad_problems=_warped_quad_quality(s)
            measure*=size**2;problems.extend(quad_problems)
            metric='quad_min_projected_scaled_jacobian'
        else:
            reference=cross(s[1],s[2]);length=norm(reference);metric='quad_min_corner_scaled_jacobian'
            if length<=1e-12: problems.append('degenerate');normal=(0.,0.,0.)
            else: normal=scale(reference,1/length)
            values=[]
            for i in range(4):
                a,b=sub(s[(i+1)%4],s[i]),sub(s[(i-1)%4],s[i]);den=norm(a)*norm(b)
                values.append(dot(cross(a,b),normal)/den if den else 0.)
            q=min(values);measure=sum(dot(cross(s[i],s[i+1]),normal)/2 for i in (1,2))*size**2
            if abs(dot(s[3],normal))>1e-8: problems.append('unsupported_warped_quad')
            if q<=1e-12: problems.append('inverted_or_degenerate')
    else:
        metric='hex_min_scaled_jacobian_27';samples=[_hex_jacobian(s,*t) for t in product((-1.,0.,1.),repeat=3)]
        q=min(x[1] for x in samples)
        if min(x[0] for x in samples)<=1e-12: problems.append('inverted_or_degenerate')
        gauss=(-1/math.sqrt(3),1/math.sqrt(3));measure=sum(_hex_jacobian(s,*t)[0] for t in product(gauss,repeat=3))*size**3
        center=tuple(sum(x[k] for x in s)/8 for k in range(3))
        for face in HEX_FACES:
            p0,p1,p2,p3=[s[i] for i in face]
            fc=tuple((p0[k]+p1[k]+p2[k]+p3[k])/4 for k in range(3))
            outward=sub(fc,center)
            for a,b,c in ((p0,p1,p2),(p0,p2,p3)):
                if dot(cross(sub(b,a),sub(c,a)),outward)<=1e-12: problems.append('invalid_hex_face_orientation')
    if not all(math.isfinite(x) for x in (q,measure)): problems.append('nonfinite_geometry')
    if q<.1: problems.append('below_quality_limit')
    return Quality(cell.ref,metric,q,measure,tuple(sorted(set(problems))))


def _selection(snapshot,refs,index,kind):
    values=tuple(refs)
    if not values or any(not isinstance(r,Ref) or r.entity_kind!=kind or r not in index for r in values) or len(set(values))!=len(values):
        fail('invalid_selection','Nonempty distinct exact scoped references required.')
    return values

def _members_as_nodes(snapshot,group):
    if group.member_kind=='node': return frozenset(group.members)
    cells=[snapshot._cells[r] for r in group.members] if group.member_kind=='element' else [c for c in snapshot.cells if c.part in group.members]
    return frozenset(n for c in cells for n in c.nodes)

def _finish(candidate,affected_cells,*,normal_flip=False,contact_dependencies=(),allow_warped_quads=False):
    base=candidate.base;node_updates={n.ref:n for n in candidate.node_updates};cell_updates={c.ref:c for c in candidate.cell_updates}
    added_nodes={n.ref:n for n in candidate.added_nodes};added_cells={c.ref:c for c in candidate.added_cells}
    split_map=dict(candidate.split_cells)
    deleted_nodes=set(candidate.removed_nodes);deleted_cells=set(candidate.removed_cells)
    def node(r):
        if r in deleted_nodes: raise KeyError(r)
        return node_updates.get(r) or added_nodes.get(r) or base._nodes[r]
    def cell_after(r): return added_cells.get(r) or cell_updates.get(r) or base._cells[r]
    # A quad that is already warped, such as after a morph, stays editable under the
    # morph's conservative check; a planar quad must remain planar in other edits.
    warped=set(affected_cells) if allow_warped_quads else {r for r in affected_cells if base._cells[r].family=='SHELL'
        and 'unsupported_warped_quad' in _quality(base._cells[r],base._nodes.__getitem__).problems}
    before=tuple(_quality(base._cells[r],base._nodes.__getitem__,allow_warped_quads=r in warped) for r in sorted(affected_cells))
    after=tuple(_quality(cell_after(r),node,allow_warped_quads=r in warped) for r in sorted((affected_cells-deleted_cells)|set(added_cells)))
    if not normal_flip:
        for ref in affected_cells-deleted_cells:
            previous=base._cells[ref];current=cell_updates.get(ref) or previous
            if current.family in ('SH3N','SHELL'):
                old=[base._nodes[r].xyz for r in previous.nodes[:3]];new=[node(r).xyz for r in current.nodes[:3]]
                a=cross(sub(old[1],old[0]),sub(old[2],old[0]));b=cross(sub(new[1],new[0]),sub(new[2],new[0]))
                if ref in warped and current.family=='SHELL':
                    a=_quad_center_normal([base._nodes[r].xyz for r in previous.nodes])
                    b=_quad_center_normal([node(r).xyz for r in current.nodes])
                if norm(a)>0 and norm(b)>0 and dot(scale(a,1/norm(a)),scale(b,1/norm(b)))<=1e-12:
                    fail('implicit_normal_reversal','Use explicit shell-normal reversal; this edit reverses or passes through the previous normal.',(ref,))
        for parent_ref,child_refs in candidate.split_cells:
            previous=base._cells[parent_ref]
            if previous.family in ('SH3N','SHELL'):
                old=[base._nodes[r].xyz for r in previous.nodes[:3]]
                a=cross(sub(old[1],old[0]),sub(old[2],old[0]))
                for cref in child_refs:
                    current=added_cells[cref];new=[node(r).xyz for r in current.nodes[:3]]
                    b=cross(sub(new[1],new[0]),sub(new[2],new[0]))
                    if norm(a)>0 and norm(b)>0 and dot(scale(a,1/norm(a)),scale(b,1/norm(b)))<=1e-12:
                        fail('implicit_normal_reversal','Edge split reversed the triangle winding orientation.',(cref,))
    problems=[q for q in after if q.problems]
    if problems: fail('mesh_quality','Edit creates unsupported, inverted, degenerate or poor geometry.',tuple(problems))
    signatures={};checked_refs=affected_cells|set(added_cells)
    for c in candidate.iter_cells():
        signature=(c.family,frozenset(c.nodes))
        if signature in signatures and (c.ref in checked_refs or signatures[signature] in checked_refs):
            fail('duplicate_elements','Edit creates coincident duplicate element connectivity.',(signatures[signature],c.ref))
        signatures[signature]=c.ref
    changed_nodes=set(node_updates)|deleted_nodes|set(added_nodes)
    affected_node_support=set()
    for ref in affected_cells:
        affected_node_support.update(base._cells[ref].nodes)
        if ref not in deleted_cells:
            affected_node_support.update((cell_updates.get(ref) or base._cells[ref]).nodes)
    for c in candidate.added_cells:
        affected_node_support.update(c.nodes)
    resources={r.resource_id for r in changed_nodes|affected_cells|deleted_cells|set(added_cells)}
    affected_parts={base._cells[r].part for r in affected_cells}|{c.part for c in candidate.cell_updates}|{c.part for c in candidate.added_cells}
    updated_sets={s.ref:s for s in candidate.set_updates};mapping=dict(candidate.merge_map);impacts=[];set_impacts={}
    live_parts={cell.part for cell in candidate.iter_cells()}
    def projected_members(group):
        if group.ref in updated_sets: return updated_sets[group.ref].members
        if group.member_kind=='element' and split_map:
            items=[]
            for r in group.members:
                if r in split_map: items.extend(split_map[r])
                elif r not in deleted_cells: items.append(mapping.get(r,r))
            return tuple(items)
        return tuple(mapping.get(r,r) for r in group.members if r not in deleted_cells
                     and (r not in deleted_nodes or r in mapping)
                     and (group.member_kind!='part' or r in live_parts))
    contact_sets={ref for use in base.uses if use.ref in contact_dependencies for ref in use.targets}
    for group in base.sets:
        hits=(set(group.members)&(changed_nodes|affected_node_support|affected_cells|affected_parts))
        # Mesh generations invalidate explicit memberships even when a number survives.
        generation_hit=any(r.resource_id in resources for r in group.members)
        if not hits and not generation_hit and group.ref not in updated_sets and group.ref not in contact_sets: continue
        reasons=[]
        if generation_hit: reasons.append('mesh_generation_changed')
        if group.ref in contact_sets: reasons.append('contact_role_review')
        if group.ref in updated_sets: reasons.append('explicit_membership_replaced')
        if normal_flip and (group.orientation_sensitive or group.member_kind in ('element','part')): reasons.append('surface_orientation_changed')
        remaining=set(group.members)-deleted_nodes-deleted_cells
        projected=set(projected_members(group))
        impact=Impact(group.ref,tuple(reasons),len(group.members),len(remaining),len(projected))
        impacts.append(impact);set_impacts[group.ref]=impact
    live_cells={r:c for r,c in cell_updates.items()}
    def live_cell(ref):
        return None if ref in deleted_cells else added_cells.get(ref) or live_cells.get(ref) or base._cells.get(ref)
    def expanded(group,members):
        if group.member_kind=='node': return set(members)-deleted_nodes
        cells=[live_cell(r) for r in members] if group.member_kind=='element' else [c for c in candidate.iter_cells() if c.part in members]
        return {n for c in cells if c is not None for n in c.nodes}
    for use in base.uses:
        targets=[set_impacts[r] for r in use.targets if r in set_impacts]
        if not targets: continue
        old=set().union(*(_members_as_nodes(base,base._sets[r]) for r in use.targets))
        alive=set().union(*(expanded(base._sets[r],base._sets[r].members) for r in use.targets))
        projected=set().union(*(expanded(base._sets[r],projected_members(base._sets[r])) for r in use.targets))
        reasons={'target_set_requires_reconnection','mechanical_components_require_validation'}
        if use.kind=='contact': reasons.add('contact_pair_membership_review')
        if normal_flip and use.orientation_sensitive: reasons.add('directed_condition_orientation_review')
        if use.kind=='material-axis': reasons.add('material_axis_review')
        before_result=scale(use.per_node_value,len(old)) if use.per_node_value is not None else None
        after_result=scale(use.per_node_value,len(projected)) if use.per_node_value is not None else None
        if before_result!=after_result: reasons.add('per_node_load_resultant_changes_if_mapping_accepted')
        impacts.append(Impact(use.ref,tuple(sorted(reasons)),len(old),len(alive),len(projected),before_result,after_result))
    if base.digest!=candidate.source_digest: fail('source_mutated','Source changed while computing a candidate.')
    touched=resources|{r.resource_id for r in updated_sets}
    return replace(candidate,affected_resources=tuple(sorted(touched)),mesh_revision_resources=tuple(sorted(resources)),quality_before=before,quality_after=after,impacts=tuple(impacts))


def move_nodes(snapshot,positions,*,length_unit,allow_warped_quads=False):
    if not isinstance(positions,Mapping): fail('invalid_positions','Exact node-to-position mapping required.')
    if length_unit!=snapshot.length_unit: fail('unit_mismatch','Convert coordinates explicitly before editing.')
    refs=_selection(snapshot,positions,snapshot._nodes,'node')
    updates=tuple(Node(r,point(positions[r])) for r in refs if positions[r]!=snapshot._nodes[r].xyz)
    if not updates: fail('no_change','Coordinates are unchanged.')
    changed={n.ref for n in updates};affected={c.ref for c in snapshot.cells if changed.intersection(c.nodes) or c.orientation_node in changed}
    return _finish(MeshEditCandidate('move_nodes',snapshot,snapshot.digest,node_updates=updates),affected,allow_warped_quads=allow_warped_quads)


def merge_nodes(snapshot,mapping,*,tolerance,length_unit,approvals=()):
    if not isinstance(mapping,Mapping) or not isinstance(approvals,tuple) or any(not isinstance(a,MergeApproval) for a in approvals): fail('invalid_merge_map','Typed explicit mapping and immutable approvals required.')
    if length_unit!=snapshot.length_unit or not finite(tolerance) or tolerance<=0:
        fail('invalid_tolerance','Positive finite tolerance in the explicit source length unit required.')
    sources=_selection(snapshot,mapping,snapshot._nodes,'node');keepers=tuple(mapping[r] for r in sources)
    if any(not isinstance(k,Ref) or k not in snapshot._nodes or k.entity_kind!='node' for k in keepers) or set(sources)&set(keepers):
        fail('invalid_merge_map','Use exact existing keepers; self/chained/cyclic mapping is rejected.')
    authorization={(a.source,a.keeper):a for a in approvals}
    if len(authorization)!=len(approvals) or set(authorization)-set(zip(sources,keepers)):
        fail('invalid_merge_approval','Approvals must correspond exactly to requested source/keeper pairs.')
    components={r:frozenset(snapshot._parts[c.part].component_id for c in snapshot.cells if r in c.nodes or r==c.orientation_node) for r in set(sources)|set(keepers)}
    contact_dependencies=set()
    for source,keeper in zip(sources,keepers):
        if math.dist(snapshot._nodes[source].xyz,snapshot._nodes[keeper].xyz)>tolerance:
            fail('outside_tolerance','Selected source is outside tolerance of its explicit keeper.',(source,keeper))
        contacts=[]
        for use in snapshot.uses:
            if use.kind!='contact': continue
            roles=[_members_as_nodes(snapshot,snapshot._sets[r]) for r in use.targets]
            if tuple(source in role for role in roles)!=tuple(keeper in role for role in roles): contacts.append(use.ref)
        approval=authorization.get((source,keeper))
        if source.resource_id!=keeper.resource_id and (approval is None or not approval.cross_resources):
            fail('source_boundary','Cross-resource merge requires an exact additional approval.',(source,keeper))
        if components[source]!=components[keeper] and (approval is None or not approval.cross_components):
            fail('component_boundary','Cross-component merge requires an exact additional approval.',(source,keeper))
        if contacts and (approval is None or set(approval.contacts)!=set(contacts)):
            fail('contact_boundary','Contact-side merge requires explicit affected-contact approval.',tuple(contacts))
        contact_dependencies.update(contacts)
    updates=[];affected=set()
    for cell in snapshot.cells:
        nodes=tuple(mapping.get(r,r) for r in cell.nodes);orientation=mapping.get(cell.orientation_node,cell.orientation_node)
        if (cell.family=='BEAM' and cell.orientation_node is not None
                and cell.orientation_node not in cell.nodes and orientation in nodes):
            fail('beam_orientation_change','Merge would replace an explicit beam plane with the native default frame.',(cell.ref,))
        if nodes!=cell.nodes or orientation!=cell.orientation_node:
            updates.append(replace(cell,nodes=nodes,orientation_node=orientation));affected.add(cell.ref)
    candidate=MeshEditCandidate('merge_nodes',snapshot,snapshot.digest,cell_updates=tuple(updates),removed_nodes=sources,merge_map=tuple(zip(sources,keepers)),merge_tolerance=tolerance,merge_approvals=approvals)
    return _finish(candidate,affected,contact_dependencies=contact_dependencies)


def delete_elements(snapshot,refs,*,orphan_policy):
    selected=_selection(snapshot,refs,snapshot._cells,'element')
    if orphan_policy not in ('keep','delete_new'): fail('orphan_policy','Choose keep or delete_new explicitly.')
    removed=set(selected)
    def cell_nodes(cell): return set(cell.nodes)|({cell.orientation_node} if cell.orientation_node is not None else set())
    before=set().union(*(cell_nodes(c) for c in snapshot.cells))
    after=set().union(*(cell_nodes(c) for c in snapshot.cells if c.ref not in removed))
    orphans=tuple(sorted(before-after));deletions=orphans if orphan_policy=='delete_new' else ()
    candidate=MeshEditCandidate('delete_elements',snapshot,snapshot.digest,removed_cells=selected,removed_nodes=deletions,new_orphans=orphans,orphan_policy=orphan_policy)
    return _finish(candidate,removed)


def flip_shell_normals(snapshot,refs):
    selected=_selection(snapshot,refs,snapshot._cells,'element');updates=[]
    for r in selected:
        cell=snapshot._cells[r]
        if cell.family not in ('SH3N','SHELL'): fail('not_shell','Only shell elements have this normal reversal.')
        order=(0,2,1) if cell.family=='SH3N' else (0,3,2,1)
        updates.append(replace(cell,nodes=tuple(cell.nodes[i] for i in order)))
    return _finish(MeshEditCandidate('flip_shell_normals',snapshot,snapshot.digest,cell_updates=tuple(updates)),set(selected),normal_flip=True)


def reassign_parts(snapshot,assignments):
    if not isinstance(assignments,Mapping): fail('invalid_assignment','Exact element-to-part mapping required.')
    refs=_selection(snapshot,assignments,snapshot._cells,'element');updates=[]
    for r in refs:
        target=assignments[r];cell=snapshot._cells[r]
        if not isinstance(target,Ref) or target not in snapshot._parts or cell.family not in snapshot._parts[target].families:
            fail('part_family','Existing compatible target part required.')
        if target!=cell.part: updates.append(replace(cell,part=target))
    if not updates: fail('no_change','Part ownership is unchanged.')
    return _finish(MeshEditCandidate('reassign_parts',snapshot,snapshot.digest,cell_updates=tuple(updates)),{c.ref for c in updates})


def reassign_set(snapshot,set_ref,members):
    if not isinstance(set_ref,Ref) or set_ref not in snapshot._sets: fail('invalid_set','Exact current set reference required.')
    group=snapshot._sets[set_ref];values=tuple(members);index={'node':snapshot._nodes,'element':snapshot._cells,'part':snapshot._parts}[group.member_kind]
    if not values or any(not isinstance(r,Ref) or r not in index or r.entity_kind!=group.member_kind for r in values) or len(set(values))!=len(values):
        fail('invalid_membership','Nonempty distinct typed members of the set kind required.')
    if set(values)==set(group.members): fail('no_change','Explicit set membership is unchanged.')
    candidate=MeshEditCandidate('reassign_set',snapshot,snapshot.digest,set_updates=(replace(group,members=values),))
    return _finish(candidate,set())


def _native_real_value(value):
    text=repr(float(value))
    if len(text)>20:
        text=format(float(value),'.12E')
    return float(text)


_NATIVE_ID_MAX = 2**31 - 1


def _validate_split_id(value):
    if type(value) is not int or value < 1:
        fail('invalid_native_id', 'New node and element IDs must be positive integers.')
    if value > _NATIVE_ID_MAX:
        fail('native_id_overflow', 'New node and element IDs must fit a signed 32-bit Radioss integer.')


def _allocate_native_ids(used_ids, count):
    largest = max((value for value in used_ids if value <= _NATIVE_ID_MAX), default=0)
    if largest + count <= _NATIVE_ID_MAX:
        return tuple(range(largest + 1, largest + count + 1))
    result = []
    for candidate in range(1, _NATIVE_ID_MAX + 1):
        if candidate not in used_ids:
            result.append(candidate)
            if len(result) == count:
                return tuple(result)
    fail('native_id_overflow', 'No collision-free signed 32-bit Radioss identifiers remain for the split.')


def split_triangle_edge(snapshot: MeshSnapshot, elements: Sequence[Ref], edge_nodes: tuple[Ref, Ref], *,
                        new_node_id: int | None = None, new_element_ids: Sequence[int] | None = None) -> MeshEditCandidate:
    if isinstance(elements,(str,bytes)) or not isinstance(elements,Sequence):
        fail('invalid_selection','Nonempty distinct exact scoped references required.')
    selected=_selection(snapshot,elements,snapshot._cells,'element')
    if len(selected)>2:
        fail('invalid_edge_split_selection','Select 1 or 2 linear SH3N elements incident to the split edge.',selected)
    if isinstance(edge_nodes,(str,bytes)) or not isinstance(edge_nodes,Sequence) or len(edge_nodes)!=2:
        fail('invalid_edge','Provide exact two distinct node references identifying the split edge.')
    edge_a,edge_b=edge_nodes
    if (not isinstance(edge_a,Ref) or not isinstance(edge_b,Ref)
            or edge_a.entity_kind!='node' or edge_b.entity_kind!='node'
            or edge_a not in snapshot._nodes or edge_b not in snapshot._nodes):
        fail('invalid_edge','Edge endpoints must resolve to existing mesh nodes.')
    if edge_a==edge_b:
        fail('duplicate_edge_nodes','Edge endpoints must be distinct nodes.',(edge_a,))
    pa=snapshot._nodes[edge_a].xyz;pb=snapshot._nodes[edge_b].xyz
    if pa == pb:
        fail('degenerate_edge','Edge endpoints are geometrically coincident.',(edge_a,edge_b))
    for ref in selected:
        cell=snapshot._cells[ref]
        if cell.family!='SH3N':
            fail('not_sh3n','Edge splitting is only supported for explicit linear SH3N elements.',(ref,))
        if len(set(cell.nodes))!=3:
            fail('degenerate_triangle','Selected SH3N element contains duplicate node references.',(ref,))
        if edge_a not in cell.nodes or edge_b not in cell.nodes:
            fail('non_incident_edge','Every selected SH3N element must contain both split edge nodes.',(ref,))
        quality = _quality(cell, snapshot._nodes.__getitem__)
        if quality.value <= 0 or 'degenerate' in quality.problems:
            fail('degenerate_triangle','Cannot split a degenerate or zero-area triangle.',(ref,))
    neighbors = tuple(cell.ref for cell in snapshot.cells
                      if cell.ref not in selected and edge_a in cell.nodes and edge_b in cell.nodes)
    if neighbors:
        fail('EDGE_HAS_UNSELECTED_NEIGHBORS',
             'An unselected element contains both endpoints of this split, possibly along a face diagonal.', neighbors)
    used_node_ids={n.ref.local_id for n in snapshot.nodes}
    if new_node_id is not None:
        _validate_split_id(new_node_id)
        if new_node_id in used_node_ids:
            fail('node_id_collision','Requested new node ID already exists in the mesh.',(new_node_id,))
        midpoint_id=new_node_id
    else:
        midpoint_id=_allocate_native_ids(used_node_ids,1)[0]
    used_cell_ids={c.ref.local_id for c in snapshot.cells}
    needed_eids=2*len(selected)
    if new_element_ids is not None:
        if isinstance(new_element_ids,(str,bytes)) or not isinstance(new_element_ids,Sequence) or len(new_element_ids)!=needed_eids:
            fail('invalid_element_ids',f'Provide exactly {needed_eids} distinct new SH3N element IDs.')
        for eid in new_element_ids:
            _validate_split_id(eid)
            if eid in used_cell_ids:
                fail('element_id_collision','Requested new element ID already exists in the mesh.',(eid,))
        if len(set(new_element_ids))!=needed_eids:
            fail('duplicate_element_ids','New element IDs must be distinct.')
        allocated_eids=tuple(new_element_ids)
    else:
        allocated_eids=_allocate_native_ids(used_cell_ids,needed_eids)
    if edge_a.resource_id==edge_b.resource_id:
        node_resource_id=edge_a.resource_id
    else:
        cell_res=snapshot._cells[selected[0]].ref.resource_id
        node_resource_id=cell_res if any(n.ref.resource_id==cell_res for n in snapshot.nodes) else edge_a.resource_id
    midpoint_xyz=point(tuple(_native_real_value(a/2.0+b/2.0) for a,b in zip(pa,pb)))
    midpoint_node=Node(Ref(node_resource_id,'node',midpoint_id),midpoint_xyz)
    added_cells=[];split_entries=[]
    eid_cursor=0
    for ref in selected:
        cell=snapshot._cells[ref]
        nodes_a=tuple(midpoint_node.ref if n==edge_b else n for n in cell.nodes)
        nodes_b=tuple(midpoint_node.ref if n==edge_a else n for n in cell.nodes)
        c1=Cell(Ref(cell.ref.resource_id,'element',allocated_eids[eid_cursor]),'SH3N',nodes_a,cell.part,cell.source_scope)
        c2=Cell(Ref(cell.ref.resource_id,'element',allocated_eids[eid_cursor+1]),'SH3N',nodes_b,cell.part,cell.source_scope)
        eid_cursor+=2
        added_cells.extend((c1,c2))
        split_entries.append((cell.ref,(c1.ref,c2.ref)))
    candidate=MeshEditCandidate('split_triangle_edge',snapshot,snapshot.digest,
                                removed_cells=selected,added_nodes=(midpoint_node,),
                                added_cells=tuple(added_cells),split_cells=tuple(split_entries))
    return _finish(candidate,set(selected))
