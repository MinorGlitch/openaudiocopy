cmake_minimum_required(VERSION 3.20...4.2)
project(openaudiocopy_kernels LANGUAGES C CXX)
# No C++20 modules: skip dependency scanning, which only GCC-style tools understand.
set(CMAKE_CXX_SCAN_FOR_MODULES OFF)

option(OAC_PYTHON_MODULE "Build the Python extension module" ON)
option(OAC_NATIVE_TESTS "Build the native arithmetic and bounds tests" OFF)
option(OAC_SANITIZE "Instrument the arithmetic and its tests with address and undefined-behavior checks" OFF)
if(OAC_SANITIZE AND OAC_PYTHON_MODULE)
    message(FATAL_ERROR "OAC_SANITIZE instruments the native tests; configure with -DOAC_PYTHON_MODULE=OFF")
endif()

# The same warning set as the other first-party native packages. Configure with
# -DCMAKE_COMPILE_WARNING_AS_ERROR=ON to make them errors.
function(oac_warnings target)
    if(MSVC)
        target_compile_options(${target} PRIVATE /W4 /permissive-)
    else()
        target_compile_options(${target} PRIVATE -Wall -Wextra -Wpedantic -Wconversion -Wsign-conversion)
    endif()
endfunction()

# The same sanitizers as the other first-party native packages. MSVC has only
# the address sanitizer.
function(oac_sanitize target)
    if(NOT OAC_SANITIZE)
        return()
    endif()
    if(MSVC)
        target_compile_options(${target} PRIVATE /fsanitize=address)
        target_link_options(${target} PRIVATE /INCREMENTAL:NO)
    else()
        target_compile_options(${target} PRIVATE
            -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer)
        target_link_options(${target} PRIVATE -fsanitize=address,undefined)
    endif()
endfunction()

# MSVC's address-sanitizer runtime is a DLL in the compiler's own folder.
function(oac_sanitizer_runtime test)
    if(OAC_SANITIZE AND MSVC)
        cmake_path(GET CMAKE_CXX_COMPILER PARENT_PATH compiler_folder)
        cmake_path(NATIVE_PATH compiler_folder compiler_folder)
        set_tests_properties(${test} PROPERTIES
            ENVIRONMENT_MODIFICATION "PATH=path_list_prepend:${compiler_folder}")
    endif()
endfunction()

# libebur128 and KISS FFT are Git submodules under vendor/, at pinned commits.
foreach(source vendor/libebur128/ebur128/ebur128.c vendor/kissfft/kiss_fft.c)
    if(NOT EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/${source}")
        message(FATAL_ERROR "${source} is missing: run git submodule update --init --recursive")
    endif()
endforeach()
add_library(oac_ebur128 STATIC vendor/libebur128/ebur128/ebur128.c)
target_include_directories(oac_ebur128 SYSTEM PUBLIC vendor/libebur128/ebur128)
# Upstream's BSD queue.h, for platforms without <sys/queue.h>.
target_include_directories(oac_ebur128 SYSTEM PRIVATE vendor/libebur128/ebur128/queue)
if(MSVC)
    target_compile_definitions(oac_ebur128 PRIVATE _USE_MATH_DEFINES)
    # Without SSE, as on arm64, upstream announces its manual denormal flushing
    # with #warning, which MSVC accepts only from C23 on.
    target_compile_options(oac_ebur128 PRIVATE /std:clatest)
endif()
add_library(oac_kissfft STATIC vendor/kissfft/kiss_fft.c vendor/kissfft/kiss_fftr.c)
target_include_directories(oac_kissfft SYSTEM PUBLIC vendor/kissfft)
target_compile_definitions(oac_kissfft PUBLIC kiss_fft_scalar=double)
# Upstream code keeps its own warnings; they never fail our build.
set_target_properties(oac_ebur128 oac_kissfft PROPERTIES
    POSITION_INDEPENDENT_CODE ON COMPILE_WARNING_AS_ERROR OFF)

# Block arithmetic with no Python dependency, shared by the module and the tests.
add_library(oac_arithmetic STATIC
    src/accuraterip.cpp src/syndromes.cpp src/repair.cpp src/decode.cpp src/ctdb_window.cpp
    src/pcm.cpp)
target_include_directories(oac_arithmetic PUBLIC src)
target_compile_features(oac_arithmetic PUBLIC cxx_std_20)
set_target_properties(oac_arithmetic PROPERTIES CXX_EXTENSIONS OFF POSITION_INDEPENDENT_CODE ON)
oac_warnings(oac_arithmetic)
oac_sanitize(oac_arithmetic)

if(OAC_PYTHON_MODULE)
    set(PYBIND11_FINDPYTHON ON)
    find_package(pybind11 CONFIG REQUIRED)
    pybind11_add_module(_native src/bindings.cpp src/spectral.cpp src/loudness.cpp)
    target_link_libraries(_native PRIVATE oac_arithmetic oac_kissfft oac_ebur128)
    set_target_properties(_native PROPERTIES CXX_EXTENSIONS OFF)
    oac_warnings(_native)
    install(TARGETS _native LIBRARY DESTINATION openaudiocopy_kernels
            RUNTIME DESTINATION openaudiocopy_kernels)
endif()

if(OAC_NATIVE_TESTS)
    enable_testing()
    add_executable(kernel-safety-tests tests/safety.cpp)
    target_link_libraries(kernel-safety-tests PRIVATE oac_arithmetic)
    set_target_properties(kernel-safety-tests PROPERTIES CXX_EXTENSIONS OFF)
    oac_warnings(kernel-safety-tests)
    oac_sanitize(kernel-safety-tests)
    add_test(NAME kernel-safety COMMAND kernel-safety-tests)
    oac_sanitizer_runtime(kernel-safety)
endif()
