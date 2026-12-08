cmake_minimum_required(VERSION 3.24)
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
project(OpenAudioCopyAlac LANGUAGES C CXX)
include(FetchContent)

# Build only refalac, which uses the open Apple ALAC codec. The qaac target
# requires Apple's AAC implementation and is not built or distributed here.
set(CMAKE_DISABLE_FIND_PACKAGE_ALSA ON CACHE BOOL "" FORCE)
# qaac is the Git submodule upstream/qaac, at the pinned commit.
if(NOT EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/upstream/qaac/CMakeLists.txt")
    message(FATAL_ERROR "upstream/qaac is empty: run git submodule update --init --recursive")
endif()
FetchContent_Declare(qaac SOURCE_DIR "${CMAKE_CURRENT_SOURCE_DIR}/upstream/qaac")
FetchContent_MakeAvailable(qaac)

if(MSVC)
    # libsoundio's atomics need C++ under MSVC. Upstream passes /TP, but the
    # Visual Studio generator still compiled these .c files as C.
    get_target_property(soundio_sources libsoundio SOURCES)
    list(TRANSFORM soundio_sources PREPEND "${qaac_SOURCE_DIR}/")
    set_source_files_properties(${soundio_sources}
        TARGET_DIRECTORY libsoundio PROPERTIES LANGUAGE CXX)
    # Windows is little-endian on every processor. libsoundio's endian.h
    # recognises MSVC's x86 macros but not arm64's, and accepts this one.
    target_compile_definitions(libsoundio PUBLIC _LITTLE_ENDIAN)
endif()

set_target_properties(refalac PROPERTIES OUTPUT_NAME refalac)
install(TARGETS refalac RUNTIME DESTINATION openaudiocopy_alac/bin COMPONENT runtime)
install(DIRECTORY licenses/ DESTINATION openaudiocopy_alac/licenses COMPONENT runtime)
