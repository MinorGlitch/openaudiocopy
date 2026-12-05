cmake_minimum_required(VERSION 3.20)
project(openaudiocopy_writer LANGUAGES C CXX)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
# nlohmann/json is the Git submodule vendor/json, at its release tag.
if(NOT EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/vendor/json/single_include/nlohmann/json.hpp")
    message(FATAL_ERROR "vendor/json is empty: run git submodule update --init --recursive")
endif()
find_package(Threads REQUIRED)
option(OAC_WRITER_TESTS "Build native writer contract tests" OFF)
if(OAC_WRITER_TESTS)
    enable_testing()
    find_package(Python3 REQUIRED COMPONENTS Interpreter)
    add_executable(writer-lifecycle-tests
        src/main.cpp src/common.cpp src/raw_image.cpp tests/recorder_lifecycle.cpp)
    target_include_directories(writer-lifecycle-tests PRIVATE vendor/json/single_include src)
    target_link_libraries(writer-lifecycle-tests PRIVATE Threads::Threads)
    add_test(NAME writer-parent-disconnect
        COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/tests/parent_disconnect.py"
        "$<TARGET_FILE:writer-lifecycle-tests>")
    set_tests_properties(writer-parent-disconnect PROPERTIES TIMEOUT 30)
    add_executable(writer-mmc-tests tests/mmc_contract.cpp src/mmc.cpp src/common.cpp)
    target_include_directories(writer-mmc-tests PRIVATE vendor/json/single_include src)
    target_link_libraries(writer-mmc-tests PRIVATE Threads::Threads)
    add_test(NAME writer-mmc-contract COMMAND writer-mmc-tests)
    add_executable(writer-raw-tests tests/raw_writer_contract.cpp src/raw_writer.cpp
        src/raw_image.cpp src/mmc.cpp src/common.cpp)
    target_include_directories(writer-raw-tests PRIVATE vendor/json/single_include src)
    target_link_libraries(writer-raw-tests PRIVATE Threads::Threads)
    add_test(NAME writer-raw-contract COMMAND writer-raw-tests)
endif()
if(OAC_WRITER_TESTS AND APPLE)
    add_executable(writer-macos-tests tests/macos_production.cpp src/common.cpp)
    target_include_directories(writer-macos-tests PRIVATE vendor/json/single_include src)
    target_link_libraries(writer-macos-tests PRIVATE "-framework DiscRecording" "-framework CoreFoundation" "-framework IOKit")
    add_test(NAME writer-macos-production COMMAND writer-macos-tests "${CMAKE_CURRENT_BINARY_DIR}/production.pcm")
elseif(OAC_WRITER_TESTS AND WIN32)
    add_executable(writer-windows-tests tests/windows_capabilities.cpp src/mmc.cpp src/common.cpp
        src/raw_image.cpp)
    target_include_directories(writer-windows-tests PRIVATE vendor/json/single_include src)
    target_link_libraries(writer-windows-tests PRIVATE ole32 oleaut32)
    add_test(NAME writer-windows-capabilities COMMAND writer-windows-tests)
endif()
# The session renderer and the MMC raw writer are the same on every platform.
add_executable(oac-disc-writer src/main.cpp src/common.cpp src/raw_image.cpp
    src/mmc.cpp src/raw_writer.cpp)
target_include_directories(oac-disc-writer PRIVATE vendor/json/single_include)
if(APPLE)
    target_sources(oac-disc-writer PRIVATE src/macos.cpp src/macos_scsi.cpp)
    target_link_libraries(oac-disc-writer PRIVATE "-framework DiscRecording" "-framework CoreFoundation"
        "-framework IOKit")
elseif(WIN32)
    target_sources(oac-disc-writer PRIVATE src/windows.cpp src/windows_devices.cpp src/windows_stream.cpp)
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
    set_target_properties(libburn PROPERTIES IMPORTED_LOCATION "${LIBBURN_SOURCE}/libburn/.libs/libburn.a")
    add_dependencies(libburn libburn_build)
    target_sources(oac-disc-writer PRIVATE src/linux.cpp src/linux_device.cpp
        src/linux_scsi.cpp src/libburn.cpp)
    target_include_directories(oac-disc-writer PRIVATE "${LIBBURN_SOURCE}")
    target_link_libraries(oac-disc-writer PRIVATE libburn)
endif()
target_link_libraries(oac-disc-writer PRIVATE Threads::Threads)
if(MSVC)
    target_compile_options(oac-disc-writer PRIVATE /W4 /EHsc /utf-8)
else()
    target_compile_options(oac-disc-writer PRIVATE -Wall -Wextra -Wpedantic)
endif()
install(TARGETS oac-disc-writer RUNTIME DESTINATION openaudiocopy_writer/bin COMPONENT runtime)
install(FILES vendor/json/LICENSE.MIT DESTINATION openaudiocopy_writer/licenses COMPONENT runtime)
install(FILES vendor/libburn-COPYING DESTINATION openaudiocopy_writer/licenses RENAME COPYING.libburn COMPONENT runtime)
install(FILES LICENSE DESTINATION openaudiocopy_writer/licenses COMPONENT runtime)
