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
- `linux-usb-dvd-rw.json` was recorded with the Linux reader on the same drive
  and disc, on USB 2.0 through usb-storage. It shows a 120 KB transfer limit
  that splits a 64-sector read into 52 and 12 sectors, 294 C2 bytes per sector
  with nothing after them, and the same ILLEGAL REQUEST refusal of CD-Text.

Recordings keep no audio and no serial numbers. A `control` exchange is a
DeviceIoControl call: its code, input bytes and output capacity, then the reply
or the Windows error. An `ioctl` exchange is a Linux ioctl: its code and its
integer argument or input buffer, then the result and changed buffer, or the
errno. A `scsi` exchange is a command sent through SCSI pass-through or SG_IO:
the command bytes and data length, then the data or the sense bytes, with the
status fields on Linux. `RAW_READ` and READ CD replies keep only the bytes after
each sector's audio, or only the reply length when nothing follows it.

Record new files with the same transcript format. Expected values in tests are
read from the recording's description, not computed by the code under test.
