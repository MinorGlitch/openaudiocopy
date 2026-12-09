cmake_minimum_required(VERSION 3.20)
project(openaudiocopy_writer LANGUAGES C CXX)
# No C++20 modules: skip dependency scanning, which only GCC-style tools understand.
set(CMAKE_CXX_SCAN_FOR_MODULES OFF)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

option(OAC_WRITER_PROGRAM "Build the writer program" ON)
option(OAC_NATIVE_TESTS "Build the native writer contract tests" OFF)
option(OAC_SANITIZE "Instrument the writer code and its tests with address and undefined-behavior checks" OFF)
if(OAC_SANITIZE AND OAC_WRITER_PROGRAM)
    message(FATAL_ERROR "OAC_SANITIZE instruments the native tests; configure with -DOAC_WRITER_PROGRAM=OFF")
endif()

# The same warning set as the other first-party native packages. Configure with
# -DCMAKE_COMPILE_WARNING_AS_ERROR=ON to make them errors.
function(oac_warnings target)
    if(MSVC)
        target_compile_options(${target} PRIVATE /W4 /EHsc /utf-8)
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

# nlohmann/json is the Git submodule vendor/json, at its release tag.
if(NOT EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/vendor/json/single_include/nlohmann/json.hpp")
    message(FATAL_ERROR "vendor/json is empty: run git submodule update --init --recursive")
endif()
find_package(Threads REQUIRED)

# The session renderer and the MMC raw writer are the same on every platform.
add_library(oac_writer_core STATIC src/common.cpp src/raw_image.cpp src/mmc.cpp src/raw_writer.cpp)
target_include_directories(oac_writer_core PUBLIC src)
target_include_directories(oac_writer_core SYSTEM PUBLIC vendor/json/single_include)
target_link_libraries(oac_writer_core PUBLIC Threads::Threads)
oac_warnings(oac_writer_core)
oac_sanitize(oac_writer_core)

# The program that runs under the application. Sanitized builds hold only the
# tests, which compile the program's sources they exercise themselves.
if(OAC_WRITER_PROGRAM)
    add_executable(oac-disc-writer src/main.cpp)
    target_link_libraries(oac-disc-writer PRIVATE oac_writer_core)
    oac_warnings(oac-disc-writer)
    if(APPLE)
        target_sources(oac-disc-writer PRIVATE src/macos.cpp src/macos_scsi.cpp)
        target_link_libraries(oac-disc-writer PRIVATE "-framework DiscRecording"
            "-framework CoreFoundation" "-framework IOKit")
    elseif(WIN32)
        target_sources(oac-disc-writer PRIVATE src/windows.cpp src/windows_devices.cpp
            src/windows_stream.cpp)
        target_link_libraries(oac-disc-writer PRIVATE ole32 oleaut32 uuid setupapi)
    else()
        include(ExternalProject)
        set(LIBBURN_SOURCE "${CMAKE_CURRENT_BINARY_DIR}/libburn-source")
        ExternalProject_Add(libburn_build
            URL "${CMAKE_CURRENT_SOURCE_DIR}/vendor/libburn-1.5.8.tar.gz"
            URL_HASH SHA256=8e24dd99f5b7cafbecf0116d61b619ee89098e20263e6f47c793aaf4a98d6473
            SOURCE_DIR "${LIBBURN_SOURCE}"
            BUILD_IN_SOURCE TRUE
            CONFIGURE_COMMAND <SOURCE_DIR>/configure --disable-shared --enable-static --disable-libcdio
            BUILD_COMMAND make libburn/libburn.la
            INSTALL_COMMAND ""
            BUILD_BYPRODUCTS "${LIBBURN_SOURCE}/libburn/.libs/libburn.a"
        )
        add_library(libburn STATIC IMPORTED)
        set_target_properties(libburn PROPERTIES
            IMPORTED_LOCATION "${LIBBURN_SOURCE}/libburn/.libs/libburn.a")
        add_dependencies(libburn libburn_build)
        target_sources(oac-disc-writer PRIVATE src/linux.cpp src/linux_device.cpp
            src/linux_scsi.cpp src/libburn.cpp)
        target_include_directories(oac-disc-writer SYSTEM PRIVATE "${LIBBURN_SOURCE}")
        target_link_libraries(oac-disc-writer PRIVATE libburn)
    endif()

    install(TARGETS oac-disc-writer RUNTIME DESTINATION openaudiocopy_writer/bin COMPONENT runtime)
    install(FILES vendor/json/LICENSE.MIT DESTINATION openaudiocopy_writer/licenses COMPONENT runtime)
    install(FILES vendor/libburn-COPYING DESTINATION openaudiocopy_writer/licenses
        RENAME COPYING.libburn COMPONENT runtime)
    install(FILES LICENSE DESTINATION openaudiocopy_writer/licenses COMPONENT runtime)
endif()

if(OAC_NATIVE_TESTS)
    enable_testing()

    function(oac_writer_test name)
        add_executable(${name} ${ARGN})
        target_link_libraries(${name} PRIVATE oac_writer_core)
        oac_warnings(${name})
        oac_sanitize(${name})
    endfunction()

    # A simulated recorder drives the production entry point.
    oac_writer_test(writer-lifecycle-tests src/main.cpp tests/recorder_lifecycle.cpp)
    find_package(Python3 REQUIRED COMPONENTS Interpreter)
    add_test(NAME writer-parent-disconnect
        COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/tests/parent_disconnect.py"
        "$<TARGET_FILE:writer-lifecycle-tests>")
    set_tests_properties(writer-parent-disconnect PROPERTIES TIMEOUT 30)
    oac_sanitizer_runtime(writer-parent-disconnect)

    oac_writer_test(writer-mmc-tests tests/mmc_contract.cpp)
    add_test(NAME writer-mmc-contract COMMAND writer-mmc-tests)
    oac_sanitizer_runtime(writer-mmc-contract)
    oac_writer_test(writer-raw-tests tests/raw_writer_contract.cpp)
    add_test(NAME writer-raw-contract COMMAND writer-raw-tests)
    oac_sanitizer_runtime(writer-raw-contract)

    if(APPLE)
        oac_writer_test(writer-macos-tests tests/macos_production.cpp src/macos_scsi.cpp)
        target_link_libraries(writer-macos-tests PRIVATE
            "-framework DiscRecording" "-framework CoreFoundation" "-framework IOKit")
        add_test(NAME writer-macos-production
            COMMAND writer-macos-tests "${CMAKE_CURRENT_BINARY_DIR}/production.pcm")
    elseif(WIN32)
        oac_writer_test(writer-windows-tests tests/windows_capabilities.cpp)
        target_link_libraries(writer-windows-tests PRIVATE ole32 oleaut32)
        add_test(NAME writer-windows-capabilities COMMAND writer-windows-tests)
        oac_sanitizer_runtime(writer-windows-capabilities)
    endif()
endif()
