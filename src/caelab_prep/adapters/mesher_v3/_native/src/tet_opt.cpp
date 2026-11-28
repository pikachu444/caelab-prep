#include "common.hpp"
#include <map>
#include <set>

namespace cm {
namespace {
using Tet=std::array<id,4>;
using Face=std::array<id,3>;
using Edge=std::array<id,2>;
using Cells=std::vector<Tet>;
using Nodes=std::vector<V>;
template<class T> T key(T v) { std::sort(v.begin(),v.end()); return v; }

double six_volume(const Nodes& p, const Tet& t) {
    return dot(p[t[1]]-p[t[0]],cross(p[t[2]]-p[t[0]],p[t[3]]-p[t[0]]));
}

double quality(const Nodes& p, const Tet& t) {
    const double det=six_volume(p,t);
    if (!(det>0)) return 0;
    double products[4]={1,1,1,1};
    for (int i=0; i<4; ++i) for (int j=0; j<i; ++j) {
        const V edge=p[t[i]]-p[t[j]];
        const double squared=dot(edge,edge);
        products[i]*=squared; products[j]*=squared;
    }
    const double scale=std::sqrt(*std::max_element(products,products+4));
    return scale>0 ? det/scale : 0;
}
Face face(Tet t, int opposite) {
    Face f{};
    int j=0;
    for (int i=0; i<4; ++i) if (i!=opposite) f[j++]=t[i];
    if (opposite%2) std::swap(f[1],f[2]);
    return f;
}
int winding(Face f) {
    const int inversions=(f[0]>f[1])+(f[0]>f[2])+(f[1]>f[2]);
    return inversions%2 ? -1 : 1;
}

struct Incidence {
    std::vector<id> cells;
    int sign=0;
};

class Stars {
public:
    std::map<Face,Incidence> faces;
    std::map<Edge,std::vector<id>> edges;
    Stars(const Cells& tets) {
        for (id i=0; i<static_cast<id>(tets.size()); ++i) {
            const Tet& t=tets[i];
            for (int j=0; j<4; ++j) {
                const Face f=face(t,j);
                auto& incidence=faces[key(f)];
                incidence.cells.push_back(i);
                incidence.sign+=winding(f);
                require(incidence.cells.size()<=2 &&
                    (incidence.cells.size()==1 || incidence.sign==0),CMV3_DEGENERATE);
                for (int k=0; k<j; ++k) edges[key(Edge{t[j],t[k]})].push_back(i);
            }
        }
    }
};

/* Keep cavity boundary faces, positive signed volumes, and total occupied
 * volume. Reject a new interior simplex already in use outside the cavity. */
class Flips {
    const Nodes& p;
    const Cells& cells;
    const Stars& stars;
    std::vector<uint8_t> touched,removed;
    Cells inserted;
    struct Change {
        double before, after;
        std::vector<id> old;
        Cells replacement;
    };
    std::vector<Change> changes;

    bool available(const std::vector<id>& cavity) const {
        for (id c : cavity) for (id n : cells[c]) if (touched[n]) return false;
        return true;
    }
    struct Trace { int count=0, sign=0; };
    static void boundaries(std::map<Face,Trace>& counts,const Tet& t) {
        for (int j=0; j<4; ++j) {
            const Face f=face(t,j);
            auto& trace=counts[key(f)];
            ++trace.count;
            trace.sign+=winding(f);
        }
    }

    bool attempt(const std::vector<id>& cavity, Cells candidate) {
        double before=inf, after=inf, volume=0, replacement=0;
        std::map<Face,Trace> old_faces,new_faces;
        for (id c : cavity) {
            before=std::min(before,quality(p,cells[c]));
            volume+=six_volume(p,cells[c]); boundaries(old_faces,cells[c]);
        }
        for (auto& t : candidate) {
            if (six_volume(p,t)<0) std::swap(t[0],t[1]);
            after=std::min(after,quality(p,t));
            if (!(after>before+32*std::numeric_limits<double>::epsilon())) return false;
            replacement+=six_volume(p,t); boundaries(new_faces,t);
            for (int j=0; j<4; ++j) for (int k=0; k<j; ++k) {
                auto it=stars.edges.find(key(Edge{t[j],t[k]}));
                if (it==stars.edges.end()) continue;
                bool local=false;
                for (id c : cavity)
                    local |= std::find(it->second.begin(),it->second.end(),c)!=it->second.end();
                if (!local) return false;
            }
        }
        if (std::abs(replacement-volume)>128*std::numeric_limits<double>::epsilon()*volume)
            return false;
        for (const auto& item : old_faces)
            if (item.second.sign!=new_faces[item.first].sign) return false;
        for (const auto& item : new_faces) {
            const Trace old=old_faces[item.first];
            if (item.second.sign!=old.sign || item.second.count>2) return false;
            if (item.second.count==2 && !old.count && stars.faces.count(item.first)) return false;
        }
        changes.push_back({before,after,cavity,std::move(candidate)});
        return true;
    }

