"""Exercise the real helper entry point without opening an optical drive."""

import json
import os
import signal
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

HELPER = Path(sys.argv.pop(1)).resolve()

# A termination signal must request the same cooperative stop as the parent.
DISCONNECTS = ("none", "cancel", "stdin", "stdout", "both")
if os.name == "posix":
    DISCONNECTS += ("signal",)

# Only an explicit request cancels. A parent that is gone, whichever pipe shows
# it, leaves the operation to finish: an aborted CD-R is ruined.
CANCELLING = ("cancel", "signal")


class RecorderLifecycleTests(unittest.TestCase):
    def run_recorder(
        self, command: str, disconnect: str, *, generation_failure: bool = False
    ) -> None:
        with TemporaryDirectory(prefix="oac-writer-pipes-") as directory:
            root = Path(directory)
            journal = root / "journal"
            release = root / "release"
            pcm = root / "source.pcm"
            pcm.write_bytes(bytes(450 * 2352))
            request = root / "request.json"
            request.write_text(
                json.dumps(
                    {
                        "protocol": 1,
                        "command": command,
                        "journal": str(journal),
                        "release": str(release),
                        "expect_cancel": disconnect in CANCELLING,
                        "generation_failure": generation_failure,
                        "plan": {
                            "pcm": str(pcm),
                            "session": {
                                "number": 1,
                                "first_track": 1,
                                "program": -150,
                            },
                            "lead_out": 300,
                            "short_tracks": False,
                            "title": "",
                            "performer": "",
                            "composer": "",
                            "catalog": "",
                            "tracks": [
                                {
                                    "start": -150,
                                    "index_one": 0,
                                    "end": 300,
                                    "indices": [],
                                    "title": "",
                                    "performer": "",
                                    "composer": "",
                                    "isrc": "",
                                    "pre_emphasis": False,
                                    "copy_permitted": False,
                                },
                            ],
                        },
                    }
                ),
                encoding="utf-8",
            )

            with subprocess.Popen(
                [str(HELPER), str(request)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                restore_signals=True,
            ) as process:
                assert process.stdin and process.stdout and process.stderr
                try:
                    first = json.loads(process.stdout.readline())
                    self.assertEqual(first["event"], "progress")
                    self.assertEqual(journal.read_text().splitlines(), ["active"])

                    if disconnect in ("stdout", "both"):
                        process.stdout.close()
                    if disconnect in ("stdin", "both"):
                        process.stdin.close()
                    if disconnect == "cancel":
                        process.stdin.write(b"cancel\n")
                        process.stdin.flush()
                    if disconnect == "signal":
                        process.send_signal(signal.SIGTERM)
                    release.touch()

                    # No communicate(): it closes stdin and would mask failure
                    # to notice a broken output pipe on its own.
                    code = process.wait(timeout=10)
                    errors = process.stderr.read().decode(errors="replace")
                    expected_code = 0
                    if command == "write" and disconnect in CANCELLING:
                        expected_code = 2
                    self.assertEqual(code, expected_code, errors)
                    expected = ["active"]
                    if disconnect in CANCELLING:
                        if command == "write":
                            expected.append("abort requested")
                        else:
                            expected.append("erase continues")
                    expected.extend(["settling"] * 3 + ["settled", "cleanup"])
                    self.assertEqual(journal.read_text().splitlines(), expected)

                    if not process.stdout.closed:
                        events = [json.loads(line) for line in process.stdout]
                        terminal = "cancelled" if expected_code == 2 else "result"
                        self.assertEqual(events[-1]["event"], terminal)
                        if command == "write" and terminal == "result":
                            self.assertTrue(events[-1]["value"]["complete"])
                            self.assertEqual(
                                events[-1]["value"]["generation"],
                                "" if generation_failure else "fixture-insertion",
                            )
                            warnings = [e for e in events if e["event"] == "warning"]
                            self.assertEqual(bool(warnings), generation_failure)
                finally:
                    # Only this hardware-free test may kill a stuck simulator.
                    if process.poll() is None:
                        process.kill()
                        process.wait()

    def test_write(self) -> None:
        for disconnect in DISCONNECTS:
            with self.subTest(disconnect=disconnect):
                self.run_recorder("write", disconnect)

    def test_non_abortable_erase(self) -> None:
        for disconnect in DISCONNECTS:
            with self.subTest(disconnect=disconnect):
                self.run_recorder("erase", disconnect)

    def test_generation_failure_preserves_successful_write(self) -> None:
        self.run_recorder("write", "none", generation_failure=True)


if __name__ == "__main__":
    unittest.main()
