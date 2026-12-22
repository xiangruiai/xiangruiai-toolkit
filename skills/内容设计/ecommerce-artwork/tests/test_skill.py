import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT))


def run_cli(script, *args, cwd=None):
    return subprocess.run(
        [sys.executable, "-B", str(script), *map(str, args)],
        capture_output=True, text=True, cwd=cwd, timeout=120,
    )


def make_synthetic(tmp):
    from PIL import Image, ImageDraw
    ref = Image.new("RGB", (1088, 1088), (255, 255, 255))
    ImageDraw.Draw(ref).rectangle((250, 300, 840, 800), fill=(60, 70, 90))
    ref_path = tmp / "ref.jpg"
    ref.save(ref_path, quality=95)
    gen = Image.new("RGB", (1024, 1024), (250, 250, 249))
    ImageDraw.Draw(gen).rectangle((330, 380, 800, 760), fill=(55, 65, 85))
    gen_path = tmp / "gen.png"
    gen.save(gen_path)
    return ref_path, gen_path


class SkillManifest(unittest.TestCase):
    def test_setup_reports_generation_only_and_no_legacy_routes(self):
        p = run_cli(SCRIPTS / "ecommerce.py", "setup")
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        self.assertEqual(data["skill_version"], "3.1.0")
        self.assertFalse(data["local_cutout"])
        self.assertFalse(data["zuotang_api"])
        self.assertEqual(data["new_credits"], "0")
        self.assertFalse(data["network"])
        ark = data["ark_api"]
        self.assertEqual(ark["default_model"], "doubao-seedream-5-5-261028")
        self.assertEqual(ark["scripts"], "scripts/arkgen.py")
        self.assertEqual(ark["default_unit_cny"], 0.18)
        self.assertEqual(ark["default_max_cost_cny"], 50.0)
        self.assertIn("configured", ark)
        env_key = __import__("os").environ.get("ARK_API_KEY")
        if env_key:
            self.assertNotIn(env_key, p.stdout)

    def test_install_manifest_matches_files_and_no_legacy_scripts(self):
        import install
        for item in install.FILES:
            self.assertTrue((ROOT / item).is_file(), item)
        self.assertIn("scripts/arkgen.py", install.FILES)
        legacy = [
            "scripts/picwish_api.py", "scripts/credentials.py", "scripts/pricing.py",
            "scripts/artwork.py", "scripts/scarf.py", "scripts/scarf_vision.swift",
            "scripts/matte.cjs", "scripts/retouch.cjs", "scripts/edge_qc.py",
            "scripts/edge_repair.py", "scripts/mask_check.py", "references/picwish.md",
            "package.json",
        ]
        for item in legacy:
            self.assertFalse((ROOT / item).exists(), item)
        joined = "\n".join(
            p.read_text("utf8", errors="ignore")
            for p in ROOT.rglob("*")
            if p.is_file() and p.suffix in {".py", ".md", ".yaml", ".swift"}
            and "tests" not in p.parts
        )
        for needle in ("PICWISH_API_KEY", "picwish_api", "aoscdn", "techsz"):
            self.assertNotIn(needle, joined)
        import re
        self.assertIsNone(re.search(r"ark-[0-9a-f]{8}-", joined))

    def test_install_accepts_symlink_to_current_source_only(self):
        import install
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            (base / "ecommerce-artwork").symlink_to(ROOT, target_is_directory=True)
            dest, created = install.install(base)
            self.assertEqual(dest, base / "ecommerce-artwork")
            self.assertFalse(created)
            self.assertTrue((dest / "SKILL.md").is_file())
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            other = base / "other"
            other.mkdir()
            skills = base / "skills"
            skills.mkdir()
            (skills / "ecommerce-artwork").symlink_to(other, target_is_directory=True)
            with self.assertRaises(ValueError):
                install.install(skills)

    def test_declared_commands_exist_in_skill_docs(self):
        text = (ROOT / "SKILL.md").read_text("utf8")
        self.assertIn("scripts/recognize.py", text)
        self.assertIn("scripts/finalize.py", text)
        self.assertIn("scripts/arkgen.py", text)
        self.assertIn("Seedream 5.5", text)
        self.assertIn("6–8x", text)
        self.assertIn("--plan", text)
        self.assertIn("--max-cost-cny", text)
        self.assertIn("--input-dir", text)
        self.assertNotIn("cutout --folder", text)


