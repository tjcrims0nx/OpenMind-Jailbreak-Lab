import hashlib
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
