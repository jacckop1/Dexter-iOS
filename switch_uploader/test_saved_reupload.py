import io
import plistlib
from pathlib import Path
import tempfile
import unittest
import zipfile
from types import SimpleNamespace

from PIL import Image
from saved_reupload import PART, checked_name, matches, ranges, thumbnail_from_ipa

class SavedReuploadTests(unittest.TestCase):
    def test_ranged_download_has_no_gaps_or_overlaps(self):
        for n in (1, PART, PART+1, 3741845711):
            segments = ranges(n)
            self.assertEqual(segments[0][0], 0)
            self.assertEqual(segments[-1][1], n)
            self.assertTrue(all(a[1] == b[0] for a,b in zip(segments, segments[1:])))
            self.assertTrue(all(a % PART == 0 for a,b in segments))

    def test_exact_document_match(self):
        m = SimpleNamespace(document=True, file=SimpleNamespace(name="game.ipa", size=123))
        self.assertTrue(matches(m, "game.ipa", 123))
        self.assertFalse(matches(m, "game.ipa", 124))
        self.assertFalse(matches(m, "other.ipa", 123))

    def test_safe_name(self):
        self.assertEqual(checked_name("Game [@Kira].ipa"), "Game [@Kira].ipa")
        for value in ("../game.ipa", "game.zip", "game\n.ipa"):
            with self.assertRaises(ValueError):
                checked_name(value)

    def test_icon_inside_ipa(self):
        with tempfile.TemporaryDirectory() as tmp:
            ipa, jpeg = Path(tmp)/"test.ipa", Path(tmp)/"cover.jpg"
            b = io.BytesIO()
            Image.new("RGBA", (180, 180), (100, 20, 10, 200)).save(b, "PNG")
            with zipfile.ZipFile(ipa, "w") as z:
                z.writestr("Payload/Test.app/Info.plist", plistlib.dumps({"CFBundleIcons":{"CFBundlePrimaryIcon":{"CFBundleIconFiles":["AppIcon60x60"]}}}))
                z.writestr("Payload/Test.app/AppIcon60x60@3x.png", b.getvalue())
            self.assertTrue(thumbnail_from_ipa(ipa, jpeg))
            with Image.open(jpeg) as i:
                self.assertEqual(i.size, (320,320))
                self.assertEqual(i.format, "JPEG")
            self.assertLess(jpeg.stat().st_size, 200_000)

if __name__ == "__main__":
    unittest.main()
