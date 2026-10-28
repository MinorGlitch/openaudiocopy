cmake_minimum_required(VERSION 3.20...4.2)
project(openaudiocopy_kernels LANGUAGES CXX)

set(PYBIND11_FINDPYTHON ON)
find_package(pybind11 CONFIG REQUIRED)
pybind11_add_module(_native src/bindings.cpp src/accuraterip.cpp src/syndromes.cpp src/repair.cpp src/pcm.cpp)
target_compile_features(_native PRIVATE cxx_std_20)
set_target_properties(_native PROPERTIES CXX_EXTENSIONS OFF)

if(MSVC)
    target_compile_options(_native PRIVATE /W4 /permissive-)
else()
    target_compile_options(_native PRIVATE -Wall -Wextra -Wconversion)
endif()

option(OAC_SANITIZE "Instrument native kernels with undefined behavior checks" OFF)
if(OAC_SANITIZE AND NOT MSVC)
    target_compile_options(_native PRIVATE -fsanitize=undefined -fno-sanitize-recover=all)
    target_link_options(_native PRIVATE -fsanitize=undefined)
endif()

install(TARGETS _native LIBRARY DESTINATION openaudiocopy_kernels
        RUNTIME DESTINATION openaudiocopy_kernels)