    void replace_edge(Edge spine,const std::vector<id>& star) {
        if (star.size()<3 || star.size()>8) return;
        std::map<id,std::vector<id>> link;
        for (id c : star) {
            Edge ends{};
            int j=0;
            for (id n : cells[c]) if (n!=spine[0] && n!=spine[1]) ends[j++]=n;
            link[ends[0]].push_back(ends[1]); link[ends[1]].push_back(ends[0]);
        }
        if (link.size()!=star.size()) return;
        for (const auto& n : link) if (n.second.size()!=2) return;
        std::vector<id> ring{link.begin()->first};
        id current=std::min(link.begin()->second[0],link.begin()->second[1]);
        while (current!=ring[0]) {
            if (ring.size()>=star.size()) return;
            const auto& adj=link.at(current);
            const id next=(adj[0]==ring.back() ? adj[1] : adj[0]);
            ring.push_back(current); current=next;
        }
        if (ring.size()!=star.size()) return;
        const id a=spine[0],b=spine[1];
        // Eliminate the interior edge by triangulating its link. Each
        // candidate link triangle forms two tetrahedra. The max-min polygon
        // recurrence includes the 3->2 and both 4->4 configurations.
        const int n=static_cast<int>(ring.size());
        double best[8][8]{};
        int split[8][8]{};
        for (int i=0; i<n-1; ++i) best[i][i+1]=inf;
        for (int width=2; width<n; ++width) for (int i=0; i<n-width; ++i) {
            const int j=i+width;
            for (int k=i+1; k<j; ++k) {
                Tet first{ring[i],ring[k],ring[j],a}, second{ring[j],ring[k],ring[i],b};
                const double v1=six_volume(p,first),v2=six_volume(p,second);
                if ((v1>0)!=(v2>0) || v1==0 || v2==0) continue;
                if (v1<0) { std::swap(first[0],first[1]); std::swap(second[0],second[1]); }
                double score=std::min({best[i][k],best[k][j],quality(p,first),quality(p,second)});
                if (score>best[i][j]) { best[i][j]=score; split[i][j]=k; }
            }
        }
        if (best[0][n-1]==0) return;
        Cells replacement;
        auto collect=[&](auto& self,int i,int j)->void {
            if (i+1==j) return;
            const int k=split[i][j];
            replacement.push_back({ring[i],ring[k],ring[j],a});
            replacement.push_back({ring[j],ring[k],ring[i],b});
            self(self,i,k); self(self,k,j);
        };
        collect(collect,0,n-1);
        attempt(star,std::move(replacement));
    }
public:
    Flips(const Nodes& xyz,const Cells& tets,const Stars& topology)
        : p(xyz),cells(tets),stars(topology),touched(xyz.size()),removed(tets.size()) {}

