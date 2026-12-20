"""End-to-end tests with a temporary desktop, synthetic photos and a fake provider."""

import contextlib
import csv
import io
import json
import os
from pathlib import Path
import shutil
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_offline import K, W, Offline, art
import credentials
import ecommerce as ec
import runtime


class UserWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="ecommerce-desktop-")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.samples = Path(cls.tmp.name).resolve()
        subprocess.run(["node", W / "fixtures.cjs", cls.samples, K], check=True, env=runtime.child_env())

    def setUp(self):
        self.sandbox = self.samples / self._testMethodName
        self.desk = self.sandbox / "Desktop"
        self.desk.mkdir(parents=True)
        self.work = self.sandbox / "private"
        self.fake = Offline((self.samples / "alpha.png").read_bytes())
        self.fake.account_ref = "demo-account"
        for guard in (
            patch.object(ec, "desktop", return_value=self.desk),
            patch.object(ec, "home", return_value=self.sandbox / "account"),
            patch.object(
                credentials, "system_secret", side_effect=AssertionError("unexpected secret access")
            ),
            patch.object(art, "api_key", side_effect=AssertionError("unexpected secret access")),
            patch("socket.getaddrinfo", side_effect=AssertionError("unexpected DNS")),
            patch("socket.socket.connect", side_effect=AssertionError("unexpected network")),
        ):
            guard.start()
            self.addCleanup(guard.stop)

    def photo(self, name, source="photo1.png"):
        dest = self.desk / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.samples / source, dest)
        return dest

    def args(self, *argv):
        return ec.parser().parse_args(list(map(str, argv)))

    def call(self, *argv):
        with art.exclusive(self.work):
            return ec.workflow(self.args(*argv), self.work, make_client=lambda: self.fake)

    def test_installer_uses_exact_manifest_and_preserves_a_modified_copy(self):
        package = runpy.run_path(str(K / "install.py"))
        install = package["install"]
        location, fresh = install(self.sandbox / "skills")
        self.assertTrue(fresh)
        self.assertEqual(
            set(package["FILES"]),
            {p.relative_to(location).as_posix() for p in location.rglob("*") if p.is_file()},
        )
        self.assertFalse(install(location.parent)[1])
        local_change = location / "README.md"
        local_change.write_text("locally edited", encoding="utf8")
        with self.assertRaises(ValueError):
            install(location.parent)
        self.assertEqual(local_change.read_text("utf8"), "locally edited")

    def test_installer_avoids_duplicate_codex_discovery(self):
        package = runpy.run_path(str(K / "install.py"))
        with (
            patch.dict(os.environ, CODEX_HOME=str(self.sandbox / ".codex")),
            patch.object(Path, "home", return_value=self.sandbox),
        ):
            from argparse import Namespace

            args = Namespace(agent="codex", dest=None)
            self.assertEqual(package["folder"](args), self.sandbox / ".agents/skills")
            native = self.sandbox / ".codex/skills"
            package["install"](native)
            self.assertEqual(package["folder"](args), native)
            args.agent = "gemini"
            self.assertEqual(package["folder"](args), self.sandbox / ".gemini/skills")

    def test_single_desktop_and_reuse(self):
        original = self.photo("白色 杯.png")
        first = self.call("cutout", "--desktop", "白色 杯", "--max-credits", "0.5")
        self.assertEqual(first["status"], "ready_for_review")
        self.assertEqual(first["balance_change"], first["charged"])
        self.assertEqual(first["charged"], "0.5")
        result = first["results"]
        self.assertTrue(all(Path(p).is_file() for p in result["first"].values()))
        folder = Path(result["directory"])
        for n in (1088, 1600):
            for directory in ("白底", "透明", "校样"):
                file = folder / directory / ("白色 杯-%d.png" % n)
                self.assertEqual(ec.inspect(file.read_bytes())["width"], n)
        second = self.call(
            "cutout",
            "--input",
            original.rename(self.desk / "new.png"),
            "--max-credits",
            "0",
            "--sizes",
            "512",
            "--jpg",
        )
        self.assertEqual(second["cached"], 1)
        self.assertFalse(second["network"])
        self.assertTrue(Path(second["results"]["first"]["white"]).with_suffix(".jpg").is_file())
        self.assertEqual(self.fake.sent, 1)

    def test_never_guess_a_file(self):
        self.photo("商品.png")
        self.photo("商品.jpg", "rotated.jpg")
        for scope in [
            (),
            ("--desktop", "商品"),
            ("--desktop", "商"),
            ("--desktop", "../"),
            ("--folder", self.desk),
        ]:
            with self.assertRaises(ec.Choice):
                self.call("cutout", *scope, "--max-credits", "0.5")
        self.assertEqual(self.fake.checks, 0)

    def test_offline_quotes_and_caps(self):
        source = self.photo("新品/一号.png")
        self.photo("新品/copy.png")
        self.photo("新品/二号.png", "photo2.png")
        scope = ("--desktop-folder", "新品")
        q = self.call("quote", *scope)
        self.assertEqual((q["unique_jobs"], q["duplicate_rows"], q["new_credits"]), (2, 1, "1"))
        for opts in [
            (),
            ("--max-credits", "0"),
            ("--max-credits", "1"),
            ("--max-credits", "0.5", "--expect", q["expect"]),
        ]:
            self.assertTrue(self.call("cutout", *scope, *opts)["needs_authorization"])
        self.assertFalse(q["network"])
        self.assertEqual(self.fake.checks, 0)
        self.photo("新品/一号.png", "photo2.png")
        with self.assertRaises(art.Issue):
            self.call("cutout", *scope, "--max-credits", "1", "--expect", q["expect"])
        self.assertEqual(self.fake.sent, 0)
        self.photo(source)
        run = self.call("cutout", *scope, "--max-credits", "1", "--expect", q["expect"], "--sizes", "256")
        self.assertEqual(self.fake.sent, 2)
        self.assertEqual(run["duplicates"], 1)
        self.assertEqual(run["results"]["framed"], 2)
        self.assertTrue(Path(run["results"]["preview"]).is_file())
        self.assertEqual(len(Path(run["results"]["list"]).read_text("utf-8-sig").splitlines()), 4)

    def test_recursive_scope_and_unsafe_items(self):
        self.photo("新品/good.png", "alpha.png")
        self.photo("新品/.hidden.png")
        self.photo("新品/more/photo.png")
        self.photo("新品/output/校样/plan.json")
        self.photo("新品/output/old.png")
        self.photo("新品/only.hEIC")
        self.photo("新品/copy/hole.png", "hole.png")
        self.photo("新品/copy/empty.png", "white.png")
        (self.desk / "新品/invalid.jpg").write_bytes(b"bad image")
        work = self.desk / "新品/receipts"
        self.photo("新品/receipts/leak.png")
        with art.exclusive(work):
            opt = self.args("quote", "--desktop-folder", "新品", "--recursive")
            q = ec.workflow(opt, work)
        self.assertEqual((q["items"], q["excluded"], q["new_credits"]), (2, 4, "0.5"))
        p = self.call("cutout", "--desktop-folder", "新品", "--sizes", "256", "--max-credits", "0")
        self.assertEqual(p["status"], "partial")
        self.assertEqual(p["results"]["framed"], 1)
        self.assertEqual(p["results"]["excluded"], 2)
        self.assertEqual(self.fake.checks, 0)

    def test_suspicious_transparency_and_blank_photos(self):
        for filename in ["white.png", "hole.png"]:
            with self.assertRaises(ec.Choice):
                self.call("cutout", "--input", self.samples / filename, "--max-credits", "0.5")
        self.assertEqual(self.fake.sent, 0)

    def test_does_not_overwrite_or_nest_output(self):
        original = self.photo("新品/photo.png")
        dest = self.desk / "新品/result"
        with self.assertRaises(art.Issue):
            self.call("cutout", "--input", original, "--out", self.desk, "--max-credits", "0.5")
        with self.assertRaises(art.Issue):
            self.call("cutout", "--input", original, "--angle", "nan", "--max-credits", "0.5")
        with self.assertRaises(art.Issue):
            ec.target_for(
                self.args("cutout", "--folder", original.parent, "--out", dest),
                [original],
                original.parent,
            )
        self.assertEqual(self.fake.checks, 0)

    def test_dangerous_csv_names_and_plan_png(self):
        self.photo("plan.png", "alpha.png")
        self.photo("=1+1.png", "alpha.png")
        for name in ("plan", "=1+1"):
            p = self.call("cutout", "--desktop", name, "--sizes", "256")
            dest = Path(p["results"]["directory"])
            self.assertTrue((dest / "校样/plan.json").is_file())
            check = json.loads((dest / "校样/检查记录" / (name + ".json")).read_text("utf8"))
            self.assertEqual(check["outputs"][0]["nonwhite_background"], 0)
        with Path(p["results"]["list"]).open(encoding="utf-8-sig", newline="") as f:
            self.assertTrue(list(csv.reader(f))[1][3].startswith("'="))

    def test_oriented_photo(self):
        file = self.photo("方向.jpg", "rotated.jpg")
        old = file.read_bytes()
        q = self.call("quote", "--input", file)
        self.assertEqual(q["new_credits"], "0.5")
        saved = next((self.work / "normalized").glob("*.png"))
        meta = ec.inspect(saved.read_bytes())
        self.assertEqual(
            (meta["width"], meta["height"], meta["orientation"], meta["privateMeta"]),
            (128, 154, 1, False),
        )
        self.assertEqual(file.read_bytes(), old)

    def test_requires_configuration_before_network(self):
        file = self.photo("sample.png")
        with patch.object(credentials, "system_secret", return_value=None):
            args = self.args("cutout", "--input", file, "--max-credits", "0.5")
            result = ec.workflow(args, self.work)
        self.assertFalse(result["key_configured"])
        self.assertIn("API Key", result["next"])
        self.assertFalse(result["network"])

    def test_masked_setup_and_failed_auth(self):
        fake_secret = "synthetic-not-a-credential"
        memory = []

        def vault(value=None):
            if value:
                memory.append(value)
            return memory[-1] if memory else None

        with (
            patch.object(credentials, "system_secret", side_effect=vault),
            patch.object(credentials, "prompt", return_value=fake_secret),
            patch.object(credentials, "Client", return_value=self.fake),
        ):
            self.assertFalse(credentials.configured()["key_configured"])
            with patch.object(self.fake, "balance", side_effect=art.Issue("simulated reject")):
                with self.assertRaises(art.Issue):
                    credentials.authorize(gui=True)
            self.assertFalse(memory)
            result = credentials.authorize(gui=True)
            self.assertTrue(result["verified"])
            self.assertNotIn(fake_secret, json.dumps(result))
            self.assertEqual(self.fake.sent, 0)
            self.assertEqual(self.fake.checks, 1)
            with self.assertRaises(art.Issue):
                credentials.authorize(gui=True)
        buf = io.StringIO()
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(buf):
            self.args("auth", "--key", fake_secret)
        self.assertNotIn(fake_secret, buf.getvalue())
        with patch.dict(os.environ, PICWISH_API_KEY=fake_secret):
            self.assertNotIn("PICWISH_API_KEY", runtime.child_env())
            self.assertEqual(credentials.configured()["source"], "environment")

    def test_opt_in_survives_a_new_call_but_never_covers_batches_or_other_accounts(self):
        photo = self.photo("文件夹/图片.png")
        another = self.photo("图片.png", "photo2.png")
        key = "synthetic-test-profile"

        def work(*args):
            with art.exclusive(self.work):
                return ec.workflow(self.args("cutout", "--sizes", "256", *args), self.work)

        with (
            patch.dict(os.environ, PICWISH_API_KEY=key),
            patch.object(ec, "Client", return_value=self.fake),
        ):
            self.assertTrue(work("--input", photo)["needs_authorization"])
            enabled = ec.run(self.args("policy", "--allow-single"))
            self.assertTrue(enabled["single_authorized"])
            self.assertNotIn(key, ec.single_file().read_text("utf8"))
            self.assertEqual(self.fake.checks, 0)
            self.assertTrue(work("--input", photo, "--max-credits", "0")["needs_authorization"])
            self.assertTrue(work("--input", photo, "--person")["needs_authorization"])
            self.assertTrue(work("--input", photo, another)["needs_authorization"])
            self.assertTrue(work("--desktop-folder", "文件夹")["needs_authorization"])
            with patch.dict(os.environ, PICWISH_API_KEY="different-synthetic-account"):
                self.assertTrue(work("--input", photo)["needs_authorization"])
                self.assertFalse(ec.run(self.args("doctor"))["single_authorized"])
            self.assertEqual(self.fake.sent, 0)
            self.assertTrue(ec.run(self.args("doctor"))["single_authorized"])
            run = work("--desktop", "图片")
            self.assertTrue(run["used_single_preference"])
            self.assertEqual(run["charged"], "0.5")
            self.assertFalse(ec.run(self.args("policy", "--require-quote"))["single_authorized"])
            self.assertTrue(work("--input", photo)["needs_authorization"])
            self.assertEqual(self.fake.sent, 1)

    def test_reconcile_and_account_change(self):
        photo = self.photo("photo.png")
        self.fake.fail = "reconcile"
        run = self.call("cutout", "--input", photo, "--max-credits", ".5", "--sizes", "256")
        self.assertEqual(run["status"], "needs_recovery")
        self.assertIsNone(run["charged"])
        self.assertEqual(run["plan"], run["billing_hold"])
        stopped = self.call("cutout", "--input", photo, "--max-credits", ".5")
        self.assertEqual(stopped["billing_hold"], run["plan"])
        self.fake.fail = None
        self.fake.account_ref = "unrelated"
        with self.assertRaises(art.Issue):
            art.execute(self.work, run["plan"], make_client=lambda: self.fake)
        self.assertEqual(self.fake.checks, 2)
        self.fake.account_ref = "demo-account"
        with (
            patch.object(art, "Client", return_value=self.fake),
            patch.object(art, "api_key", return_value="mock"),
        ):
            result = ec.run(self.args("resume", "--work", self.work, "--plan", run["plan"]))
        self.assertIsNone(result["billing_hold"])
        self.assertEqual(result["remaining_new"], 0)
        again = self.call("cutout", "--input", photo, "--max-credits", "0", "--sizes", "256")
        self.assertFalse(again["network"])
        self.assertEqual(self.fake.sent, 1)

    def test_local_retouch_and_reviewed_cache(self):
        photo = self.photo("原片.png")
        mask = self.photo("透明.png", "alpha.png")
        new = self.desk / "new.png"

        def retouch(*extra):
            return subprocess.run(
                ["node", K / "scripts/retouch.cjs", photo, mask, *extra],
                env=runtime.child_env(),
                capture_output=True,
            )

        report = json.loads(retouch().stdout)
        edits = self.desk / "edits.json"
        report["strokes"] = [
            {"mode": "remove", "points": [[32, 28], [40, 30], [40, 35], [32, 36]]},
            {"mode": "restore", "width": 3, "points": [[12, 56], [28, 75]]},
        ]
        edits.write_text(json.dumps(report), encoding="utf8")
        r = retouch(edits, new)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertGreater(json.loads(r.stdout)["modified"], 0)
        report["photo"] = "changed"
        edits.write_text(json.dumps(report), encoding="utf8")
        self.assertNotEqual(retouch(edits, self.desk / "other.png").returncode, 0)
        opts = self.args("remember", "--input", photo, "--master", new, "--angle", "-5")
        with self.assertRaises(art.Issue):
            ec.remember(opts, self.work)
        opts.reviewed = True
        ec.remember(opts, self.work)
        copy = self.photo("改名.png")
        run = self.call("cutout", "--input", copy, "--sizes", "256", "--max-credits", "0")
        self.assertEqual(run["reuse"], 1)
        self.assertFalse(run["network"])
        stored = next((self.work / "reviewed").glob("*/master.png"))
        stored.write_bytes(b"changed")
        with self.assertRaises(ec.Choice):
            self.call("cutout", "--input", copy, "--max-credits", "0.5")
        self.assertEqual(self.fake.sent, 0)


if __name__ == "__main__":
    unittest.main()