class Recognition(unittest.TestCase):
    def test_contact_sheets_are_local_and_zero_credit(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            folder = tmp / "products"
            folder.mkdir()
            for i, color in enumerate(((220, 60, 60), (60, 90, 220))):
                Image.new("RGB", (64, 64), color).save(folder / f"item{i}.jpg")
            work = tmp / "work"
            p = run_cli(SCRIPTS / "recognize.py", "--folder", folder, "--work", work)
            self.assertEqual(p.returncode, 0, p.stderr)
            data = json.loads(p.stdout)
            self.assertEqual(data["images"], 2)
            self.assertFalse(data["network"])
            self.assertEqual(data["new_credits"], "0")
            self.assertTrue(data["sheets"]["available"])
            sheet = Path(data["sheets"]["directory"]) / "sheet-001.jpg"
            self.assertTrue(sheet.is_file())
            mapping = json.loads(Path(data["sheets"]["index"]).read_text("utf8"))
            self.assertEqual(len(mapping["items"]), 2)

    def test_missing_input_is_a_clear_error(self):
        with tempfile.TemporaryDirectory() as td:
            p = run_cli(SCRIPTS / "recognize.py", "--folder", Path(td) / "nope")
            self.assertEqual(p.returncode, 2)
            self.assertIn("error", json.loads(p.stdout))


class Finalize(unittest.TestCase):
    def test_align_to_reference_white_normalize_and_export(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ref, gen = make_synthetic(tmp)
            out = tmp / "final"
            p = run_cli(SCRIPTS / "finalize.py", "--input", gen, "--reference", ref, "--out-dir", out, "--jpg")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            data = json.loads(p.stdout)
            self.assertEqual(data["status"], "ok")
            self.assertEqual(data["new_credits"], "0")
            self.assertFalse(data["network"])
            self.assertFalse(data["cutout_applied"])
            metrics = data["reference_metrics"]
            self.assertGreater(metrics["iou"], 0.90)
            self.assertLessEqual(metrics["centroid_drift_px"], 3.0)
            self.assertTrue(data["white"]["background_ffffff"])
            self.assertIn(data["auto_verdict"], ("pass", "warn"))
            self.assertIsInstance(data["auto_reasons"], list)
            self.assertTrue(data["manual_review_required"])
            out_png = Path(data["outputs"][0]["png"])
            self.assertTrue(out_png.is_file())
            self.assertTrue(Path(data["outputs"][0]["jpg"]).is_file())
            from PIL import Image
            with Image.open(out_png) as im:
                self.assertEqual(im.size, (1088, 1088))
                self.assertEqual(im.convert("RGB").getpixel((0, 0)), (255, 255, 255))

    def test_sizes_without_reference(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _, gen = make_synthetic(tmp)
            out = tmp / "out"
            p = run_cli(SCRIPTS / "finalize.py", "--input", gen, "--out-dir", out, "--sizes", "512,800")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            data = json.loads(p.stdout)
            self.assertEqual(len(data["outputs"]), 2)
            self.assertEqual([row["size"] for row in data["outputs"]], [512, 800])
            from PIL import Image
            for row in data["outputs"]:
                with Image.open(row["png"]) as im:
                    self.assertEqual(im.size, (row["size"], row["size"]))
                    self.assertEqual(im.convert("RGB").getpixel((1, 1)), (255, 255, 255))

    def test_existing_output_requires_overwrite(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _, gen = make_synthetic(tmp)
            out = tmp / "out"
            args = ("--input", gen, "--out-dir", out, "--sizes", "512")
            self.assertEqual(run_cli(SCRIPTS / "finalize.py", *args).returncode, 0)
            again = run_cli(SCRIPTS / "finalize.py", *args)
            self.assertEqual(again.returncode, 2)
            self.assertIn("--overwrite", json.loads(again.stdout)["error"])
            forced = run_cli(SCRIPTS / "finalize.py", *args, "--overwrite")
            self.assertEqual(forced.returncode, 0)

    def test_batch_finalize_auto_verdict_report_and_conflicts(self):
        from PIL import Image, ImageDraw
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            gen_dir = tmp / "gen"
            gen_dir.mkdir()
            for name, stray in (("A_gen.png", False), ("B_gen.png", True)):
                im = Image.new("RGB", (600, 600), (250, 250, 249))
                d = ImageDraw.Draw(im)
                d.rectangle((150, 150, 450, 450), fill=(40, 40, 60))
                if stray:
                    d.rectangle((20, 540, 40, 560), fill=(40, 40, 60))
                im.save(gen_dir / name)
            out = tmp / "final"
            report = tmp / "qc.json"
            p = run_cli(SCRIPTS / "finalize.py", "--input-dir", gen_dir, "--strip-suffix", "_gen",
                        "--out-dir", out, "--sizes", "512", "--jpg", "--report", report)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            data = json.loads(p.stdout)
            self.assertEqual(data["mode"], "batch")
            self.assertEqual((data["pass"], data["warn"], data["fail"]), (1, 1, 0))
            self.assertEqual(data["issues_total"], 1)
            self.assertEqual(data["issues"][0]["stem"], "B")
            self.assertEqual(data["issues"][0]["auto_verdict"], "warn")
            self.assertIn("isolated_islands:1", data["issues"][0]["auto_reasons"])
            for stem in ("A", "B"):
                self.assertTrue((out / f"{stem}_512.png").is_file())
                self.assertTrue((out / f"{stem}_512.jpg").is_file())
            rep = json.loads(report.read_text("utf8"))
            self.assertEqual(rep["total"], 2)
            self.assertEqual(len(rep["items"]), 2)
            self.assertFalse(data["network"])
            self.assertEqual(data["new_credits"], "0")

            again = run_cli(SCRIPTS / "finalize.py", "--input-dir", gen_dir, "--strip-suffix", "_gen",
                            "--out-dir", out, "--sizes", "512", "--jpg")
            self.assertEqual(again.returncode, 2)
            self.assertIn("--overwrite", json.loads(again.stdout)["error"])

            ref, _ = make_synthetic(tmp)
            with_ref = run_cli(SCRIPTS / "finalize.py", "--input-dir", gen_dir,
                               "--out-dir", tmp / "f2", "--reference", ref)
            self.assertEqual(with_ref.returncode, 2)
            self.assertIn("--reference", json.loads(with_ref.stdout)["error"])


if __name__ == "__main__":
    unittest.main()
