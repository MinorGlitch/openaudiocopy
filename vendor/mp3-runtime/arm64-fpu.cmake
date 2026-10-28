# AArch64 requires floating-point support. Upstream's host probe reports false
# on Linux arm64, selecting incompatible fixed-point code for its NEON decoder.
# This only changes configure-time target detection, not codec implementation.
set(path "${SOURCE_DIR}/ports/cmake/src/CMakeLists.txt")
file(READ "${path}" source)
set(before "if(WIN32 OR (ARCH_IS_ARM64 AND APPLE))")
set(after "if(WIN32 OR ARCH_IS_ARM64)")
string(FIND "${source}" "${before}" position)
if(position EQUAL -1)
    message(FATAL_ERROR "mpg123 FPU configuration no longer matches the reviewed source")
endif()
string(REPLACE "${before}" "${after}" source "${source}")
file(WRITE "${path}" "${source}")
