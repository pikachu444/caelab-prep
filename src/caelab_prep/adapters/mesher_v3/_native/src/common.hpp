#pragma once

#include "cmv3.h"
#include <algorithm>
#include <array>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <new>
#include <stdexcept>
#include <type_traits>
#include <vector>

namespace cm {
using id = std::int64_t;
using V = std::array<double, 3>;
constexpr double inf = std::numeric_limits<double>::infinity();

inline void require(bool ok, cmv3_status code) {
    if (!ok) throw code;
}
template<class F> int32_t call(F f) noexcept {
    try { f(); return CMV3_OK; }
    catch (cmv3_status code) { return static_cast<int32_t>(code); }
    catch (const std::length_error&) { return CMV3_OVERFLOW; }
    catch (...) { return CMV3_INTERNAL; }
}
template<class S> void span(S s) {
    const auto limit = std::numeric_limits<std::ptrdiff_t>::max() / sizeof(*s.data);
    require(s.size <= uint64_t(limit), CMV3_OVERFLOW);
    require(s.size > 0, CMV3_SHAPE);
    require(s.data != nullptr, CMV3_NULL_POINTER);
    const auto address=reinterpret_cast<std::uintptr_t>(s.data);
    using Element=std::remove_reference_t<decltype(*s.data)>;
    require(address % alignof(Element)==0,CMV3_PARAMETER);
    require(s.size <= (std::numeric_limits<std::uintptr_t>::max()-address)/sizeof(Element),
            CMV3_OVERFLOW);
}
template<class S> void output(S s, std::uint64_t need) {
    require(s.size >= need, CMV3_CAPACITY);
    span(s);
}
inline void finite(cmv3_f64 v) {
    span(v);
    for (std::uint64_t i=0; i<v.size; ++i)
        require(std::isfinite(v.data[i]), CMV3_NONFINITE);
}
inline id points(cmv3_f64 v, int cols) {
    require(v.size % cols == 0, CMV3_SHAPE);
    finite(v);
    return static_cast<id>(v.size / cols);
}
inline id indices(cmv3_i64 v, int cols, id vertices) {
    span(v);
    require(v.size % cols == 0, CMV3_SHAPE);
    for (std::uint64_t i=0; i<v.size; ++i)
        require(v.data[i] >= 0 && v.data[i] < vertices, CMV3_INDEX);
    return static_cast<id>(v.size / cols);
}
inline void locks(cmv3_u8 fixed, id n, int iterations) {
    span(fixed);
    require(fixed.size == static_cast<std::uint64_t>(n), CMV3_SHAPE);
    require(iterations >= 0, CMV3_PARAMETER);
    for (id i=0; i<n; ++i) require(fixed.data[i] <= 1, CMV3_PARAMETER);
}
inline V at(const double* a, id i) {
    return {a[3*i], a[3*i+1], a[3*i+2]};
}
inline V operator+(V a, V b) { return {a[0]+b[0], a[1]+b[1], a[2]+b[2]}; }
inline V operator-(V a, V b) { return {a[0]-b[0], a[1]-b[1], a[2]-b[2]}; }
inline V operator*(V a, double b) { return {a[0]*b, a[1]*b, a[2]*b}; }
inline double dot(V a, V b) { return a[0]*b[0]+a[1]*b[1]+a[2]*b[2]; }
inline V cross(V a, V b) {
    return {a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]};
}
inline double length(V a) { return std::hypot(a[0], a[1], a[2]); }
inline V unit(V a) {
    const double norm = length(a);
    require(norm > 0 && std::isfinite(norm), CMV3_DEGENERATE);
    return {a[0]/norm, a[1]/norm, a[2]/norm};
}
template<class T> void unique(std::vector<T>& values) {
    std::sort(values.begin(), values.end());
    values.erase(std::unique(values.begin(), values.end()), values.end());
}

/* Same-color vertices share no cell. Each one may therefore inspect its
 * complete incident star and update its own coordinates concurrently. */
inline std::vector<std::vector<id>> color(const std::vector<std::vector<id>>& neighbors,
                                          const std::vector<uint8_t>& fixed) {
    std::vector<id> colors(fixed.size(), -1), seen;
    std::vector<std::vector<id>> groups;
    for (id i=0; i<static_cast<id>(fixed.size()); ++i) {
        if (fixed[i] || neighbors[i].empty()) continue;
        for (id j : neighbors[i]) if (colors[j]>=0) seen[colors[j]]=i;
        id c=0;
        while (c<static_cast<id>(seen.size()) && seen[c]==i) ++c;
        if (c==static_cast<id>(seen.size())) { seen.push_back(-1); groups.emplace_back(); }
        groups[c].push_back(i);
        colors[i]=c;
    }
    return groups;
}
}
