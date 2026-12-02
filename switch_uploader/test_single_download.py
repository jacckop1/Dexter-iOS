import tempfile
import unittest
import zipfile
import plistlib
from pathlib import Path
from unittest.mock import MagicMock, patch
from single_download import download_single, ipa_filename


class SingleDownloadTests(unittest.TestCase):
    def test_reads_ipa_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "file.ipa"
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("Payload/Example.app/Info.plist", plistlib.dumps({
                    "CFBundleDisplayName": "Example App",
                    "CFBundleShortVersionString": "1.2.3",
                }))
            self.assertEqual(ipa_filename(path, "fallback.ipa"), "Example App - 1.2.3 [ @iKiraPlus ].ipa")

    def test_no_range_downloads_full_file(self):
        with tempfile.TemporaryDirectory() as folder, patch("single_download.requests.Session") as factory:
            path = Path(folder) / "file.ipa"
            response = factory.return_value.__enter__.return_value.get.return_value.__enter__.return_value
            response.status_code = 200
            response.headers = {"content-length": "8", "content-type": "application/octet-stream"}
            response.iter_content.return_value = [b"PK\x03\x04", b"DATA"]
            self.assertEqual(download_single("https://example.invalid", path, 500, label="test", connections=8), 8)
            self.assertEqual(path.read_bytes(), b"PK\x03\x04DATA")

    def test_range_uses_existing_parallel_downloader(self):
        with tempfile.TemporaryDirectory() as folder, patch("single_download.requests.Session") as factory, patch("single_download.fast_download") as fast:
            path = Path(folder) / "file.ipa"
            response = factory.return_value.__enter__.return_value.get.return_value.__enter__.return_value
            response.status_code = 206
            response.headers = {"content-range": "bytes 0-0/120", "content-type": "application/octet-stream"}
            self.assertEqual(download_single("https://example.invalid", path, 500, label="test", connections=8), 120)
            self.assertEqual(fast.call_args.args[2], 120)
            self.assertEqual(fast.call_args.kwargs["connections"], 8)

    def test_rejects_html(self):
        with tempfile.TemporaryDirectory() as folder, patch("single_download.requests.Session") as factory:
            response = factory.return_value.__enter__.return_value.get.return_value.__enter__.return_value
            response.status_code = 200
            response.headers = {"content-type": "text/html"}
            with self.assertRaises(RuntimeError):
                download_single("https://example.invalid", Path(folder) / "bad.ipa", 500, label="test", connections=8)
