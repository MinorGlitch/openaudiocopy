"""Offsets/AccurateRip: read offset detection and the online lookups."""

from openaudiocopy.application.offsets import detect_read_offset, lookup_offset
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.verification.accuraterip.disc import (
    disc_id,
    verification_unavailable_reason,
)
from openaudiocopy.core.verification.lookup import LookupStatus
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode

from ..context import CheckContext
from ..model import DriveTest, Group, NotSupported, Outcome, Status


def detect_offset(context: CheckContext, cancel: CancellationToken) -> Outcome:
    """EAC's Detect read sample offset: overread check, then the CD's offset.

    An offset test CD is measured without the internet; another CD needs
    AccurateRip, which is asked only with online lookups on.
    """
    drive = context.require_drive(cancel)
    provider = AccurateRipProvider(context.resources())
    record = context.offset_record()
    if context.online and record.published_frames is None:
        # A drive set to its published offset can confirm it with one CD
        # whose pressings include it, as in OpenAudioCopy.
        context.log("Looking up the drive's published offset")
        context.offset = lookup_offset(
            record, provider, cancel, FetchMode.ONLINE
        ).record
    detection = detect_read_offset(
        drive,
        context.offset_record(),
        provider,
        cancel,
        context.fetch_mode,
        album="",
        progress=context.log,
    )

    facts = {
        "overread": detection.overread.text,
        "found_cd": detection.found_cd,
        "offset": detection.offset,
        "combined": detection.combined,
        "write_offset": detection.write_offset,
        "detail": detection.detail,
    }
    overread = f"Overread: {detection.overread.text}"
    if detection.offset is None:
        return Outcome(
            Status.SKIPPED,
            f"{overread}; no offset from this CD: {detection.detail}",
            facts,
        )

    context.read_offset = detection.read_to_apply
    context.offset = detection.record
    detail = f"{overread}; {detection.found_cd}: offset {detection.offset:+d}"
    if detection.combined:
        detail += " (combined read/write)"
    return Outcome(Status.PASSED, detail, facts)


def published_offset(context: CheckContext, cancel: CancellationToken) -> Outcome:
    context.require_online()
    provider = AccurateRipProvider(context.resources())
    update = lookup_offset(context.offset_record(), provider, cancel, FetchMode.ONLINE)
    context.offset = update.record
    facts = {
        "model": update.record.identity.model,
        "published": update.record.published_frames,
        "confirmations": update.record.published_confirmations,
        "detail": update.detail,
    }
    if update.record.published_frames is None:
        return Outcome(Status.SKIPPED, update.detail, facts)
    return Outcome(Status.PASSED, update.detail, facts)


def accuraterip_lookup(context: CheckContext, cancel: CancellationToken) -> Outcome:
    context.require_online()
    drive = context.require_drive(cancel)
    if reason := verification_unavailable_reason(drive.layout):
        raise NotSupported(reason)

    provider = AccurateRipProvider(context.resources())
    snapshot = provider.lookup(disc_id(drive.layout), cancel, FetchMode.ONLINE)
    facts = {"status": snapshot.status.value, "detail": snapshot.detail}
    if snapshot.status == LookupStatus.AVAILABLE:
        return Outcome(Status.PASSED, snapshot.detail, facts)
    return Outcome(Status.SKIPPED, snapshot.detail, facts)


def ctdb_lookup(context: CheckContext, cancel: CancellationToken) -> Outcome:
    context.require_online()
    drive = context.require_drive(cancel)
    provider = CTDBProvider(context.resources())
    try:
        snapshot = provider.lookup(drive.layout, cancel, FetchMode.ONLINE)
    except ValueError as error:
        # CTDB cannot verify some discs' audio, such as one too short.
        raise NotSupported(str(error)) from error
    facts = {"status": snapshot.status.value, "detail": snapshot.detail}
    if snapshot.status == LookupStatus.AVAILABLE:
        return Outcome(Status.PASSED, snapshot.detail, facts)
    return Outcome(Status.SKIPPED, snapshot.detail, facts)


TESTS = (
    DriveTest(
        key="detect-offset",
        group=Group.OFFSETS,
        name="Detect read offset",
        description=(
            "Tests overreading and measures the CD's read offset: an offset "
            "test CD offline, another CD through AccurateRip when online."
        ),
        run=detect_offset,
    ),
    DriveTest(
        key="published-offset",
        group=Group.OFFSETS,
        name="Look up published drive offset (online)",
        description="Asks AccurateRip for this drive model's published offset.",
        run=published_offset,
    ),
    DriveTest(
        key="accuraterip-lookup",
        group=Group.OFFSETS,
        name="AccurateRip disc lookup (online)",
        description="Fetches the disc's AccurateRip records.",
        run=accuraterip_lookup,
    ),
    DriveTest(
        key="ctdb-lookup",
        group=Group.OFFSETS,
        name="CUETools DB lookup (online)",
        description="Fetches the disc's CTDB records.",
        run=ctdb_lookup,
    ),
)
