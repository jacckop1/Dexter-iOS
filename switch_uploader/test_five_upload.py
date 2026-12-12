import io
import plistlib
import tempfile
import unittest
import zipfile
from pathlib import Path
from PIL import Image
from five_upload import read_inputs, app_icon


class FiveBatchTests(unittest.TestCase):
    def inputs(self):
        return dict(batch="batch_5", **{f"source_url_{i}": f"https://example.invalid/{i}.ipa" for i in range(1, 6)})

    def test_each_batch_accepts_five_distinct_links(self):
        for name in ("batch_5", "batch_6"):
            inputs = self.inputs()
            inputs["batch"] = name
            self.assertEqual(len(read_inputs(inputs)), 5)

    def test_duplicate_and_missing_link_rejected(self):
        inputs = self.inputs()
        inputs["source_url_5"] = inputs["source_url_1"]
        with self.assertRaises(RuntimeError):
            read_inputs(inputs)
        del inputs["source_url_5"]
        with self.assertRaises(RuntimeError):
            read_inputs(inputs)

    def test_thumbnail_extracted_from_actual_ipa_icon(self):
        with tempfile.TemporaryDirectory() as folder:
            ipa, thumb = Path(folder)/"test.ipa", Path(folder)/"thumb.jpg"
            raw = io.BytesIO()
            Image.new("RGBA", (128, 128), (255, 0, 0, 255)).save(raw, "PNG")
            with zipfile.ZipFile(ipa, "w") as z:
                z.writestr("Payload/Test.app/Info.plist", plistlib.dumps({
                    "CFBundleIdentifier": "com.example.test",
                    "CFBundleIcons": {"CFBundlePrimaryIcon": {"CFBundleIconFiles": ["MyIcon"]}}
                }))
                z.writestr("Payload/Test.app/MyIcon@2x.png", raw.getvalue())
            self.assertEqual(app_icon(ipa, thumb), (True, "com.example.test"))
            with Image.open(thumb) as im:
                self.assertEqual(im.size, (320, 320))
                self.assertEqual(im.format, "JPEG")
            self.assertLess(thumb.stat().st_size, 200000)

    def test_optional_artwork_positions(self):
        inputs = self.inputs()
        inputs["thumbnail_urls"] = '["","https://example.invalid/icon.png","","",""]'
        self.assertEqual(read_inputs(inputs)[1][1], "https://example.invalid/icon.png")
