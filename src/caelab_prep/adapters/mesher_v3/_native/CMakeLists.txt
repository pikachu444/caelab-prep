cmake_minimum_required(VERSION 3.18)
project(caelab_v3_kernel VERSION 1.0 LANGUAGES CXX)

find_package(OpenMP REQUIRED COMPONENTS CXX)
add_library(caelab_v3_kernel SHARED
    src/abi.cpp src/bvh.cpp src/tet_opt.cpp src/quad_smooth.cpp
    src/bl.cpp src/gauss_audit.cpp)
target_compile_features(caelab_v3_kernel PRIVATE cxx_std_17)
target_include_directories(caelab_v3_kernel PUBLIC include)
target_link_libraries(caelab_v3_kernel PRIVATE OpenMP::OpenMP_CXX)
target_compile_definitions(caelab_v3_kernel PRIVATE CMV3_BUILD)
set_target_properties(caelab_v3_kernel PROPERTIES
    CXX_EXTENSIONS OFF CXX_VISIBILITY_PRESET hidden VISIBILITY_INLINES_HIDDEN ON)
if(MSVC)
    target_compile_options(caelab_v3_kernel PRIVATE /W4 /fp:precise /Brepro)
    target_link_options(caelab_v3_kernel PRIVATE /Brepro)
else()
    target_compile_options(caelab_v3_kernel PRIVATE -Wall -Wextra -ffp-contract=off)
endif()
install(TARGETS caelab_v3_kernel RUNTIME DESTINATION . LIBRARY DESTINATION .)
