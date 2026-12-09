cmake_minimum_required(VERSION 3.20...4.2)
project(openaudiocopy_optical LANGUAGES CXX)
# No C++20 modules: skip dependency scanning, which only GCC-style tools understand.
set(CMAKE_CXX_SCAN_FOR_MODULES OFF)

if(NOT APPLE)
    message(FATAL_ERROR "openaudiocopy-optical provides the macOS native adapter")
endif()

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

option(OAC_PYTHON_MODULE "Build the Python extension module" ON)
option(OAC_NATIVE_TESTS "Build the offline optical-contract tests" OFF)
option(OAC_SANITIZE "Instrument the optical-contract tests with address and undefined-behavior checks" OFF)
if(OAC_SANITIZE AND OAC_PYTHON_MODULE)
    message(FATAL_ERROR "OAC_SANITIZE instruments the native tests; configure with -DOAC_PYTHON_MODULE=OFF")
endif()

# The same warning set as the other first-party native packages. Configure with
# -DCMAKE_COMPILE_WARNING_AS_ERROR=ON to make them errors.
function(oac_warnings target)
    target_compile_options(${target} PRIVATE -Wall -Wextra -Wpedantic -Wconversion -Wsign-conversion)
endfunction()

# The same sanitizers as the other first-party native packages.
function(oac_sanitize target)
    if(OAC_SANITIZE)
        target_compile_options(${target} PRIVATE
            -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer)
        target_link_options(${target} PRIVATE -fsanitize=address,undefined)
    endif()
endfunction()

if(OAC_PYTHON_MODULE)
    set(PYBIND11_FINDPYTHON ON)
    find_package(pybind11 CONFIG REQUIRED)
    pybind11_add_module(_native src/bindings.cpp src/commands.cpp src/ownership.cpp src/mounts.cpp
        src/volumes.cpp)
    target_link_libraries(_native PRIVATE
        "-framework CoreFoundation" "-framework IOKit" "-framework DiskArbitration")
    oac_warnings(_native)
    install(TARGETS _native LIBRARY DESTINATION openaudiocopy_optical)
endif()

if(OAC_NATIVE_TESTS)
    enable_testing()

    function(oac_optical_test name)
        add_executable(${name} ${ARGN})
        target_include_directories(${name} PRIVATE src)
        target_link_libraries(${name} PRIVATE "-framework CoreFoundation" "-framework IOKit")
        oac_warnings(${name})
        oac_sanitize(${name})
        add_test(NAME ${name} COMMAND ${name})
    endfunction()

    oac_optical_test(optical-contract tests/contract.cpp)
    oac_optical_test(optical-ownership tests/ownership.cpp src/ownership.cpp)
    oac_optical_test(optical-volumes tests/volumes.cpp src/volumes.cpp)
endif()
