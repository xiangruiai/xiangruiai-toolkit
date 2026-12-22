import json
import os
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
    def test_installer_no_desktop_and_existing_key_are_unattended(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            env = {"HOME": td, "USERPROFILE": td, "WORKBUDDY_HOME": str(Path(td) / ".workbuddy"),
                   "ECOMMERCE_ARTWORK_HOME": str(Path(td) / "data"), "CI": "true",
                   "ARK_API_KEY": "", "ECOMMERCE_ARK_KEY_FILE": ""}
            sentinel = "dummy-test-credential-not-for-use"
            with patch.dict(os.environ, env):
                for key, status in (("", "unavailable"), (sentinel, "already_configured")):
                    os.environ["ARK_API_KEY"] = key
                    receipt = run_cli(ROOT / "install.py", "--agent", "workbuddy")
                    self.assertEqual(receipt.returncode, 0)
                    self.assertNotIn(sentinel, receipt.stdout + receipt.stderr)
                    data = json.loads(receipt.stdout)
                    self.assertTrue(data["installed"])
                    self.assertEqual(data["key_prompt"], status)
                    self.assertEqual(data["key_configured"], bool(key))
                    self.assertFalse(data["network"])
                    self.assertFalse(data["verified_online"])
                    self.assertEqual(data["images_sent"], 0)
                self.assertFalse(list(Path(td).rglob("ark.json")))

    def test_setup_reports_three_routes_and_zero_network(self):
        p = run_cli(SCRIPTS / "ecommerce.py", "setup", "--skip-key-check")
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        self.assertEqual(data["skill_version"], "4.5.0")
        self.assertEqual(data["default_standard"], "clean")
        self.assertEqual(set(data["routes"]), {"local", "cutout", "refine"})
        self.assertFalse(data["quote_required_before_charge"])
        self.assertEqual(data["quote_policy"], "on_request")
        self.assertFalse(data["local_cutout"])
        self.assertEqual([m.lower() for m in data["ark_api"]["models"]], ["seedream 5.0 flash", "seedream 5.5"])
        self.assertIsNone(data["key_configured"])
        self.assertEqual(data["new_cost_cny"], "0.00")
        self.assertFalse(data["network"])
        self.assertEqual(data["ark_api"]["default_model"], "doubao-seedream-5-0-flash-260915")
        self.assertEqual(data["ark_api"]["scripts"], "scripts/arkgen.py")
        self.assertEqual(data["ark_api"]["default_unit_cny"], 0.12)
        self.assertIsNone(data["ark_api"]["configured"])

    def test_install_manifest_lists_runtime_references_and_tests(self):
        import install
        files = set(install.FILES)
        self.assertEqual(len(files), len(install.FILES))
        for item in files:
            self.assertTrue((ROOT / item).is_file(), item)
        public = {p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*")
                  if p.is_file() and p.suffix in {".py", ".swift", ".yaml"}}
        self.assertEqual(public, {p for p in files if p.endswith((".py", ".swift", ".yaml"))})
        self.assertNotIn("package.json", files)
        self.assertIn("LICENSE", files)
        self.assertIn("scripts/workflow.py", files)
        self.assertIn("scripts/arkgen.py", files)
        self.assertTrue(all(Path(item).suffix not in {".json", ".csv", ".png", ".jpg", ".zip"}
                            for item in files))
        import re
        for name in files:
            content = (ROOT / name).read_text("utf8")
            self.assertIsNone(re.search(r"ark-[0-9a-f]{8}-", content), name)

    def test_workbuddy_install_upgrade_refusal_and_backup(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            env = {"WORKBUDDY_HOME": str(tmp / "test-home"), "ECOMMERCE_ARTWORK_HOME": str(tmp / "private")}
            with patch.dict(os.environ, env):
                args = [ROOT / "install.py", "--agent", "workbuddy", "--skip-key-check"]
                res = run_cli(*args)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                dest = tmp / "test-home" / "skills" / "ecommerce-artwork"
                self.assertEqual(Path(json.loads(res.stdout)["location"]), dest)
                self.assertTrue(json.loads(res.stdout)["new_install"])
                self.assertFalse(json.loads(run_cli(*args).stdout)["new_install"])
                (dest / "README.md").write_text("modified", "utf8")
                self.assertNotEqual(run_cli(*args).returncode, 0)
                got = run_cli(*args, "--upgrade")
                self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
                backup = Path(json.loads(got.stdout)["previous_version_backup"][0])
                self.assertEqual((backup / "README.md").read_text("utf8"), "modified")
                self.assertEqual((dest / "README.md").read_bytes(), (ROOT / "README.md").read_bytes())

    def test_missing_dependencies_preserve_existing_copy(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            dest = base / "ecommerce-artwork"
            dest.mkdir()
            marker = dest / "README.md"
            marker.write_text("original")
            cmd = [sys.executable, "-B", "-S", str(ROOT / "install.py"), "--dest", str(base),
                   "--upgrade", "--skip-key-check"]
            p = subprocess.run(cmd, capture_output=True, timeout=60,
                               env={**os.environ, "ECOMMERCE_ARTWORK_NO_FALLBACK": "1", "PYTHONPATH": ""})
            self.assertEqual(p.returncode, 1, p.stderr)
            self.assertFalse(json.loads(p.stdout)["installed"])
            self.assertEqual(marker.read_text(), "original")
            self.assertEqual(len(list(dest.iterdir())), 1)

    def test_install_accepts_symlink_to_current_source_only(self):
        import install
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            try:
                (base / "ecommerce-artwork").symlink_to(ROOT, target_is_directory=True)
            except OSError as exc:
                if getattr(exc, "winerror", None) == 1314:
                    self.skipTest("This Windows account cannot create symlinks")
                raise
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

    def test_auth_and_fresh_install_reminder_use_only_private_configuration(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            env = {"HOME": td, "USERPROFILE": td, "ARK_API_KEY": "", "ECOMMERCE_ARK_KEY_FILE": "",
                   "WORKBUDDY_HOME": str(home / ".workbuddy"), "ECOMMERCE_ARTWORK_HOME": str(home / "data")}
            with patch.dict(os.environ, env):
                receipt = run_cli(ROOT / "install.py", "--agent", "workbuddy", "--no-prompt")
                self.assertEqual(receipt.returncode, 0, receipt.stderr)
                status = json.loads(receipt.stdout)
                self.assertFalse(status["key_configured"])
                self.assertIn("隐藏输入框", status["next"])
                cli = Path(status["location"]) / "scripts" / "ecommerce.py"
                sentinel = "dummy-noncredential-for-stdin-test"
                def submit():
                    return subprocess.run([sys.executable, "-B", str(cli), "auth", "--stdin"],
                                          input=sentinel, capture_output=True, text=True, timeout=45)
                sent, again = submit(), submit()
                info = run_cli(cli, "setup")
                self.assertEqual((sent.returncode, again.returncode, info.returncode), (0, 2, 0))
                self.assertTrue(json.loads(info.stdout)["key_configured"])
                self.assertFalse(json.loads(sent.stdout)["verified_online"])
                for response in (sent, again, info):
                    self.assertNotIn(sentinel, response.stdout + response.stderr)
                path = home / ".config" / "ecommerce-artwork" / "ark.json"
                self.assertEqual(json.loads(path.read_bytes())["api_key"], sentinel)
                if os.name != "nt":
                    self.assertEqual(path.stat().st_mode & 0o077, 0)
                self.assertFalse(list(cli.parents[1].rglob("ark.json")))

    def test_declared_commands_exist_in_skill_docs(self):
        text = (ROOT / "SKILL.md").read_text("utf8")
        for path in ("SKILL.md", "README.md", "agents/openai.yaml", "references/commands.md",
                     "references/batches.md", "references/quality.md", "references/generation.md"):
            body = (ROOT / path).read_text("utf8")
            self.assertIn("1088×1088 JPG", body, path)
            self.assertNotIn("两张 PNG", body, path)
        self.assertIn("delivery_dirs", text)
        self.assertIn("scripts/recognize.py", text)
        self.assertIn("scripts/finalize.py", text)
        self.assertIn("scripts/arkgen.py", text)
        self.assertIn("Seedream 5.5", text)
        self.assertIn("6–8x", text)
        self.assertIn("--plan", text)
        self.assertIn("--max-cost-cny", text)
        self.assertIn("--input-dir", text)
        for word in ("cutout", "--standard preserve", "零文字", "挂牌", "全品类", "品牌标识", "人民币",
                     "--expect", "audit", "detail", "--confirmed", "workbuddy"):
            self.assertIn(word, text)


class Recognition(unittest.TestCase):
    def test_contact_sheets_are_local_and_zero_cost(self):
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
            self.assertEqual(data["new_cost_cny"], "0.00")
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
            self.assertEqual(data["new_cost_cny"], "0.00")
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
            self.assertEqual(data["new_cost_cny"], "0.00")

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
