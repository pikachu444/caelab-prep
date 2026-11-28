#include "common.hpp"

using namespace cm;

int32_t cmv3_bl_advance(cmv3_f64 origins, cmv3_f64 directions, cmv3_f64 requested,
                        cmv3_f64 clearance, double fraction, cmv3_out_f64 xyz) {
    return call([&] {
        const id n=points(origins,3);
        require(points(directions,3)==n,CMV3_SHAPE);
        finite(requested); span(clearance);
        require(requested.size==uint64_t(n) && clearance.size==uint64_t(n),CMV3_SHAPE);
        require(std::isfinite(fraction),CMV3_NONFINITE);
        require(fraction>0 && fraction<=1,CMV3_PARAMETER);
        output(xyz,origins.size);
        std::vector<V> normals(n);
        for (id i=0; i<n; ++i) {
            normals[i]=unit(at(directions.data,i));
            require(!std::isnan(clearance.data[i]) && clearance.data[i]!=-inf,CMV3_NONFINITE);
            require(requested.data[i]>=0 && clearance.data[i]>=0,CMV3_PARAMETER);
        }
        #pragma omp parallel for schedule(static) if(n>256)
        for (id i=0; i<n; ++i) {
            const double ds=std::min(requested.data[i],fraction*clearance.data[i]);
            const V p=at(origins.data,i)+normals[i]*ds;
            std::copy(p.begin(),p.end(),xyz.data+3*i);
        }
        finite({xyz.data,origins.size});
    });
}