    Cells run() {
        for (const auto& item : stars.edges) replace_edge(item.first,item.second);
        for (const auto& item : stars.faces) {
            const auto& neighbors=item.second.cells;
            if (neighbors.size()!=2) continue;
            const Face& f=item.first;
            auto opposite=[&](id c) {
                for (id n : cells[c]) if (std::find(f.begin(),f.end(),n)==f.end()) return n;
                return id(-1);
            };
            const id a=opposite(neighbors[0]),b=opposite(neighbors[1]);
            if (a==b || stars.edges.count(key(Edge{a,b}))) continue;
            attempt(neighbors,{{a,b,f[0],f[1]}, {a,b,f[1],f[2]}, {a,b,f[2],f[0]}});
        }
        std::stable_sort(changes.begin(),changes.end(),[](const Change& a,const Change& b) {
            return a.before==b.before ? a.after>b.after : a.before<b.before;
        });
        for (const Change& change : changes) {
            if (!available(change.old)) continue;
            for (id c : change.old) {
                removed[c]=1;
                for (id n : cells[c]) touched[n]=1;
            }
            inserted.insert(inserted.end(),change.replacement.begin(),change.replacement.end());
        }
        Cells result;
        result.reserve(cells.size()+inserted.size());
        for (size_t c=0; c<cells.size(); ++c) if (!removed[c]) result.push_back(cells[c]);
        result.insert(result.end(),inserted.begin(),inserted.end());
        return result;
    }
};

void smooth(Nodes& p,const Cells& tets, const std::vector<uint8_t>& fixed) {
    std::vector<std::vector<id>> neighbors(p.size()), star(p.size());
    for (id i=0; i<static_cast<id>(tets.size()); ++i) for (id n : tets[i]) {
        star[n].push_back(i);
        for (id other : tets[i]) if (other!=n) neighbors[n].push_back(other);
    }
    for (auto& adj : neighbors) unique(adj);
    const auto groups=color(neighbors,fixed);
    for (const auto& group : groups) {
        #pragma omp parallel for schedule(static) if(group.size()>64)
        for (id k=0; k<static_cast<id>(group.size()); ++k) {
            const id n=group[k];
            const V origin=p[n];
            auto score=[&]() {
                double q=inf;
                for (id c : star[n]) q=std::min(q,quality(p,tets[c]));
                return q;
            };
            V best=origin, average{};
            double value=score();
            for (id j : neighbors[n]) average=average+(p[j]-origin)*(1./neighbors[n].size());
            auto sample=[&](V offset) {
                p[n]=origin+offset;
                const double q=score();
                if (q>value) { best=p[n]; value=q; }
            };
            for (double a : {1.,.5,.25}) sample(average*a);
            for (id j : neighbors[n]) {
                const V edge=p[j]-origin;
                for (double a : {.125,-.125,.03125,-.03125}) sample(edge*a);
            }
            // Pattern search on the star's own edge directions resolves the
            // nonsmooth minimum near changes of the active worst corner.
            for (double radius : {.08,.04,.02,.01,.005,.0025}) {
                const V center=best;
                for (id j : neighbors[n]) {
                    const V edge=(p[j]-center)*radius;
                    sample((center-origin)+edge);
                    sample((center-origin)-edge);
                }
            }
            p[n]=best;
        }
    }
}
}
}

using namespace cm;
int32_t cmv3_tet_opt(cmv3_f64 xyz,cmv3_i64 connectivity,cmv3_u8 fixed,int32_t iterations,
                     cmv3_out_f64 updated,cmv3_out_i64 destination,uint64_t* written) {
    return call([&] {
        require(written!=nullptr,CMV3_NULL_POINTER);
        const id n=points(xyz,3), count=indices(connectivity,4,n);
        span(fixed); output(updated,xyz.size); span(destination);
        require(fixed.size==uint64_t(n),CMV3_SHAPE);
        require(iterations>=0,CMV3_PARAMETER);
        Nodes nodes(n); Cells tets(count);
        std::vector<uint8_t> locked(fixed.data,fixed.data+n);
        for (id i=0; i<n; ++i) { nodes[i]=at(xyz.data,i); require(locked[i]<=1,CMV3_PARAMETER); }
        for (id i=0; i<count; ++i) {
            std::copy_n(connectivity.data+4*i,4,tets[i].begin());
            double volume=six_volume(nodes,tets[i]);
            require(std::isfinite(volume),CMV3_NONFINITE);
            require(volume>0,CMV3_DEGENERATE);
        }
        for (int pass=0; pass<iterations; ++pass) {
            Stars topology(tets);
            if (pass==0) for (const auto& item : topology.faces)
                if (item.second.cells.size()==1) for (id node : item.first) locked[node]=1;
            tets=Flips(nodes,tets,topology).run();
            smooth(nodes,tets,locked);
        }
        *written=tets.size();
        output(destination,4*tets.size());
        for (id i=0; i<n; ++i) std::copy_n(nodes[i].data(),3,updated.data+3*i);
        for (size_t i=0; i<tets.size(); ++i) std::copy_n(tets[i].data(),4,destination.data+4*i);
    });
}
