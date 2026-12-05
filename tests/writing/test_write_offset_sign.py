"""Write offsets follow EAC: combined = read + write; old records are set aside."""

from pathlib import Path

from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.writing.offsets import WriterOffset, WriterOffsetStore

IDENTITY = HardwareIdentity("Example writer", "1.00", "usb", "1234:5678")


def test_a_record_saved_with_the_old_sign_is_set_aside(tmp_path: Path) -> None:
    store = WriterOffsetStore(tmp_path)
    store.save(WriterOffset(identity=IDENTITY, frames=-6))
    path = store.path(IDENTITY)
    assert store.load(IDENTITY) == WriterOffset(identity=IDENTITY, frames=-6)

    # Format 1 held the negative of EAC's write offset; it is not reinterpreted.
    path.write_text(path.read_text().replace("version = 2", "version = 1"))

    assert store.load(IDENTITY) is None
    assert not path.exists() and path.with_suffix(".unreadable").exists()
