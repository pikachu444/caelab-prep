#include "common.hpp"

using namespace cm;

int32_t cmv3_gauss_audit(cmv3_f64 xyz, cmv3_i64 cells, uint32_t width,
                         cmv3_f64 gradients, cmv3_out_f64 minimum, cmv3_out_f64 maximum) {
    return call([&] {
        require(width==4 || width==6 || width==8 || width==10 || width==15 || width==20,CMV3_PARAMETER);
        const id n=points(xyz,3), count=indices(cells,static_cast<int>(width),n);
        finite(gradients);
        const id stride=3*width;
        require(gradients.size%stride==0,CMV3_SHAPE);
        const id ng=static_cast<id>(gradients.size/stride);
        for (id g=0; g<ng; ++g) for (int j=0; j<3; ++j) {
            double sum=0, magnitude=0;
            for (uint32_t k=0; k<width; ++k) {
                const double term=gradients.data[g*stride+3*k+j];
                sum+=term;
                magnitude+=std::abs(term);
            }
            require(std::isfinite(magnitude),CMV3_NONFINITE);
            require(std::abs(sum)<=128*std::numeric_limits<double>::epsilon()*magnitude,
                    CMV3_PARAMETER);
        }
        output(minimum,count); output(maximum,count);
        int invalid=0;
        #pragma omp parallel for schedule(static) reduction(|:invalid) if(count>128)
        for (id i=0; i<count; ++i) {
            const id* row=cells.data+i*width;
            const V origin=at(xyz.data,row[0]);
            std::array<V,20> local;
            for (uint32_t k=1; k<width; ++k) local[k]=at(xyz.data,row[k])-origin;
            double lo=inf, hi=-inf;
            for (id g=0; g<ng; ++g) {
                // Gradients of partition-of-unity basis functions sum to zero.
                V column[3]{};
                const double* grad=gradients.data+g*stride;
                for (uint32_t k=1; k<width; ++k)
                    for (int j=0; j<3; ++j) column[j]=column[j]+local[k]*grad[3*k+j];
                const double det=dot(column[0],cross(column[1],column[2]));
                invalid |= !std::isfinite(det);
                lo=std::min(lo,det); hi=std::max(hi,det);
            }
            minimum.data[i]=lo; maximum.data[i]=hi;
        }
        require(!invalid,CMV3_NONFINITE);
    });
}
