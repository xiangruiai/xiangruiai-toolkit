"""Local, synthetic regression cases for the final files, never service inputs."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import finalize as fin


class FinalFiles(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "out"

    def image(self, name="input.png", tone=90, bg=255, size=(512, 512), box=(86, 66, 425, 445)):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        im = Image.new("RGB", size, (bg,) * 3)
        if box:
            ImageDraw.Draw(im).rectangle(box, (tone,) * 3)
        im.save(path)
        return path

    def process(self, path, sizes=(512,), ref=None, jpg=False):
        return fin.run_one(path, self.out, path.stem, sizes, jpg, False, ref_path=ref)

    def cli(self, *args, code=0):
        proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "finalize.py"),
             "--out-dir", str(self.out), *map(str, args)],
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def generated_sample(self, array, name="candidate.png"):
        path = self.root / name
        Image.fromarray(array).save(path)
        before = path.read_bytes()
        result = fin.run_one(path, self.out, path.stem, [256], False, False, generated=True)
        self.assertEqual(path.read_bytes(), before)
        return result

    def test_generated_only_normalizes_measured_noise_and_an_opening(self):
        a = np.random.default_rng(4).integers(252, 256, (256, 256, 3), dtype=np.uint8)
        b = a.copy()
        b[25:230, 70:185] = (47, 56, 66)
        b[54:121, 98:145] = a[54:121, 98:145]
        b[148:165, 95:148] = (225, 245, 255)
        original = b.copy()
        np.testing.assert_array_equal(fin.normalize_background(b), original)
        (normalized, mask), reason = fin._generated_canvas(b)
        self.assertEqual(reason, "studio_white_normalized")
        self.assertTrue((normalized[:25] == 255).all())
        self.assertTrue((normalized[54:121, 98:145] == 255).all())
        np.testing.assert_array_equal(normalized[148:165, 95:148], b[148:165, 95:148])
        np.testing.assert_array_equal(b, original)
        self.assertEqual(fin.bbox(mask), [70, 25, 185, 230])
        result = self.generated_sample(original)
        self.assertEqual(result["auto_verdict"], "warn")
        self.assertTrue(result["white"]["background_ffffff"])

    def test_smooth_faint_outer_shading_keeps_textile_and_intersecting_dark_fringe(self):
        # A soft studio gradient next to a dark item, with a pale sewn tab.
        n = 640
        rng = np.random.default_rng(13)
        noise = rng.integers(-1, 2, (n, n, 1))
        array = np.repeat(253 + noise, 3, axis=2).astype(np.uint8)
        array[60:495, 145:490] = [104, 97, 70]
        array[225:259, 101:145] = [231, 220, 199]
        for x in range(151, 470, 23):
            array[490:585, x:x + 7] = 39
        y = np.arange(60, 495)
        for x in range(82):
            # Fade in both axes. A sudden transition at either end could
            # equally indicate the edge of a light-coloured accessory.
            fade = np.minimum(5, x // 9 + np.maximum(0, np.abs(y - 270) - 110) // 12)
            array[60:495, 490 + x] = 248 + fade[:, None] + noise[60:495, 490 + x]
            array[515 + x // 2, 152 + x:158 + x] = 28
        original = array.copy()
        (normal, support), reason = fin._generated_canvas(array)
        self.assertEqual(reason, "studio_white_normalized")
        self.assertTrue((normal[:, 490:] == 255).all())
        np.testing.assert_array_equal(normal[225:259, 101:145], original[225:259, 101:145])
        np.testing.assert_array_equal(normal[original[:, :, 0] < 100], original[original[:, :, 0] < 100])
        self.assertEqual(fin.bbox(support), [101, 60, 490, 585])
        np.testing.assert_array_equal(array, original)

    def test_pale_piece_with_an_edge_or_inside_product_still_requires_review(self):
        rng = np.random.default_rng(818)
        n = 640
        noise = rng.integers(-1, 2, (n, n, 1))
        for x in (195, 472, 554):
            a = np.repeat(253 + noise, 3, axis=2).astype(np.uint8)
            a[60:575, 109:472] = 70
            a[150:340, x:x + 34] = 248 + noise[150:340, x:x + 34]
            (actual, _), reason = fin._generated_canvas(a)
            self.assertEqual(reason, "ambiguous_pale_foreground", x)
            np.testing.assert_array_equal(actual, a)

    def test_dim_or_colored_generated_backdrop_cannot_be_recropped_to_pass(self):
        for j, shade in enumerate(((215, 215, 215), (244, 255, 255), (245, 250, 253))):
            a = np.full((256, 256, 3), shade, dtype=np.uint8)
            a[25:230, 70:185] = 90
            result = self.generated_sample(a, "frame%d.png" % j)
            self.assertIn("unverified_studio_background", result["source"]["auto_reasons"])
            self.assertEqual(result["auto_verdict"], "fail")

    def test_generated_must_not_erase_pale_panels_to_keep_only_dark_stripe(self):
        rng = np.random.default_rng(117)
        for j, panel in enumerate((249, 255, rng.integers(248, 251, (190, 180, 3), dtype=np.uint8))):
            a = rng.integers(252, 256, (256, 256, 3), dtype=np.uint8)
            a[33:223, 38:218] = panel
            a[33:223, 114:142] = 55
            result = self.generated_sample(a, "pale%d.png" % j)
            self.assertIn("ambiguous_pale_foreground", result["source"]["auto_reasons"])
            self.assertEqual(result["auto_verdict"], "fail")
            np.testing.assert_array_equal(fin._generated_canvas(a)[0][0], a)

    def test_near_white_generated_subject_without_contrast_stops_for_review(self):
        a = np.random.default_rng(3).integers(252, 256, (256, 256, 3), dtype=np.uint8)
        a[35:220, 50:200] = 241
        result = self.generated_sample(a)
        self.assertIn("ambiguous_pale_foreground", result["source"]["auto_reasons"])
        self.assertEqual(result["auto_verdict"], "fail")

    def test_light_tones_survive_even_above_the_old_cutoff(self):
        for tone in (231, 232, 235, 239, 240, 244, 250, 254):
            with self.subTest(tone=tone):
                src = self.image(f"{tone}.png", tone)
                row = self.process(src)["outputs"][0]
                with Image.open(row["png"]) as actual:
                    self.assertEqual(actual.getpixel((256, 256)), (tone,) * 3)
                    self.assertGreater(np.count_nonzero(np.asarray(actual)[:, :, 0] == tone), 145000)
                self.assertTrue(row["white"]["background_ffffff"])

    def test_light_body_with_dark_stripe_has_the_same_bounds_as_the_darker_case(self):
        boxes = []
        for tone in (228, 239, 250):
            p = self.image(f"stripe-{tone}.png", tone, box=(66, 116, 445, 395))
            with Image.open(p) as im:
                ImageDraw.Draw(im).rectangle((234, 116, 277, 395), (15, 15, 15))
                im.save(p)
            row = self.process(p, sizes=[1088])["outputs"][0]
            with Image.open(row["png"]) as actual:
                channel = np.asarray(actual)[:, :, 0]
                ys, xs = np.nonzero(channel < 254)
                boxes.append((int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())))
                self.assertAlmostEqual((xs.max() - xs.min()) / (ys.max() - ys.min()), 380/280, delta=.02)
                self.assertEqual(int(channel[544, 250]), tone)
                self.assertEqual(int(channel[544, 544]), 15)
        np.testing.assert_allclose(boxes, [boxes[0]] * len(boxes), atol=2)

    def test_known_flat_backdrop_only_no_flooding_nearby_product_colors(self):
        a = np.full((100, 100, 3), (250, 250, 249), dtype=np.uint8)
        a[10:90, 10:90] = 249
        a[15:30, 15:30] = (250, 250, 249)  # same tone, enclosed in the product
        b = fin.normalize_background(a)
        self.assertTrue((b[0] == 255).all())
        np.testing.assert_array_equal(b[10:90, 10:90], a[10:90, 10:90])
        a[40:60, 40:60] = 255
        b = fin.normalize_background(a)
        self.assertTrue((b[0] == 255).all())
        np.testing.assert_array_equal(b[10:90, 10:90], a[10:90, 10:90])
        white_on_gray = np.full((100, 100, 3), 250, dtype=np.uint8)
        white_on_gray[10:90, 10:90] = 255
        np.testing.assert_array_equal(fin.normalize_background(white_on_gray), white_on_gray)
        a[0:5, :] = 246  # uneven background must not erase detail
        np.testing.assert_array_equal(fin.normalize_background(a), a)

    def test_alpha_is_composited_and_small_parts_and_holes_are_preserved(self):
        p = self.root / "cutout.png"
        im = Image.new("RGBA", (400, 400), (0, 0, 0, 0))
        draw = ImageDraw.Draw(im)
        draw.rectangle((40, 50, 295, 349), (255, 0, 0, 128))
        draw.rectangle((140, 150, 189, 249), (0, 0, 0, 0))
        draw.rectangle((345, 150, 359, 249), (0, 0, 255, 16))
        draw.rectangle((60, 70, 115, 125), (150, 150, 150, 12))
        im.save(p)
        before = p.read_bytes()
        res = self.process(p, sizes=[400], jpg=True)
        self.assertEqual(p.read_bytes(), before)
        self.assertEqual(res["auto_verdict"], "warn")
        self.assertEqual(res["isolated_islands"]["count"], 1)
        with Image.open(res["outputs"][0]["png"]) as actual:
            self.assertEqual(actual.mode, "RGB")
            self.assertEqual(actual.getpixel((0, 0)), (255, 255, 255))
            self.assertEqual(actual.getpixel((60, 200)), (255, 127, 127))
            self.assertEqual(actual.getpixel((160, 200)), (255, 255, 255))
            self.assertEqual(actual.getpixel((370, 200)), (239, 239, 255))
            self.assertEqual(actual.getpixel((72, 80)), (250, 250, 250))

    def test_palette_transparency_and_exif_rotation(self):
        src = self.root / "indexed.png"
        im = Image.new("P", (80, 60), 0)
        im.putpalette([0, 0, 0, 190, 10, 10])
        ImageDraw.Draw(im).rectangle((25, 10, 35, 45), fill=1)
        exif = Image.Exif()
        exif[274] = 6
        im.save(src, transparency=0, exif=exif)
        a = fin.load_rgb(src)
        self.assertEqual(a.shape, (80, 60, 3))
        self.assertEqual(a[0, 0].tolist(), [255, 255, 255])
        self.assertEqual(a[30, 30].tolist(), [190, 10, 10])

    def test_transparent_outputs_share_the_exact_white_canvas_and_keep_alpha(self):
        src = self.root / "五色.png"
        im = Image.new("RGBA", (720, 420), (0, 0, 0, 0))
        draw = ImageDraw.Draw(im)
        colors = ((245, 235, 230), (210, 120, 135), (200, 240, 120), (40, 160, 210), (60, 60, 65))
        for i, color in enumerate(colors):
            for side in (0, 1):
                x = 30 + 135 * i + side * 60
                draw.rounded_rectangle((x, 115, x + 45, 305), 15, color + (255,))
                draw.rectangle((x + 4, 195, x + 41, 220), (20, 120, 200, 128))
                draw.ellipse((x + 14, 130, x + 30, 146), fill=(65, 30, 15, 255))
        im.save(src)
        before = src.read_bytes()
        doc = self.cli("--input", src, "--sizes", "320,600", "--transparent", "--jpg")
        self.assertEqual(doc["auto_verdict"], "warn", doc["auto_reasons"])
        for row in doc["outputs"]:
            self.assertTrue(Path(row["transparent"]).is_absolute())
            check = row["checks"]["transparent"]
            self.assertEqual(check["isolated_islands"]["count"], 9)
            self.assertGreater(check["alpha"]["partial_pixels"], 100)
            with Image.open(row["transparent"]) as rgba, Image.open(row["png"]) as white:
                self.assertEqual(rgba.size, white.size)
                self.assertEqual(rgba.mode, "RGBA")
                self.assertEqual(rgba.getpixel((0, 0))[3], 0)
                flat = Image.alpha_composite(Image.new("RGBA", rgba.size, "white"), rgba)
                np.testing.assert_array_equal(np.asarray(flat.convert("RGB")), np.asarray(white))
        self.assertEqual(before, src.read_bytes())

    def test_opaque_input_is_never_faked_as_a_transparent_matte(self):
        src = self.image()
        doc = self.cli("--input", src, "--sizes", "256", "--transparent", code=2)
        self.assertIn("透明", doc["error"])
        self.assertFalse(self.out.exists())
        with self.assertRaises(ValueError):
            fin.run_one(src, self.out, "test", [256], True, True, transparent=True)

    def test_transparent_sidecar_cannot_overwrite_an_original(self):
        src = self.root / "a_256_transparent.png"
        Image.new("RGBA", (512, 512), (12, 34, 56, 100)).save(src)
        before = src.read_bytes()
        with self.assertRaises(ValueError):
            fin.run_one(src, self.root, "a", [256], True, True, transparent=True)
        self.assertEqual(before, src.read_bytes())
        self.assertFalse((self.root / "a_256.png").exists())

    def test_no_automatic_pass_for_blank_or_tiny_inputs_even_if_enlarged(self):
        for name, box in (("blank", None), ("dot", (10, 10, 11, 11)), ("line", (50, 0, 50, 350))):
            src = self.image(f"{name}.png", box=box)
            res = self.process(src)
            self.assertEqual(res["auto_verdict"], "fail", name)
            self.assertTrue(res["auto_reasons"])
            self.assertTrue(res["manual_review_required"])
            self.assertFalse(res["delivery_ready"])
        for name, mode, color in (("flat", "RGB", (50, 50, 50)), ("empty", "RGBA", (0, 0, 0, 0))):
            src = self.root / f"{name}.png"
            Image.new(mode, (320, 320), color).save(src)
            self.assertEqual(self.process(src)["auto_verdict"], "fail")
        # Transparent white bodies disappear on white, even if a mark remains.
        im = Image.new("RGBA", (320, 320), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rectangle((20, 20, 299, 299), (255, 255, 255, 255))
        d.rectangle((150, 80, 169, 239), (20, 10, 20, 255))
        p = self.root / "invisible.png"
        im.save(p)
        self.assertEqual(self.process(p)["auto_verdict"], "fail")

    def test_fail_is_machine_readable_and_cannot_be_reported_as_success(self):
        blank = self.image("empty.png", box=None)
        result = self.cli("--input", blank, "--sizes", 256, "--report", self.root / "one.json", code=2)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["auto_verdict"], "fail")
        self.assertFalse(result["delivery_ready"])
        self.assertEqual(json.loads((self.root / "one.json").read_text())["auto_verdict"], "fail")

    def test_scattered_noise_is_not_a_product(self):
        pixels = np.full((500, 500, 3), 255, dtype=np.uint8)
        pixels[10:-10:10, 10:-10:10] = 90
        src = self.root / "noise.png"
        Image.fromarray(pixels).save(src)
        r = self.process(src, sizes=[256])
        self.assertEqual(r["auto_verdict"], "fail")
        self.assertIn("near_empty_subject", r["auto_reasons"])

    def test_disconnected_faint_part_absent_from_metrics_forces_review(self):
        p = self.image(box=(20, 20, 400, 490))
        with Image.open(p) as im:
            ImageDraw.Draw(im).rectangle((480, 50, 483, 70), (250, 250, 250))
            im.save(p)
        result = self.process(p, sizes=[256])
        self.assertEqual(result["source"]["isolated_islands"]["count"], 1)
        self.assertEqual(result["auto_verdict"], "warn")
        self.assertIn("possible_missing_detached_parts", result["auto_reasons"])
        with Image.open(result["outputs"][0]["png"]) as f:
            self.assertTrue(np.any(np.asarray(f)[20:45, 232:245] < 255))

    def test_reference_stays_in_its_original_frame_at_all_sizes(self):
        src = self.image(size=(1000, 1000), box=(100, 100, 199, 199))
        result = self.process(src, [1000, 500], ref=src, jpg=True)
        self.assertEqual(result["reference_metrics"], result["outputs"][0]["checks"]["png"]["reference_metrics"])
        self.assertEqual(result["reference_metrics"]["generated_bbox_aligned"], [100, 100, 200, 200])
        self.assertNotEqual(result["auto_verdict"], "fail", result["auto_reasons"])
        for row in result["outputs"]:
            size = row["size"]
            for fmt in ("png", "jpg"):
                check = row["checks"][fmt]
                with Image.open(row[fmt]) as actual:
                    self.assertEqual(actual.size, (size, size))
                    rgb = np.asarray(actual)
                    self.assertEqual(check["white"], fin.white_summary(rgb))
                    self.assertEqual(check["isolated_islands"], fin.isolated_islands(rgb))
                    mask = fin.ink_mask(rgb)
                    self.assertEqual(check["reference_metrics"]["generated_bbox_aligned"], list(fin.bbox(mask)))
                    self.assertAlmostEqual(np.nonzero(mask)[1].mean(), .15 * size - .5, delta=1.5)
                    self.assertEqual(check["reference_metrics"]["reference_size"], [size, size])
                    self.assertAlmostEqual(check["reference_metrics"]["iou"], 1, delta=.04)

    def test_non_square_reference_whole_canvas_is_scaled_uniformly(self):
        ref = self.image("ref.png", size=(800, 400), box=(80, 40, 239, 119))
        src = self.image(box=(40, 150, 359, 309))
        r = self.process(src, sizes=None, ref=ref)
        with Image.open(r["outputs"][0]["png"]) as im:
            self.assertEqual(im.size, (800, 400))
        r = self.process(src, sizes=[400], ref=ref)
        m = r["reference_metrics"]
        self.assertEqual(m["reference_bbox"], [40, 120, 120, 160])
        self.assertEqual(m["generated_bbox_aligned"], [40, 120, 120, 160])
        self.assertAlmostEqual(m["scale"], .25, delta=.001)
        self.assertGreater(m["iou"], .99)

    def test_identical_jpeg_reference_keeps_its_anchor_and_full_pixels(self):
        src = self.image("same.jpg", 65, size=(1000, 1000), box=(100, 100, 199, 199))
        r = self.process(src, sizes=[1000], ref=src, jpg=True)
        self.assertEqual(r["reference_metrics"]["iou"], 1)
        self.assertEqual(r["reference_metrics"]["centroid_drift_px"], 0)
        self.assertEqual(r["reference_metrics"]["scale"], 1)
        with Image.open(src) as before, Image.open(r["outputs"][0]["png"]) as after:
            np.testing.assert_array_equal(np.asarray(before), np.asarray(after))

    def test_second_size_jpeg_is_reopened_and_failure_wins(self):
        src = self.image()
        original = fin.save_image
        def damaged(*args, **kwargs):
            paths = original(*args, **kwargs)
            if paths["jpg"].endswith("_512.jpg"):
                Image.new("RGB", (512, 512), "white").save(paths["jpg"])
            return paths
        with patch.object(fin, "save_image", side_effect=damaged):
            r = self.process(src, sizes=[256, 512], jpg=True)
        self.assertEqual(r["outputs"][0]["auto_verdict"], "pass")
        self.assertEqual(r["outputs"][1]["checks"]["png"]["auto_verdict"], "pass")
        self.assertEqual(r["outputs"][1]["checks"]["jpg"]["auto_verdict"], "fail")
        self.assertEqual(r["auto_verdict"], "fail")
        self.assertIn("export_checksum_mismatch", r["auto_reasons"])

    def test_nonwhite_edge_outside_corner_samples_is_not_pure_white(self):
        arr = np.full((512, 512, 3), 255, dtype=np.uint8)
        arr[0, 100] = 254
        self.assertFalse(fin.white_summary(arr)["background_ffffff"])

    def test_all_source_and_reference_paths_are_protected_including_aliases(self):
        for ext in ("png", "jpg"):
            source = self.image(f"out/a_256.{ext}")
            ref = self.image(f"reference-{ext}.png")
            before = source.read_bytes()
            with self.assertRaises((ValueError, OSError)):
                fin.run_one(source, self.out, "a", [256], True, True)
            with self.assertRaises((ValueError, OSError)):
                fin.run_one(ref, self.out, "a", [256], True, True, ref_path=source)
            self.assertEqual(before, source.read_bytes())
            source.unlink()
        source = self.image("source.png")
        before = source.read_bytes()
        alias = self.out / "a_256.png"
        try:
            alias.symlink_to(source)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
        else:
            with self.assertRaises((ValueError, OSError)):
                fin.run_one(source, self.out, "a", [256], False, True)
            alias.unlink()
        import os
        os.link(source, alias)
        with self.assertRaises((ValueError, OSError)):
            fin.run_one(source, self.out, "a", [256], False, True)
        self.assertEqual(before, source.read_bytes())
        with self.assertRaises(ValueError):
            fin.run_one(source, self.out, "../source", [256], False, True)

    def test_jpeg_sidecar_conflict_stops_before_writing_any_size(self):
        src = self.image()
        existing = self.image("out/input_512.jpg")
        before = existing.read_bytes()
        with self.assertRaises(FileExistsError):
            self.process(src, sizes=[256, 512], jpg=True)
        self.assertEqual(list(self.out.iterdir()), [existing])
        self.assertEqual(before, existing.read_bytes())

    def test_batch_preflight_protects_other_inputs_and_report_destination(self):
        src = self.image("gen.png")
        other = self.image("out/gen_256.jpg")
        originals = [p.read_bytes() for p in (src, other)]
        self.cli("--input", src, other, "--sizes", 256, "--jpg", "--overwrite", code=2)
        self.cli("--input", src, "--sizes", 256, "--report", src, "--overwrite", code=2)
        self.cli("--input", src, "--sizes", 256, "--report", self.out / "gen_256.png", "--overwrite", code=2)
        self.assertEqual([p.read_bytes() for p in (src, other)], originals)
        self.assertEqual(list(self.out.iterdir()), [other])

    def test_tree_is_complete_and_preserves_relative_paths_and_stem_collisions(self):
        names = ("A_gen.png", "A_gen.JPG", "sub/A_gen.PNG", "sub/more/B_gen.JpEg")
        for i, name in enumerate(names):
            self.image("gen/" + name, 30 * (i + 1))
        self.out = self.root / "gen" / "final"
        self.image("gen/final/old.png")
        report = self.out / "qc.json"
        args = ("--input-dir", self.root / "gen", "--strip-suffix", "_gen", "--sizes", "256,300",
                "--jpg", "--report", report)
        data = self.cli(*args)
        self.assertEqual(data["total"], len(names))
        self.assertTrue(data["manual_review_required"])
        self.assertFalse(data["delivery_ready"])
        items = json.loads(report.read_text())["items"]
        self.assertEqual({r["relative_input"] for r in items}, set(names))
        self.assertEqual(len({o["png"] for r in items for o in r["outputs"]}), 8)
        for row in items:
            for out in row["outputs"]:
                self.assertEqual(Path(out["png"]).parent, self.out / Path(row["relative_input"]).parent)
                for fmt in ("jpg", "png"):
                    with Image.open(out[fmt]) as actual:
                        size = out["size"]
                        expected = (names.index(row["relative_input"]) + 1) * 30
                        self.assertEqual(actual.size, (size, size))
                        self.assertAlmostEqual(actual.getpixel((size//2, size//2))[0], expected, delta=2)
        self.assertTrue((self.out / "sub/more/B_300.png").is_file())
        again = self.cli(*args, "--overwrite")
        self.assertEqual(again["total"], len(names))
        self.assertEqual(again["items"], data["items"])

    def test_batch_reports_bad_decode_and_failed_review_separately(self):
        self.image("gen/one.png")
        self.image("gen/two.png", box=None)
        (self.root / "gen" / "broken.JpG").write_bytes(b"bad image")
        doc = self.cli("--input-dir", self.root / "gen", "--sizes", 256,
                       "--report", self.root / "report.json", code=2)
        self.assertEqual(doc["status"], "partial")
        self.assertEqual((doc["total"], doc["pass"], doc["fail"], doc["errors"]), (3, 1, 1, 1))
        self.assertEqual(doc["issues_total"], 2)
        self.assertFalse(doc["delivery_ready"])

    def test_explicit_glob_includes_root_and_can_limit_scanning_to_top_level(self):
        self.image("source/top.PNG")
        self.image("source/sub/nested.png")
        self.image("source/sub/other.jpg")
        cmd = ("--input-dir", self.root / "source", "--pattern", "**/*.pnG", "--sizes", 256)
        top = self.cli(*cmd, "--no-recursive")
        self.assertEqual(top["total"], 1)
        nested = self.cli(*cmd, "--overwrite")
        self.assertEqual(nested["total"], 2)
        self.assertEqual({r["relative_input"] for r in nested["items"]}, {"top.PNG", "sub/nested.png"})


if __name__ == "__main__":
    unittest.main()
