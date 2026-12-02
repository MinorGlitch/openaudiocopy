"""Text in the Windows ANSI code page, converted as EAC converts its CUE sheets."""

import sys

# EAC writes "." for any character the code page cannot hold.
DEFAULT_CHARACTER = "."
# The code page used where the system has none: Windows-1252, Western European.
PORTABLE_CODE_PAGE = 1252
UTF8_CODE_PAGE = 65001


def ansi_code_page() -> int:
    """The system's ANSI code page on Windows, Windows-1252 elsewhere."""
    if sys.platform == "win32":
        import ctypes

        # This branch runs only on Windows; other type stubs omit WinDLL.
        # pyrefly: ignore [missing-attribute]
        kernel = ctypes.WinDLL("kernel32")
        return int(kernel.GetACP())
    return PORTABLE_CODE_PAGE


def code_page_name(code_page: int) -> str:
    if code_page == PORTABLE_CODE_PAGE:
        return "Windows-1252"
    return f"code page {code_page}"


def ansi_text(text: str, code_page: int) -> str:
    """The text as the code page stores it.

    Characters the code page lacks become ".". On Windows the conversion is
    WideCharToMultiByte with EAC's arguments, which also maps some characters
    to similar ones (best fit). Elsewhere only the replacement is applied.
    """
    if not text or code_page == UTF8_CODE_PAGE:
        return text
    if sys.platform == "win32" and code_page == ansi_code_page():
        return _windows_ansi(text).decode(f"cp{code_page}")

    codec = f"cp{code_page}"
    characters = []
    for character in text:
        try:
            character.encode(codec)
        except UnicodeEncodeError:
            character = DEFAULT_CHARACTER
        characters.append(character)
    return "".join(characters)


def _windows_ansi(text: str) -> bytes:
    import ctypes
    from ctypes import wintypes

    # This branch runs only on Windows; other type stubs omit WinDLL.
    # pyrefly: ignore [missing-attribute]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    convert = kernel.WideCharToMultiByte
    convert.argtypes = [
        wintypes.UINT,
        wintypes.DWORD,
        wintypes.LPCWSTR,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.POINTER(wintypes.BOOL),
    ]
    convert.restype = ctypes.c_int

    # CP_ACP with no flags: EAC's call, best-fit mapping included.
    units = len(text.encode("utf-16-le")) // 2
    default = DEFAULT_CHARACTER.encode("ascii")
    used = wintypes.BOOL(False)
    size = convert(0, 0, text, units, None, 0, default, ctypes.byref(used))
    if size <= 0:
        # pyrefly: ignore [missing-attribute]
        raise OSError(ctypes.get_last_error(), "Text cannot be converted to ANSI")

    buffer = ctypes.create_string_buffer(size)
    written = convert(0, 0, text, units, buffer, size, default, ctypes.byref(used))
    if written != size:
        # pyrefly: ignore [missing-attribute]
        raise OSError(ctypes.get_last_error(), "Text cannot be converted to ANSI")
    return buffer.raw[:written]
