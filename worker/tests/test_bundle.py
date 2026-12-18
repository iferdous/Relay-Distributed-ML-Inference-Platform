import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from worker.bundle import FILES, BundleError, fetch_bundle, verify_bundle


class BundleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.target = Path(directory.name) / "model"
        self.payloads = {name: name.encode() for name in FILES}
        self.manifest = {
            "source": {"repository": "org/test", "revision": "a" * 40},
            "artifacts": {name: hashlib.sha256(data).hexdigest() for name, data in self.payloads.items()},
            "artifact_bytes": {name: len(data) for name, data in self.payloads.items()},
        }

    def download(self, url, **kwargs):
        name = url.split("a" * 40 + "/")[1]
        return io.BytesIO(self.payloads[name])

    def test_verified_bundle_is_reused_without_network(self):
        with patch("worker.bundle.urlopen", side_effect=self.download) as download:
            fetch_bundle(self.target, self.manifest)
            fetch_bundle(self.target, self.manifest)
        self.assertEqual(download.call_count, len(FILES))

    def test_corruption_is_detected_even_at_same_size(self):
        with patch("worker.bundle.urlopen", side_effect=self.download):
            fetch_bundle(self.target, self.manifest)
        path = self.target / "config.json"
        path.write_bytes(b"x" * path.stat().st_size)
        with self.assertRaisesRegex(BundleError, "SHA-256 mismatch"):
            verify_bundle(self.target, self.manifest)

    def test_interrupted_or_oversized_download_never_publishes(self):
        for payload in (b"", b"x" * 100):
            with self.subTest(size=len(payload)), patch("worker.bundle.urlopen", return_value=io.BytesIO(payload)):
                with self.assertRaises(BundleError):
                    fetch_bundle(self.target, self.manifest)
                self.assertFalse(self.target.exists())
                self.assertEqual(list(self.target.parent.iterdir()), [])
        with patch("worker.bundle.urlopen", side_effect=self.download):
            fetch_bundle(self.target, self.manifest)
        verify_bundle(self.target, self.manifest)
