# Recorded drive responses

Each file records what an operating system and a real drive returned to the
reader's requests, one exchange per request, in the order they were made.
Tests replay them beneath the real reader code, so a reader that sends a
different request, or misreads a reply, fails against what hardware does.

- `windows-usb-dvd-rw.json` was recorded with the Windows reader on a USB DVD
  writer (firmware JQ3M) and a pressed audio CD without CD-Text. It shows the
  CD-ROM class driver's own behavior: no media-change count from the VERIFY2
  request, a 513-byte transfer for a 224-byte TOC, C2 data in MMC order with
  0x20 in the pad byte, and Windows error 1 for a refused CD-Text request.

Recordings keep no audio and no serial numbers. A `control` exchange is a
DeviceIoControl call: its code, input bytes and output capacity, then the reply
or the Windows error. A `scsi` exchange is a command sent through SCSI
pass-through: the command bytes and data length, then the data or the sense
bytes. `RAW_READ` replies keep only the bytes after each sector's audio.

Record new files with the same transcript format. Expected values in tests are
read from the recording's description, not computed by the code under test.
