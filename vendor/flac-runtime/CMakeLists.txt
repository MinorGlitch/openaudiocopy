cmake_minimum_required(VERSION 3.24)
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
project(OpenAudioCopyFlac LANGUAGES C CXX)
include(FetchContent)
set(BUILD_SHARED_LIBS OFF CACHE BOOL "" FORCE)
set(BUILD_CXXLIBS OFF CACHE BOOL "" FORCE)
set(BUILD_PROGRAMS ON CACHE BOOL "" FORCE)
set(BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
set(BUILD_TESTING OFF CACHE BOOL "" FORCE)
set(BUILD_DOCS OFF CACHE BOOL "" FORCE)
set(WITH_OGG OFF CACHE BOOL "" FORCE)
set(INSTALL_MANPAGES OFF CACHE BOOL "" FORCE)
set(INSTALL_PKGCONFIG_MODULES OFF CACHE BOOL "" FORCE)
set(INSTALL_CMAKE_CONFIG_MODULE OFF CACHE BOOL "" FORCE)
# FLAC 1.5.0 is the Git submodule upstream/flac, at its release tag.
if(NOT EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/upstream/flac/CMakeLists.txt")
    message(FATAL_ERROR "upstream/flac is empty: run git submodule update --init --recursive")
endif()
# FLAC names its version after the Git tag when it can see one, and after the
# commit hash when it cannot, as in CI's tagless submodule checkout. The app
# accepts only release versions, so the build ignores Git and always reports
# the release number from FLAC's own project version.
set(HAVE_GIT FALSE CACHE INTERNAL "FLAC's version comes from its release number")
FetchContent_Declare(flac SOURCE_DIR "${CMAKE_CURRENT_SOURCE_DIR}/upstream/flac")
FetchContent_MakeAvailable(flac)
install(TARGETS flacapp metaflac
    RUNTIME DESTINATION openaudiocopy_flac/bin COMPONENT runtime)
install(FILES "${flac_SOURCE_DIR}/COPYING.Xiph" "${flac_SOURCE_DIR}/COPYING.GPL"
    DESTINATION openaudiocopy_flac/licenses COMPONENT runtime)
