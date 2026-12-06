#include "common.hpp"
#include <map>

namespace cm {
namespace {
using UV=std::array<double,2>;
using Quad=std::array<id,4>;
struct Derivatives { double energy=0, gx=0,gy=0,hxx=0,hxy=0,hyy=0; };

Derivatives winslow(const std::vector<UV>& chart,const std::vector<Quad>& faces,
                    const std::vector<id>& star,id node) {
    Derivatives total;
    for (id f : star) {
        const Quad& q=faces[f];
        for (int k=0; k<4; ++k) {
            const id i=q[k],j=q[(k+1)%4],l=q[(k+3)%4];
            const double ex=chart[j][0]-chart[i][0], ey=chart[j][1]-chart[i][1];
            const double fx=chart[l][0]-chart[i][0], fy=chart[l][1]-chart[i][1];
            const double det=ex*fy-ey*fx;
            if (!(det>0)) { total.energy=inf; return total; }
            const double energy=(ex*ex+ey*ey+fx*fx+fy*fy)/det;
            total.energy+=energy;
            const int a=(node==j)-(node==i), b=(node==l)-(node==i);
            const double dx=a*fy-b*ey, dy=b*ex-a*fx;
            const double gx=(2*(a*ex+b*fx)-energy*dx)/det;
            const double gy=(2*(a*ey+b*fy)-energy*dy)/det;
            const double curvature=2*(a*a+b*b);
            total.gx+=gx; total.gy+=gy;
            total.hxx+=(curvature-2*gx*dx)/det;
            total.hxy-= (gx*dy+gy*dx)/det;
            total.hyy+=(curvature-2*gy*dy)/det;
        }
    }
    return total;
}
}
}

using namespace cm;

int32_t cmv3_quad_smooth(cmv3_f64 uv,cmv3_i64 conn,cmv3_u8 fixed,
                         int32_t iterations,cmv3_out_f64 updated) {
    return call([&] {
        const id n=points(uv,2), count=indices(conn,4,n);
        span(fixed); output(updated,uv.size);
        require(fixed.size==uint64_t(n),CMV3_SHAPE);
        require(iterations>=0,CMV3_PARAMETER);
        std::vector<UV> chart(n);
        std::vector<Quad> faces(count);
        std::vector<std::vector<id>> star(n),neighbors(n);
        std::map<std::array<id,2>,int> edge_count;
        std::vector<uint8_t> locked(fixed.data,fixed.data+n);
        for (id i=0; i<n; ++i) {
            require(locked[i]<=1,CMV3_PARAMETER);
            chart[i]={uv.data[2*i],uv.data[2*i+1]};
        }
        for (id f=0; f<count; ++f) {
            auto& q=faces[f];
            std::copy_n(conn.data+4*f,4,q.begin());
            for (int k=0; k<4; ++k) {
                const id a=q[k], b=q[(k+1)%4];
                require(++edge_count[{std::min(a,b),std::max(a,b)}]<=2,CMV3_DEGENERATE);
                star[a].push_back(f);
                for (id j : q) if (j!=a) neighbors[a].push_back(j);
            }
            require(std::isfinite(winslow(chart,faces,{f},-1).energy),CMV3_DEGENERATE);
        }
        for (auto& edge : edge_count) if (edge.second==1)
            for (id i : edge.first) locked[i]=1;
        for (auto& adj : neighbors) unique(adj);
        const auto groups=color(neighbors,locked);
        for (int it=0; it<iterations; ++it) for (const auto& group : groups) {
            #pragma omp parallel for schedule(static) if(group.size()>64)
            for (id k=0; k<static_cast<id>(group.size()); ++k) {
                const id node=group[k];
                const UV p=chart[node];
                const auto s=winslow(chart,faces,star[node],node);
                const double det=s.hxx*s.hyy-s.hxy*s.hxy;
                if (!(det>0)) continue;
                const double dx=(s.hxy*s.gy-s.hyy*s.gx)/det;
                const double dy=(s.hxy*s.gx-s.hxx*s.gy)/det;
                for (int back=0; back<12; ++back) {
                    const double scale=std::ldexp(1.,-back);
                    chart[node]={p[0]+dx*scale,p[1]+dy*scale};
                    if (winslow(chart,faces,star[node],node).energy<s.energy) break;
                    chart[node]=p;
                }
            }
        }
        for (id i=0; i<n; ++i) std::copy_n(chart[i].data(),2,updated.data+2*i);
    });
}
