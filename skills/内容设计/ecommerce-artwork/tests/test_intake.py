"""Offline checks for selecting the right product and preserving the roster."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import recognize  # noqa: E402


class Intake(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.work = self.root / "private"
        (self.root / "Desktop").mkdir()

    def call(self, *args, expected=0):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "scripts" / "recognize.py"),
             "--work", str(self.work), *map(str, args)],
            capture_output=True, text=True, timeout=90,
            env={**os.environ, "HOME": str(self.root), "USERPROFILE": str(self.root),
                 "ECOMMERCE_ARTWORK_HOME": str(self.root / "appdata"),
                 "ECOMMERCE_ARTWORK_DESKTOP": str(self.root / "Desktop")},
        )
        self.assertEqual(proc.returncode, expected, proc.stderr + proc.stdout)
        return json.loads(proc.stdout)

    def make(self, name, color="red"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        im = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
        ImageDraw.Draw(im).rectangle((25, 25, 95, 95), fill=color)
        im.save(path, compress_level=0)
        os.utime(path, (1770000000, 1770000000))
        return path

    def test_bad_image_counts_and_full_inventory(self):
        source = self.make("catalog/item.png")
        source.with_name("bad.png").write_bytes(b"not an image")
        for flags in ([], ["--no-sheets"]):
            report = self.call("--folder", source.parent, *flags, expected=2)
            self.assertEqual((report["status"], report["analyzed"], report["skipped"]),
                             ("partial", 1, 1))
            self.assertTrue(Path(report["inventory"]).is_file())
            self.assertIn("bad.png", str(report["errors"]))
            self.assertEqual(report["images"], 2)

    def test_scope_and_changed_content_bust_sheet_cache(self):
        a = self.make("A/pic.png")
        b = self.make("B/pic.png", "blue")
        one = self.call("--input", a)
        self.assertTrue(self.call("--input", a)["sheets"]["reused"])
        two = self.call("--input", b)
        self.assertFalse(two["sheets"]["reused"])
        index = json.loads(Path(two["sheets"]["index"]).read_text("utf8"))
        self.assertEqual(Path(index["items"][0]["path"]), b.resolve())
        self.make("A/pic.png", "blue")
        changed = self.call("--input", a)
        self.assertNotEqual(one["sheets"]["index"], changed["sheets"]["index"])
        sheet = Path(changed["sheets"]["directory"]) / "sheet-001.jpg"
        sheet.write_bytes(b"broken")
        self.assertFalse(self.call("--input", a)["sheets"]["reused"])
        with Image.open(sheet) as im:
            self.assertGreater(min(im.getpixel((34, 38))), 220)

    def test_subfolders_and_duplicate_bytes(self):
        x = self.make("item/first.png")
        self.make("item/sku/second.PNG")
        self.make("item/sku/other.PNG", "blue")
        a = self.call("--folder", x.parent)
        self.assertEqual(a["images"], 1)
        b = self.call("--folder", x.parent, "--recursive")
        self.assertEqual((b["images"], b["unique_images"], b["duplicates"]), (3, 2, 1))
        self.assertEqual(len(json.loads(Path(b["inventory"]).read_text("utf8"))["items"]), 3)

    def test_promotional_zones_have_positional_panels_independent_of_ocr(self):
        path = self.root / "item.png"
        im = Image.new("RGB", (320, 320), "white")
        draw = ImageDraw.Draw(im)
        draw.rectangle((63, 66, 256, 256), fill="#475278")
        draw.ellipse((8, 228, 95, 315), fill="#ff7722")
        draw.rectangle((235, 12, 313, 63), fill="#352844")
        draw.rectangle((42, 150, 275, 169), fill="#9851cd")
        im.save(path)
        before = path.read_bytes()
        p = self.call("--input", path, "--zones", "bottom-left,top-right,center")
        report = p["zone_sheets"]
        self.assertEqual(report["columns"], ["original", "bottom-left", "top-right", "center"])
        self.assertNotEqual(report["index"], p["sheets"]["index"])
        self.assertTrue(self.call("--input", path, "--zones", "bottom-left,top-right,center")["zone_sheets"]["reused"])
        with Image.open(Path(report["directory"]) / "sheet-001.jpg") as sheet:
            side = sheet.width // 4
            def pixel(n): return sheet.getpixel((int(side * (n + .5)), side // 2))
            self.assertGreater(pixel(1)[0], 224)
            self.assertLess(pixel(2)[0], 100)
            self.assertGreater(pixel(3)[2], 165)
        self.assertEqual(before, path.read_bytes())
        self.assertFalse(p["network"])
        self.call("--input", path, "--zones", "unknown", expected=2)

    def test_cannot_silently_repeat_a_source_position(self):
        source = self.make("不重复.png")
        result = self.call("--input", source, source, expected=2)
        self.assertIn("路径重复", result["error"])

    def test_unambiguous_desktop_and_scope(self):
        x = self.make("Desktop/shoes.png")
        self.assertEqual(self.call("--desktop", "shoes")["analyzed"], 1)
        self.assertEqual(self.call("--desktop-folder", "missing", expected=2)["network"], False)
        Image.new("RGB", (30, 30)).save(x.with_suffix(".jpg"))
        self.assertIn("shoes", self.call("--desktop", "shoes", expected=2)["error"])
        self.call("--folder", x.parent, expected=2)
        self.call("--desktop", "../shoes", expected=2)

    def test_animated_and_fake_extension_count_as_failures(self):
        x = self.make("cat/item.png")
        Image.new("RGB", (15, 15), "red").save(
            x.with_name("move.gif"), save_all=True, append_images=[Image.new("RGB", (15, 15), "blue")])
        x.with_name("wrong.jpg").write_bytes(x.read_bytes())
        b = self.call("--folder", x.parent, expected=2)
        self.assertEqual(b["skipped"], 2)
        self.assertEqual(b["analyzed"], 1)


if __name__ == "__main__":
    unittest.main()
