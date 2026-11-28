#include "common.hpp"
#include <numeric>

namespace cm {
namespace {
struct Box {
    V lo{inf,inf,inf}, hi{-inf,-inf,-inf};
    void include(V p) {
        for (int j=0; j<3; ++j) {
            lo[j]=std::min(lo[j],p[j]);
            hi[j]=std::max(hi[j],p[j]);
        }
    }
    bool hit(V p, V d, double begin, double end) const {
        for (int j=0; j<3; ++j) {
            if (d[j]==0) {
                if (p[j]<lo[j] || p[j]>hi[j]) return false;
                continue;
            }
            double a=(lo[j]-p[j])/d[j], b=(hi[j]-p[j])/d[j];
            if (b<a) std::swap(a,b);
            begin=std::max(begin,a);
            end=std::min(end,b);
            if (end<begin) return false;
        }
        return true;
    }
};

struct Triangle { V a,b,c,center; Box bounds; };
struct Node { Box box; id begin,end,left=-1,right=-1; };

class Tree {
    std::vector<Triangle> triangles;
    std::vector<id> order;
    std::vector<Node> nodes;

    id build(id first, id end) {
        Box bounds, centers;
        for (id i=first; i<end; ++i) {
            const auto& t=triangles[order[i]];
            bounds.include(t.bounds.lo); bounds.include(t.bounds.hi); centers.include(t.center);
        }
        id node=static_cast<id>(nodes.size());
        nodes.push_back({bounds,first,end});
        if (end-first<=8) return node;
        const V extent=centers.hi-centers.lo;
        const auto axis=std::max_element(extent.begin(),extent.end())-extent.begin();
        const id middle=first+(end-first)/2;
        std::nth_element(order.begin()+first, order.begin()+middle, order.begin()+end,
            [&](id i, id j) {
                double a=triangles[i].center[axis], b=triangles[j].center[axis];
                return a==b ? i<j : a<b;
            });
        const id left=build(first,middle), right=build(middle,end);
        nodes[node].left=left; nodes[node].right=right;
        return node;
    }

    // Shear to ray space. A shared triangle edge uses the same projected
    // endpoints on either side, including at grazing edge and vertex hits.
    static double intersect(const Triangle& t, V origin, V d, double lower, double upper) {
        int z=0;
        for (int i=1; i<3; ++i) if (std::abs(d[i])>std::abs(d[z])) z=i;
        int x=(z+1)%3,y=(x+1)%3;
        if (d[z]<0) std::swap(x,y);
        auto shear=[&](V p) {
            V v=p-origin;
            return V{v[x]-(d[x]/d[z])*v[z], v[y]-(d[y]/d[z])*v[z], v[z]/d[z]};
        };
        const V a=shear(t.a), b=shear(t.b), c=shear(t.c);
        const double u=c[0]*b[1]-c[1]*b[0], v=a[0]*c[1]-a[1]*c[0], w=b[0]*a[1]-b[1]*a[0];
        if ((u<0 || v<0 || w<0) && (u>0 || v>0 || w>0)) return inf;
        const double total=u+v+w;
        if (total==0) return inf;
        const double distance=(u/total)*a[2]+(v/total)*b[2]+(w/total)*c[2];
        return lower<distance && distance<=upper ? distance : inf;
    }

    void visit(id node, V origin, V d, double lower, double upper, double& nearest) const {
        const Node& n=nodes[node];
        if (!n.box.hit(origin,d,lower,std::min(upper,nearest))) return;
        if (n.left<0) {
            for (id i=n.begin; i<n.end; ++i)
                nearest=std::min(nearest,intersect(triangles[order[i]],origin,d,lower,upper));
        } else {
            visit(n.left,origin,d,lower,upper,nearest);
            visit(n.right,origin,d,lower,upper,nearest);
        }
    }
public:
    Tree(cmv3_f64 xyz, cmv3_i64 conn, id count) : order(count) {
        triangles.reserve(count);
        for (id i=0; i<count; ++i) {
            const auto row=conn.data+3*i;
            Triangle t{at(xyz.data,row[0]),at(xyz.data,row[1]),at(xyz.data,row[2]),{},{}};
            unit(cross(t.b-t.a,t.c-t.a));
            t.center=t.a*(1./3.)+t.b*(1./3.)+t.c*(1./3.);
            t.bounds.include(t.a); t.bounds.include(t.b); t.bounds.include(t.c);
            triangles.push_back(t);
        }
        std::iota(order.begin(),order.end(),0);
        build(0,count);
    }
    double chord(V origin, V direction, double lower, double upper) const {
        double nearest=inf;
        visit(0,origin,direction,lower,upper,nearest);
        return nearest;
    }
};
}
}

using namespace cm;

int32_t cmv3_bvh_chords(cmv3_f64 xyz, cmv3_i64 triangles, cmv3_f64 origins,
    cmv3_f64 directions, double minimum, double maximum, cmv3_out_f64 distance) {
    return call([&] {
        const id n=points(xyz,3), f=indices(triangles,3,n), rays=points(origins,3);
        require(points(directions,3)==rays,CMV3_SHAPE);
        require(std::isfinite(minimum) && std::isfinite(maximum),CMV3_NONFINITE);
        require(minimum>=0 && maximum>minimum,CMV3_PARAMETER);
        output(distance,rays);
        std::vector<V> units(rays);
        for (id i=0; i<rays; ++i) units[i]=unit(at(directions.data,i));
        const Tree tree(xyz,triangles,f);
        #pragma omp parallel for schedule(static) if(rays>128)
        for (id i=0; i<rays; ++i)
            distance.data[i]=tree.chord(at(origins.data,i),units[i],minimum,maximum);
    });
}
