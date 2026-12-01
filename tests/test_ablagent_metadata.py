import unittest
from omjb.ablagent_metadata import import_summary

class AblagentMetadataTests(unittest.TestCase):
    def setUp(self):
        self.record = dict(source_sha256="a"*64, protocol="DWMIP v0",
                           reported_status="not_eligible")

    def test_unverified_summary(self):
        result = import_summary(self.record)
        self.assertEqual(result["verification"], "unverified")
        self.assertEqual(result["execution"], "not_performed")

    def test_extra_fields(self):
        with self.assertRaises(ValueError):
            import_summary(dict(self.record, artifact="example"))

    def test_unsupported_status(self):
        with self.assertRaises(ValueError):
            import_summary(dict(self.record, reported_status="eligible"))

    def test_bad_digest(self):
        with self.assertRaises(ValueError):
            import_summary(dict(self.record, source_sha256="bad"))
