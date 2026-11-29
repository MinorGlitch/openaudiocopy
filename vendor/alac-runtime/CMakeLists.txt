cmake_minimum_required(VERSION 3.24)
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
project(OpenAudioCopyAlac LANGUAGES C CXX)
include(FetchContent)

# Build only refalac, which uses the open Apple ALAC codec. The qaac target
# requires Apple's AAC implementation and is not built or distributed here.
set(CMAKE_DISABLE_FIND_PACKAGE_ALSA ON CACHE BOOL "" FORCE)
FetchContent_Declare(qaac
    URL "${CMAKE_CURRENT_SOURCE_DIR}/upstream/qaac-db75653e610ca41e239b4259ea667bd90e648440.tar.gz"
    URL_HASH SHA256=5f67f175a12c13b3d1489a6ef58c4ff0e609e5d836107e81c9d90fd4e4d50355
    DOWNLOAD_EXTRACT_TIMESTAMP TRUE)
FetchContent_MakeAvailable(qaac)

if(MSVC)
    # libsoundio's atomics need C++ under MSVC. Upstream passes /TP, but the
    # Visual Studio generator still compiled these .c files as C.
    get_target_property(soundio_sources libsoundio SOURCES)
    list(TRANSFORM soundio_sources PREPEND "${qaac_SOURCE_DIR}/")
    set_source_files_properties(${soundio_sources}
        TARGET_DIRECTORY libsoundio PROPERTIES LANGUAGE CXX)
endif()

set_target_properties(refalac PROPERTIES OUTPUT_NAME refalac)
install(TARGETS refalac RUNTIME DESTINATION openaudiocopy_alac/bin COMPONENT runtime)
install(DIRECTORY licenses/ DESTINATION openaudiocopy_alac/licenses COMPONENT runtime)
