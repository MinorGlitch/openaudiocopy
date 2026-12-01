"""Secure measures each boundary three times and settles on one sector."""

import logging

import pytest

from openaudiocopy.core.layout.discovery import _settled_boundary

# Track 3, INDEX 00.
PREGAP_ORDINAL = 300


def test_a_single_measurement_is_taken_as_it_is() -> None:
    assert _settled_boundary([(1000, True)], PREGAP_ORDINAL) == (1000, True)
    assert _settled_boundary([(1000, False)], PREGAP_ORDINAL) == (1000, False)


def test_three_agreeing_measurements_are_taken() -> None:
    measurements = [(1000, True), (1000, True), (1000, True)]

    assert _settled_boundary(measurements, PREGAP_ORDINAL) == (1000, True)


@pytest.mark.parametrize(
    "measurements",
    [
        [(1000, True), (1000, True), (1007, True)],
        [(1007, True), (1000, True), (1000, True)],
        [(993, True), (1000, True), (1000, True)],
    ],
)
def test_two_agreeing_measurements_outvote_the_third(
    measurements: list[tuple[int, bool]], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        settled = _settled_boundary(measurements, PREGAP_ORDINAL)

    assert settled == (1000, True)
    assert not caplog.records


def test_three_different_measurements_take_the_latest_and_warn(
    caplog: pytest.LogCaptureFixture,
) -> None:
    measurements = [(1000, True), (1007, True), (993, True)]

    with caplog.at_level(logging.WARNING):
        settled = _settled_boundary(measurements, PREGAP_ORDINAL)

    assert settled == (1007, True)
    assert [record.getMessage() for record in caplog.records] == [
        "Track 03 INDEX 00: repeated measurements found sectors 1000, 1007, 993; "
        "using the latest, 1007"
    ]


def test_the_sector_is_exact_only_if_every_measurement_of_it_was() -> None:
    # A boundary sector that gave no position in one of the measurements.
    measurements = [(1000, True), (1000, False), (1007, True)]

    assert _settled_boundary(measurements, PREGAP_ORDINAL) == (1000, False)
