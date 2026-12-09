# Native code checks

OpenAudioCopy has three first-party C++ packages under `native/`:

| Package | Builds on | Contents |
| --- | --- | --- |
| `audio-kernels` | every platform | PCM, AccurateRip, loudness, spectral and CTDB repair arithmetic |
| `disc-writer` | every platform | the CD writing helper and its recorder backends |
| `optical-access` | macOS | the macOS optical drive adapter |

Code under each package's `vendor/` folder is upstream code. The checks below
never format or analyze it, and its warnings never fail a build.

## Running the checks

```sh
uv run python scripts/check_native.py
```

This runs every step that the current platform supports. Name steps to run only
those:

- `format` checks the style in `native/.clang-format`. Add `--fix` to rewrite
  the files.
- `build` configures each package with CMake and Ninja, treats warnings as
  errors, builds it and runs its tests through CTest.
- `tidy` runs clang-tidy with `native/.clang-tidy` on every compiled
  first-party source, using the build's compile commands.
- `sanitize` builds each package's tests with the address and
  undefined-behavior sanitizers and runs them. MSVC has only the address
  sanitizer, so Windows runs that one.

`uv run python scripts/check.py native` runs the same checks, and
`scripts/check.py` with no part includes them. CI runs `check_native.py
--require-sanitizers` on Linux, macOS and Windows. Locally, a compiler without
the sanitizer runtimes skips the `sanitize` step with a message.

clang-format, clang-tidy, CMake, Ninja and pybind11 come from the project's dev
dependencies, so `uv sync` installs them. A C and C++ compiler is the only
system requirement. Builds go to `build/native/`.

## Platform coverage

Windows has no clang-tidy step, because its Visual Studio build writes no
compile commands. The optical package and the macOS and Windows
writer backends build only on their own platform, so only CI on that platform
checks them.

## Package conventions

Each package's `CMakeLists.txt` follows the same pattern:

- One `oac_warnings()` function applies the shared warning set: `-Wall -Wextra
  -Wpedantic -Wconversion`, or `/W4` with MSVC. The `build` step configures with
  `CMAKE_COMPILE_WARNING_AS_ERROR`. The `sanitize` step does not, because GCC's
  instrumentation adds false warnings, some inside the standard library.
- Vendored include directories are `SYSTEM` includes, and vendored libraries set
  `COMPILE_WARNING_AS_ERROR OFF`.
- `OAC_NATIVE_TESTS` builds the package's tests and registers them with CTest.
- C++20 module scanning is off; no package uses modules.
- `OAC_SANITIZE` instruments the tests and the first-party code they link, with
  one `oac_sanitize()` function. The sanitized build holds only the tests,
  so it needs the package's shipped product turned off: `OAC_PYTHON_MODULE=OFF` for the audio kernels and the optical package,
  `OAC_WRITER_PROGRAM=OFF` for the writer. On Windows, `oac_sanitizer_runtime()`
  puts MSVC's sanitizer DLL on each test's `PATH`.
- The audio kernels keep their arithmetic in a static library that both the
  Python module and the tests link.

In the C++ itself:

- Every CD sample is read through `samples.hpp`.
- The CTDB field arithmetic lives once, in `field.hpp`.
- The writer's CD time constants (`sectors_per_minute`, `msf_cycle` and
  `last_address`) are in `writer.hpp`.
- Cleanup that must not replace an error already being handled goes through
  `best_effort()`.
