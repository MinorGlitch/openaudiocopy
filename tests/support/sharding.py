"""Run one share of the suite, so a slow platform can split it across CI jobs."""

import zlib

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--shard",
        default="1/1",
        help="Run share INDEX of COUNT, e.g. 2/3. Whole test files are assigned.",
    )


def _shard(text: str) -> tuple[int, int]:
    index, separator, count = text.partition("/")
    if not separator or not index.isdigit() or not count.isdigit():
        raise pytest.UsageError(f"--shard expects INDEX/COUNT, not {text!r}")

    shard = (int(index), int(count))
    if not 1 <= shard[0] <= shard[1]:
        raise pytest.UsageError(f"--shard {text}: INDEX must be 1..COUNT")
    return shard


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    index, count = _shard(config.getoption("--shard"))
    if count == 1:
        return

    # A file's share comes from its path alone, so every job, worker and platform
    # agrees on it and the shares together cover the suite exactly once.
    selected = []
    deselected = []
    for item in items:
        path = item.path.relative_to(config.rootpath).as_posix()
        if zlib.crc32(path.encode()) % count == index - 1:
            selected.append(item)
        else:
            deselected.append(item)

    config.hook.pytest_deselected(items=deselected)
    items[:] = selected
