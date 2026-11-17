"""Locate unique word-aligned fragments within explicit original-word bounds."""

from openaudiocopy.core.control import CancellationToken


def find_word_fragment(
    pcm: bytes,
    key: bytes,
    cancel: CancellationToken,
    *,
    start: int = 0,
    stop: int | None = None,
    flags: bytes | None = None,
) -> int | None:
    """Return one matching start in [start, stop), or refuse ambiguity.

    Flags, when supplied, restrict matches to clean original words. Omitting
    them counts every occurrence, including flagged repetitions. Bounds name
    possible fragment starts, not the final word of the fragment.
    """
    cancel.check()
    if not key or len(key) % 2:
        return None
    words = len(key) // 2
    end = len(pcm) // 2 - words + 1
    if stop is not None:
        end = min(end, stop)
    cursor = max(0, start) * 2
    found = None

    while cursor < end * 2:
        cancel.check()
        match = pcm.find(key, cursor, (end - 1) * 2 + len(key))
        if match < 0:
            break
        cursor = match + 1
        if match % 2:
            continue
        first = match // 2
        if flags is not None and any(flags[first : first + words]):
            continue
        if found is not None:
            return None
        found = first
    return found
