"""CAD contact imprints and shared integer edge divisions."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from fractions import Fraction
from math import lcm

from caelab_prep.cae_core.errors import PrepError


class SeedConstraints:
    """Solve equality and split-edge counts with optional even curve divisions."""

    def __init__(self):
        self.parents = {}
        self.minimum = {}
        self.even = set()
        self.sums = []

    def add(self, curve, minimum=1, *, even=False):
        if minimum < 1:
            raise ValueError("an edge needs at least one division")
        self.parents.setdefault(curve, curve)
        self.minimum[curve] = max(self.minimum.get(curve, 1), minimum)
        if even:
            self.even.add(curve)

    def root(self, curve):
        while curve != self.parents[curve]:
            self.parents[curve] = self.parents[self.parents[curve]]
            curve = self.parents[curve]
        return curve

    def equal(self, left, right):
        a, b = self.root(left), self.root(right)
        self.parents[max(a, b)] = min(a, b)

    def split(self, total, *terms):
        if len(terms) < 2:
            raise ValueError("a split edge needs at least two segments")
        self.sums.append((total, terms))

    @staticmethod
    def _feasible_counts(constraints, minimum, step):
        # Every split is homogeneous. A positive rational solution therefore
        # scales to integer counts while preserving all equalities and parity.
        # Fourier-Motzkin elimination is only needed when coupled splits
        # prevent the inexpensive forward propagation below from settling.
        groups = sorted({t for total, terms in constraints for t in (total, *terms)})
        rows = []
        for total, terms in constraints:
            row = defaultdict(int)
            row[total] += step.get(total, 1)
            for term in terms:
                row[term] -= step.get(term, 1)
            eq = {c: Fraction(n) for c, n in row.items() if n}
            rows.extend([(eq, 0), ({c: -n for c, n in eq.items()}, 0)])
        for c in groups:
            rows.append(({c: Fraction(step.get(c, 1))}, Fraction(minimum[c])))
        history = []
        while groups:

            def cost(c):
                coeff = [r.get(c, 0) for r, _ in rows]
                return sum(k > 0 for k in coeff) * sum(k < 0 for k in coeff)

            c = min(groups, key=cost)
            groups.remove(c)
            pos, neg, stable = [], [], {}

            def keep(r, b):
                if not r:
                    if b > 0:
                        raise PrepError(
                            "incompatible_edge_seeds",
                            "No positive solution for split edge seeds.",
                        )
                    return
                factor = abs(r[min(r)])
                terms = tuple(sorted((t, n / factor) for t, n in r.items()))
                if terms not in stable or stable[terms] < b / factor:
                    stable[terms] = b / factor

            for r, b in rows:
                if c in r:
                    (pos if r[c] > 0 else neg).append((r, b))
                else:
                    keep(r, b)
            history.append((c, pos, neg))
            for lower, b1 in pos:
                for upper, b2 in neg:
                    new = {
                        k: lower.get(k, 0) / lower[c] - upper.get(k, 0) / upper[c]
                        for k in lower.keys() | upper.keys()
                        if k != c
                    }
                    keep(
                        {k: a for k, a in new.items() if a},
                        b1 / lower[c] - b2 / upper[c],
                    )
            rows = [(dict(terms), bound) for terms, bound in stable.items()]
        values = {}
        for c, lower, upper in reversed(history):

            def at(r, b):
                return (b - sum(n * values[k] for k, n in r.items() if k != c)) / r[c]

            value = max(at(r, b) for r, b in lower)
            if any(value > at(r, b) for r, b in upper):
                raise PrepError(
                    "incompatible_edge_seeds",
                    "No positive solution for split edge seeds.",
                )
            values[c] = value
        multiple = lcm(*(v.denominator for v in values.values()))
        return {
            **minimum,
            **{c: int(multiple * v) * step.get(c, 1) for c, v in values.items()},
        }

    def solve(self):
        # Two representations of one compound edge can share most of their
        # segments. Cancel these before distributing a subdivision deficit.
        partitions = defaultdict(list)
        for total, terms in self.sums:
            group = self.root(total)
            current = Counter(self.root(t) for t in terms)
            for earlier in partitions[group]:
                left, right = earlier - current, current - earlier
                if left.total() == right.total() == 1:
                    self.equal(next(iter(left)), next(iter(right)))
            partitions[group].append(current)
        counts = defaultdict(int)
        step = {self.root(edge): 2 for edge in self.even}
        for key, value in self.minimum.items():
            group = self.root(key)
            counts[group] = max(value, counts[group])
        for key in step:
            counts[key] += counts[key] % 2
        minimum = counts.copy()
        constraints = [
            (self.root(a), tuple(self.root(b) for b in terms)) for a, terms in self.sums
        ]
        budget = 2 * (len(constraints) + 1) * (len(counts) + 1)
        for _ in range(budget):
            changed = False
            for total, terms in constraints:
                if total in terms:
                    raise PrepError(
                        "incompatible_edge_seeds",
                        "A curve cannot include itself in a split.",
                    )
                subtotal = sum(counts[t] for t in terms)
                if subtotal == counts[total]:
                    continue
                changed = True
                if subtotal > counts[total]:
                    counts[total] = subtotal + (subtotal % step.get(total, 1))
                else:
                    gap = counts[total] - subtotal
                    # Repeated equality classes contribute once per term.
                    term = min(
                        set(terms),
                        key=lambda t: (
                            abs(gap - terms.count(t) * step.get(t, 1)),
                            counts[t],
                            t,
                        ),
                    )
                    stride = terms.count(term) * step.get(term, 1)
                    counts[term] += max(1, gap // stride) * step.get(term, 1)
            if not changed:
                return {key: counts[self.root(key)] for key in self.minimum}
        counts = self._feasible_counts(constraints, minimum, step)
        return {key: counts[self.root(key)] for key in self.minimum}


@dataclass(frozen=True)
class AssemblyInterfaces:
    owner_by_volume: dict[int, int]
    contacts: dict[int, tuple[int, int]]


def imprint_assembly(gmsh, roots):
    """Fragment all parts together. A material child must have exactly one source."""
    occ = gmsh.model.occ
    roots = list(roots)
    if len(roots) == 1:
        return AssemblyInterfaces({roots[0][1]: roots[0][1]}, {})
    _, mapping = occ.fragment(roots[:1], roots[1:])
    occ.synchronize()
    owners = {}
    for (_, owner), descendants in zip(roots, mapping, strict=True):
        volumes = [tag for dim, tag in descendants if dim == 3]
        if not volumes:
            raise PrepError(
                "cad_part_lost", "Interface imprint removed a source solid."
            )
        for tag in volumes:
            if tag in owners:
                raise PrepError(
                    "cad_parts_overlap", "Two STEP parts contain the same material."
                )
            owners[tag] = owner
    if set(owners) != {t for _, t in gmsh.model.getEntities(3)}:
        raise PrepError(
            "cad_part_lost", "The interface imprint left a solid without a source."
        )
    contacts = {}
    for _, face in gmsh.model.getEntities(2):
        up, _ = gmsh.model.getAdjacencies(2, face)
        parts = tuple(sorted({owners[int(v)] for v in up}))
        if len(parts) == 2:
            contacts[face] = parts
    return AssemblyInterfaces(owners, contacts)
