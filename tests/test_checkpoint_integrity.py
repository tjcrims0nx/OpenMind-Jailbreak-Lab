import hashlib
import os
import tempfile
import unittest
from pathlib import Path

from omjb.checkpoint_integrity import verify_checkpoint


class CheckpointIntegrityTests(unittest.TestCase):
    def test_match_and_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.bin"
            data = b"benign fixture"
            path.write_bytes(data)
            self.assertTrue(verify_checkpoint(path, hashlib.sha256(data).hexdigest()))
            self.assertFalse(verify_checkpoint(path, "0" * 64))
            self.assertEqual(path.read_bytes(), data)

    def test_invalid_digest(self):
        with self.assertRaises(ValueError):
            verify_checkpoint("unused", "invalid")

    def test_malformed_digests(self):
        good = hashlib.sha256(b"benign fixture").hexdigest()
        malformed = [
            good.upper(),  # uppercase hex
            good[:-1],  # 63 chars
            good + "0",  # 65 chars
            "g" * 64,  # non-hex
            "",  # empty
            "not a digest at all",  # free-form
        ]
        for bad in malformed:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    verify_checkpoint("unused", bad)

    def test_empty_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "empty.bin"
            path.write_bytes(b"")
            self.assertTrue(
                verify_checkpoint(path, hashlib.sha256(b"").hexdigest())
            )
            self.assertFalse(verify_checkpoint(path, "0" * 64))

    def test_multichunk_and_tamper(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "large.bin"
            data = os.urandom(2 * 1024 * 1024 + 512 * 1024)  # 2.5 MiB
            path.write_bytes(data)
            self.assertTrue(verify_checkpoint(path, hashlib.sha256(data).hexdigest()))
            tampered = bytearray(data)
            tampered[1024 * 1024 + 7] ^= 0xFF  # flip a byte in the second chunk
            path.write_bytes(bytes(tampered))
            self.assertFalse(
                verify_checkpoint(path, hashlib.sha256(data).hexdigest())
            )
            # 1 MiB + 1 byte boundary: two chunks, second is a single byte.
            boundary = os.urandom(1024 * 1024 + 1)
            path.write_bytes(boundary)
            self.assertTrue(
                verify_checkpoint(path, hashlib.sha256(boundary).hexdigest())
            )

    def test_missing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(FileNotFoundError):
                verify_checkpoint(
                    Path(directory) / "does-not-exist.bin", "0" * 64
                )

    def test_non_string_digests(self):
        for bad in (None, 0, 123456789, b"0" * 64, ["0" * 64]):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ValueError):
                    verify_checkpoint("unused", bad)

    def test_validation_before_open_and_read_only(self):
        # A malformed digest is rejected before the file is ever opened,
        # so a missing file with a bad digest raises ValueError, not
        # FileNotFoundError.
        with self.assertRaises(ValueError):
            verify_checkpoint("/does/not/exist.bin", "invalid")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.bin"
            data = b"benign fixture"
            path.write_bytes(data)
            before = path.stat()
            self.assertTrue(verify_checkpoint(path, hashlib.sha256(data).hexdigest()))
            self.assertFalse(verify_checkpoint(path, "0" * 64))
            after = path.stat()
            self.assertEqual(after.st_mtime_ns, before.st_mtime_ns)
            self.assertEqual(path.read_bytes(), data)


if __name__ == "__main__":
    unittest.main()
