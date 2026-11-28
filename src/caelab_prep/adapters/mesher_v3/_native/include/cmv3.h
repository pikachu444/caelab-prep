#ifndef CAELAB_MESHER_V3_H
#define CAELAB_MESHER_V3_H

#include <stdint.h>
#ifdef _WIN32
# ifdef CMV3_BUILD
#  define CMV3_API __declspec(dllexport)
# else
#  define CMV3_API __declspec(dllimport)
# endif
#else
# define CMV3_API __attribute__((visibility("default")))
#endif

#ifdef __cplusplus
extern "C" {
#endif

/* v1 uses the default C calling convention and natural platform alignment.
 * Buffer lengths count scalars, including output capacities. The caller owns all
 * buffers and supplies aligned, accessible, non-overlapping storage. Arrays are
 * dense row-major. Connectivity uses zero-based vertex numbers. Outputs may
 * only be consumed on CMV3_OK. OMP_NUM_THREADS controls independent work. */
typedef struct { const double *data; uint64_t size; } cmv3_f64;
typedef struct { const int64_t *data; uint64_t size; } cmv3_i64;
typedef struct { const uint8_t *data; uint64_t size; } cmv3_u8;
typedef struct { double *data; uint64_t size; } cmv3_out_f64;
typedef struct { int64_t *data; uint64_t size; } cmv3_out_i64;

enum cmv3_status {
    CMV3_OK, CMV3_NULL_POINTER, CMV3_SHAPE, CMV3_OVERFLOW, CMV3_NONFINITE,
    CMV3_INDEX, CMV3_PARAMETER, CMV3_DEGENERATE, CMV3_CAPACITY, CMV3_INTERNAL
};

CMV3_API uint32_t cmv3_abi_version(void);

/* Nearest double-sided hit on a normalized ray in (minimum, maximum].
 * Positive infinity indicates a miss. origins and directions have R rows of 3. */
CMV3_API int32_t cmv3_bvh_chords(cmv3_f64 xyz, cmv3_i64 triangles,
    cmv3_f64 origins, cmv3_f64 directions, double minimum, double maximum,
    cmv3_out_f64 distance);

/* Advance each origin by min(requested, fraction * clearance) along its unit
 * direction. Positive infinite clearance means that no obstacle was hit. */
CMV3_API int32_t cmv3_bl_advance(cmv3_f64 origins, cmv3_f64 directions,
    cmv3_f64 requested, cmv3_f64 clearance, double fraction, cmv3_out_f64 xyz);

/* Chart quads are counterclockwise. Boundary vertices and user-locked
 * vertices are fixed. The output is N pairs of chart coordinates. */
CMV3_API int32_t cmv3_quad_smooth(cmv3_f64 uv, cmv3_i64 quads, cmv3_u8 fixed,
    int32_t iterations, cmv3_out_f64 updated);

/* Operates on one oriented tetrahedral PLC region per call. Its boundary is
 * invariant under flips and smoothing. 'written' counts output tetrahedra.
 * On CMV3_CAPACITY it reports the required tetrahedron count. */
CMV3_API int32_t cmv3_tet_opt(cmv3_f64 xyz, cmv3_i64 tets, cmv3_u8 fixed,
    int32_t iterations, cmv3_out_f64 updated, cmv3_out_i64 cells, uint64_t *written);

/* Jacobian determinants for a homogeneous 3D cell block. Gradients are
 * [G,K,3], with K=nodes_per_cell; minimum and maximum are signed, per cell. */
CMV3_API int32_t cmv3_gauss_audit(cmv3_f64 xyz, cmv3_i64 cells,
    uint32_t nodes_per_cell, cmv3_f64 gradients, cmv3_out_f64 minimum,
    cmv3_out_f64 maximum);

#ifdef __cplusplus
}
#endif
#endif
