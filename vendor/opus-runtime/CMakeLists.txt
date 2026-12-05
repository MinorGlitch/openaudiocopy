cmake_minimum_required(VERSION 3.24)
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
project(OpenAudioCopyOpus LANGUAGES C)
include(FetchContent)
set(BUILD_SHARED_LIBS OFF CACHE BOOL "" FORCE)
set(BUILD_TESTING OFF CACHE BOOL "" FORCE)
set(INSTALL_DOCS OFF CACHE BOOL "" FORCE)
set(OPUS_BUILD_TESTING OFF CACHE BOOL "" FORCE)
set(OPUS_BUILD_PROGRAMS OFF CACHE BOOL "" FORCE)
set(OPUS_INSTALL_PKG_CONFIG_MODULE OFF CACHE BOOL "" FORCE)
set(OPUS_INSTALL_CMAKE_CONFIG_MODULE OFF CACHE BOOL "" FORCE)

# libogg 1.3.6 is the Git submodule upstream/ogg, at its release tag. The
# others are release archives: their autotools files and Opus's model data are
# not in Git.
if(NOT EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/upstream/ogg/CMakeLists.txt")
    message(FATAL_ERROR "upstream/ogg is empty: run git submodule update --init --recursive")
endif()
FetchContent_Declare(ogg SOURCE_DIR "${CMAKE_CURRENT_SOURCE_DIR}/upstream/ogg")
FetchContent_Declare(opus
    URL "${CMAKE_CURRENT_SOURCE_DIR}/upstream/opus-1.6.1.tar.gz"
    URL_HASH SHA256=6ffcb593207be92584df15b32466ed64bbec99109f007c82205f0194572411a1
    DOWNLOAD_EXTRACT_TIMESTAMP TRUE)
FetchContent_Declare(opusenc_lib
    URL "${CMAKE_CURRENT_SOURCE_DIR}/upstream/libopusenc-0.3.tar.gz"
    URL_HASH SHA256=f616d3aff9b2034547894ccb8ab56c36cf1a4acb0d922c5d7119f97bbe58642c
    DOWNLOAD_EXTRACT_TIMESTAMP TRUE)
FetchContent_Declare(opusfile
    URL "${CMAKE_CURRENT_SOURCE_DIR}/upstream/opusfile-0.12.tar.gz"
    URL_HASH SHA256=118d8601c12dd6a44f52423e68ca9083cc9f2bfe72da7a8c1acb22a80ae3550b
    DOWNLOAD_EXTRACT_TIMESTAMP TRUE)
FetchContent_Declare(opus_tools
    URL "${CMAKE_CURRENT_SOURCE_DIR}/upstream/opus-tools-0.2.tar.gz"
    URL_HASH SHA256=b4e56cb00d3e509acfba9a9b627ffd8273b876b4e2408642259f6da28fa0ff86
    DOWNLOAD_EXTRACT_TIMESTAMP TRUE)
FetchContent_MakeAvailable(ogg opus opusenc_lib opusfile opus_tools)

# Match upstream's library source sets. HTTP support stays disabled: the app
# owns network access, and these tools only receive local audio files.
add_library(oac_opusenc STATIC
    "${opusenc_lib_SOURCE_DIR}/src/ogg_packer.c"
    "${opusenc_lib_SOURCE_DIR}/src/opus_header.c"
    "${opusenc_lib_SOURCE_DIR}/src/opusenc.c"
    "${opusenc_lib_SOURCE_DIR}/src/picture.c"
    "${opusenc_lib_SOURCE_DIR}/src/resample.c"
    "${opusenc_lib_SOURCE_DIR}/src/unicode_support.c")
target_include_directories(oac_opusenc PUBLIC "${opusenc_lib_SOURCE_DIR}/include")
target_compile_definitions(oac_opusenc PRIVATE
    OPE_BUILD OUTSIDE_SPEEX RANDOM_PREFIX=libopusenc RESAMPLE_FULL_SINC_TABLE
    OPUS_HAVE_OPUS_PROJECTION_H PACKAGE_NAME="libopusenc" PACKAGE_VERSION="0.3")
target_link_libraries(oac_opusenc PUBLIC opus)

add_library(oac_opusfile STATIC
    "${opusfile_SOURCE_DIR}/src/info.c"
    "${opusfile_SOURCE_DIR}/src/internal.c"
    "${opusfile_SOURCE_DIR}/src/opusfile.c"
    "${opusfile_SOURCE_DIR}/src/stream.c"
    "${opusfile_SOURCE_DIR}/src/http.c")
target_include_directories(oac_opusfile PUBLIC "${opusfile_SOURCE_DIR}/include")
target_compile_definitions(oac_opusfile PRIVATE OP_HAVE_LRINTF)
target_link_libraries(oac_opusfile PUBLIC opus ogg)

set(ENCODER_SOURCES opus_header opusenc picture audio-in diag_range flac)
set(DECODER_SOURCES opus_header wav_io wave_out opusdec resample diag_range)
list(TRANSFORM ENCODER_SOURCES PREPEND "${opus_tools_SOURCE_DIR}/src/")
list(TRANSFORM ENCODER_SOURCES APPEND ".c")
list(TRANSFORM DECODER_SOURCES PREPEND "${opus_tools_SOURCE_DIR}/src/")
list(TRANSFORM DECODER_SOURCES APPEND ".c")
add_executable(opusenc ${ENCODER_SOURCES})
add_executable(opusdec ${DECODER_SOURCES})
target_link_libraries(opusenc PRIVATE oac_opusenc ogg)
target_link_libraries(opusdec PRIVATE oac_opusfile)
target_compile_definitions(opusdec PRIVATE
    OUTSIDE_SPEEX RANDOM_PREFIX=opustools RESAMPLE_FULL_SINC_TABLE)

foreach(target opusenc opusdec)
    target_include_directories(${target} PRIVATE
        "${opus_tools_SOURCE_DIR}/src" "${opus_tools_SOURCE_DIR}/win32")
    target_compile_definitions(${target} PRIVATE
        PACKAGE_NAME="opus-tools" PACKAGE_VERSION="0.2"
        HAVE_INTTYPES_H HAVE_LRINTF HAVE_FMINF HAVE_FMAXF)
    if(WIN32)
        target_sources(${target} PRIVATE
            "${opus_tools_SOURCE_DIR}/win32/unicode_support.c"
            "${opus_tools_SOURCE_DIR}/share/getopt.c"
            "${opus_tools_SOURCE_DIR}/share/getopt1.c")
        target_include_directories(${target} PRIVATE "${opus_tools_SOURCE_DIR}/include")
        target_link_libraries(${target} PRIVATE winmm shell32)
    endif()
endforeach()

foreach(target oac_opusenc oac_opusfile opusenc opusdec)
    set_target_properties(${target} PROPERTIES C_STANDARD 99 C_STANDARD_REQUIRED ON)
    if(MSVC)
        target_compile_definitions(${target} PRIVATE _CRT_SECURE_NO_WARNINGS
            _CRT_NONSTDC_NO_DEPRECATE)
    else()
        target_link_libraries(${target} PRIVATE m)
    endif()
endforeach()

install(TARGETS opusenc opusdec
    RUNTIME DESTINATION openaudiocopy_opus/bin COMPONENT runtime)
foreach(component ogg opus opusenc_lib opusfile opus_tools)
    install(FILES "${${component}_SOURCE_DIR}/COPYING"
        DESTINATION openaudiocopy_opus/licenses
        RENAME "COPYING.${component}" COMPONENT runtime)
endforeach()
