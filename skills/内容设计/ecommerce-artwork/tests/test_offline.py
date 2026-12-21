"""Budget, replay, contract, artifact tests. Fake provider only, no account access."""

import os
import json
import csv
from pathlib import Path
from decimal import Decimal as D
import subprocess
import sys
import tempfile
import shutil
import unittest
from unittest.mock import patch, Mock

W = Path(__file__).resolve().parent
ROOT = W.parent
K = Path(os.environ.get("ECOMMERCE_TEST_SKILL", ROOT)).resolve()
sys.path.insert(0, str(K / "scripts"))
# The test can also point at a freshly installed copy.
import artwork as art  # noqa: E402
import picwish_api as api  # noqa: E402
import inventory  # noqa: E402
import scarf  # noqa: E402

os.environ.pop("PICWISH_API_KEY", None)


class Offline:
    def __init__(self, img):
        self.account_ref = "demo-account"
        self.funds = D(40)
        self.img = img
        self.spends = {}
        self.reported = {}
        self.models = {}
        self.fail = None
        self.sent = 0
        self.queries = 0
        self.checks = 0
        self.downloads = 0
        self.lock = art.threading.Lock()

    def balance(self):
        self.checks += 1
        if self.fail == "reconcile" and self.checks > 1:
            raise art.Issue("Simulated post-charge account read failure.")
        return {"total": str(self.funds)}

    def create(self, endpoint, form):
        with self.lock:
            self.sent += 1
            self.funds -= D(self.spends.get(self.sent, ".5"))
            if self.fail == "post":
                raise art.Issue("Simulated lost response.")
            return "simulated" + str(self.sent)

    def poll(self, endpoint, task, timeout):
        self.queries += 1
        if self.fail == "get" or self.fail == "second" and task == "simulated2":
            raise art.Issue("Simulated query timeout.")
        if self.fail == "state":
            return {"state": -2}
        n = int(task[len("simulated") :])
        return {
            "state": 1,
            "image": "stub",
            "type": self.models.get(n),
            "use_point": self.reported.get(n),
        }

    def result_bytes(self, value):
        self.downloads += 1
        if self.fail == "download":
            raise art.Issue("Download interrupted.")
        return self.img


class TestRuntimePaths(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "macOS /var symlink regression")
    def test_relative_resolves_private_var_alias(self):
        source = Path("/private/var/folders/example/source.png")
        work = Path("/var/folders/example/work")
        self.assertEqual(art.relative(source, work), "../source.png")


class TestScarfGeometry(unittest.TestCase):
    def test_ocr_rotation_coordinates(self):
        line = {"x": 0.1, "y": 0.2, "width": 0.2, "height": 0.1, "text": "WOOL"}
        points, mapped = scarf._boxes_for_rotation([line], 0, 100, 200, 2, (10, 20))
        self.assertEqual(mapped[0]["box"], (20, 160, 40, 180))
        self.assertEqual(len(points), 4)
        for rotation in (90, 180, 270):
            points, mapped = scarf._boxes_for_rotation([line], rotation, 100, 200, 2, (10, 20))
            self.assertEqual(len(points), 4)
            x0, y0, x1, y1 = mapped[0]["box"]
            self.assertTrue(10 <= x0 < x1 <= 110)
            self.assertTrue(20 <= y0 < y1 <= 220)

    def test_dependency_report_has_automatic_remediation(self):
        missing = scarf.dependency_report(["PIL", "numpy", "scipy"], True)
        self.assertFalse(missing["ready"])
        self.assertEqual(missing["missing_packages"], ["Pillow", "NumPy", "SciPy"])
        self.assertIn("pip install", missing["install_command"])
        self.assertIn("复检", missing["next"])
        no_vision = scarf.dependency_report([], False)
        self.assertFalse(no_vision["ready"])
        self.assertIsNone(no_vision["install_command"])
        self.assertIn("Swift/Vision", no_vision["next"])
        ready = scarf.dependency_report([], True)
        self.assertTrue(ready["ready"])
        self.assertIn("已就绪", ready["next"])


class TestArt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="ecommerce-proof-")
        cls.dir = Path(cls.tmp.name)
        subprocess.run(["node", W / "fixtures.cjs", cls.dir, K], check=True)
        cls.guards = [
            patch.object(art, "api_key", side_effect=AssertionError("secret access")),
            patch.object(api, "keychain_key", side_effect=AssertionError("secret access")),
            patch("socket.getaddrinfo", side_effect=AssertionError("network")),
            patch("socket.socket.connect", side_effect=AssertionError("network")),
        ]
        for mock in cls.guards:
            mock.start()

    @classmethod
    def tearDownClass(cls):
        for mock in cls.guards:
            mock.stop()
        cls.tmp.cleanup()

    def setUp(self):
        self.work = self.dir / self._testMethodName
        self.work.mkdir()
        self.offline = Offline((self.dir / "alpha.png").read_bytes())

    def plan(self, names="ab", route="cutout"):
        f = self.work / "items.csv"
        with f.open("w", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(["source", "route", "sku", "slot", "mask"])
            for i, s in enumerate(names):
                writer.writerow(["../" + s + ".png", route, "=C" + str(i), "a" + str(i + 1), ""])
        opts = art.parser().parse_args(["plan", "--work", str(self.work), "--csv", str(f)])
        return art.make_plan(opts, self.work)

    def go(self, quote, cap="1", workers=1):
        with art.exclusive(self.work):
            # Simulate a separately accepted quote; execution rechecks the live balance.
            ticket = art.present_quote(
                self.work,
                quote,
                with_balance=cap is not None,
                make_client=lambda: Offline(self.offline.img),
            )
            return art.execute(
                self.work,
                quote["plan"],
                cap=cap,
                workers=workers,
                make_client=lambda: self.offline,
                confirmed=cap is not None,
                expect=ticket.get("expect"),
            )

    def job(self):
        return next((self.work / "jobs").iterdir())

    def test_01_math(self):
        self.assertEqual(art.estimate(4000, balance="1200")["shortfall"], "800")
        self.assertEqual(art.estimate(4000, skipped=40)["estimate"], "1980")
        self.assertEqual(art.estimate(4000, direct=200)["estimate"], "2500")
        self.assertEqual(art.estimate(4000, redo=200)["estimate"], "2600")
        self.assertRaises(art.Issue, art.estimate, 20, 1, 2, 18)
        for a in ("NaN", "Infinity", "-1", "1e80", "0.00000000005"):
            self.assertRaises(art.Issue, art.points, a)

    def test_02_cap(self):
        q = self.plan("ab")
        self.assertRaises(art.Issue, self.go, q, "0.5")
        self.assertEqual((self.offline.sent, self.offline.checks), (0, 0))
        self.offline.funds = D(".5")
        self.assertTrue(self.go(q)["errors"])
        self.assertEqual(self.offline.sent, 0)

    def test_03_duplicate_replay(self):
        q = self.plan("aba")
        self.assertEqual((q["items"], q["unique_jobs"], q["new_credits"]), (3, 2, "1"))
        self.assertFalse(self.go(q)["errors"])
        self.assertFalse(self.go(q, "0")["network"])
        self.assertEqual(self.offline.sent, 2)
        self.assertEqual(self.plan("ba")["new_credits"], "0")
        self.assertFalse(self.go(q, None)["network"])

    def test_04_lost_post(self):
        q = self.plan()
        self.offline.fail = "post"
        self.assertTrue(self.go(q)["errors"])
        self.assertTrue(self.go(q, None)["blocked"])
        self.assertRaises(art.Issue, self.go, q)
        self.assertEqual((self.offline.sent, self.offline.queries), (1, 0))
        self.assertTrue(art.hold_code(self.work))

    def test_05_resume_missing_source(self):
        q = self.plan("a")
        self.offline.fail = "get"
        self.assertTrue(self.go(q)["errors"])
        self.assertRaises(art.Issue, self.go, q)
        self.offline.fail = None
        with patch.object(art, "recipe", side_effect=AssertionError("source needed during GET")):
            self.assertFalse(self.go(q, None)["errors"])
        self.assertFalse(art.hold_code(self.work))
        self.assertEqual(self.offline.sent, 1)

    def test_06_bad_charge(self):
        for i in range(3):
            with self.subTest(case=i):
                self.work = self.dir / ("charge" + str(i))
                self.work.mkdir()
                self.offline = Offline((self.dir / "alpha.png").read_bytes())
                q = self.plan()
                self.offline.spends[1] = "1"
                if i != 1:
                    self.offline.reported[1] = "1"
                if i == 2:
                    self.offline.fail = "get"
                self.assertTrue(self.go(q)["errors"])
                self.offline.fail = None
                self.assertTrue(self.go(q, None)["errors"])
                self.assertRaises(art.Issue, self.go, q)
                self.assertEqual(self.offline.sent, 1)
                self.assertTrue(self.plan()["unsettled_plan"])

    def test_07_no_per_task_receipt(self):
        q = self.plan("abcd")
        self.offline.spends[2] = "1"
        self.assertTrue(self.go(q, "2")["errors"])
        self.assertEqual(self.offline.sent, 2)
        self.assertRaises(art.Issue, self.go, q, "2")
        self.assertTrue(self.go(q, None)["errors"])

    def test_08_model_mismatch(self):
        q = self.plan("ab", "retouch")
        self.offline.spends[1] = "3"
        self.offline.models[1] = "9"
        self.assertTrue(self.go(q, "6")["errors"])
        self.assertRaises(art.Issue, self.go, q, "6")
        self.assertEqual(self.offline.sent, 1)

    def test_09_last_balance_interrupted(self):
        q = self.plan("a")
        self.offline.fail = "reconcile"
        self.assertTrue(self.go(q)["errors"])
        self.assertRaises(art.Issue, self.go, q)
        self.offline.fail = None
        self.assertFalse(self.go(q, None)["errors"])
        self.assertFalse(self.go(q, "0")["network"])
        self.assertEqual(self.offline.sent, 1)

    def test_10_conflicting_receipts(self):
        q = self.plan()
        self.offline.reported[1] = "1.5"
        self.offline.fail = "download"
        self.assertTrue(self.go(q)["errors"])
        self.offline.reported[1] = ".5"
        self.offline.fail = None
        self.assertTrue(self.go(q, None)["errors"])
        self.assertRaises(art.Issue, self.go, q)
        self.assertEqual(self.offline.sent, 1)
        data = json.loads((self.job() / "job.json").read_text())
        self.assertTrue(data["conflict"])
        self.assertEqual(data["reported_credits"], "1.5")

    def test_11_cache_missing(self):
        q = self.plan("a")
        self.go(q)
        (self.job() / "image.png").rename(self.work / "old.png")
        self.assertRaises(art.Issue, self.go, q)
        self.assertFalse(self.go(q, None)["errors"])
        self.assertEqual(self.offline.sent, 1)
        self.job().rename(self.work / "moved")
        self.assertRaises(art.Issue, self.go, q)
        self.assertRaises(art.Issue, self.plan, "a")
        self.assertEqual(self.offline.sent, 1)

    def test_12_input_drift(self):
        f = self.dir / "alias.png"
        shutil.copyfile(self.dir / "a.png", f)
        q = self.plan(["a", "alias"])
        self.assertEqual(q["duplicate_rows"], 1)
        shutil.copyfile(self.dir / "b.png", f)
        self.assertRaises(art.Issue, self.go, q)
        self.assertEqual(self.offline.sent, 0)

    def test_13_plan_drift_and_lock(self):
        q = self.plan()
        with art.exclusive(self.work):
            self.assertRaises(art.Issue, self.go, q)
        f = self.work / "plans" / (q["plan"] + ".json")
        f.write_text(f.read_text().replace("cutout", "retouch"))
        self.assertRaises(art.Issue, self.go, q)
        self.assertEqual(self.offline.sent, 0)

    def test_14_negative(self):
        q = self.plan()
        self.offline.fail = "state"
        self.assertTrue(self.go(q)["errors"])
        self.assertRaises(art.Issue, self.go, q)
        self.assertEqual(self.offline.sent, 1)

    def test_15_routes_masks(self):
        def recipe(route, base="a", mask=None):
            return art.recipe(
                self.dir / (base + ".png"), route, None if not mask else self.dir / (mask + ".png")
            )

        self.assertEqual(recipe("cutout")["params"]["outline_border"], 0)
        self.assertEqual(recipe("retouch")["params"]["type"], 1)
        self.assertEqual(recipe("correct")["params"]["type"], 4)
        self.assertEqual(recipe("matte")["credits"], "5")
        self.assertEqual(recipe("erase", "a", "mask2")["credits"], "1")
        for m in (None, "alpha", "mask0", "mask3", "mask4"):
            self.assertRaises(art.Issue, recipe, "erase", "a", m)
        self.assertRaises(art.Issue, recipe, "cutout", "a", "mask1")
        self.assertEqual(recipe("enhance", "px2048")["credits"], "2")
        self.assertEqual(recipe("enhance", "px2049")["credits"], "3")
        self.assertRaises(art.Issue, recipe, "enhance", "px4097")
        self.assertRaises(art.Issue, recipe, "translate-ja", "px6001")
        self.assertEqual(recipe("translate-ja", "px4097")["field"], "image_url")
        self.assertEqual(recipe("clothes")["field"], "clothes_masks")
        self.assertRaises(art.Issue, recipe, "local", "a")
        self.assertFalse(recipe("local", "alpha")["endpoint"])

    def test_16_http(self):
        client = api.Client("test-fixture")
        for url in (
            "http://techsz.aoscdn.com/download",
            "https://bad.invalid/x",
            "https://x@techsz.aoscdn.com/x",
            "https://techsz.aoscdn.com:123/x",
        ):
            self.assertRaises(api.Issue, api.url_parts, url)
        self.assertRaises(api.Issue, api.check_response, {"status": 400, "data": {}})
        with patch.object(client, "_request", return_value=b"image") as req:
            client.result_bytes("https://wxtechsz.oss-cn-shenzhen.aliyuncs.com/img?a=1\\u0026b=2")
            self.assertEqual(
                req.call_args.args, ("GET", "wxtechsz.oss-cn-shenzhen.aliyuncs.com", "/img?a=1&b=2")
            )
            self.assertFalse(req.call_args.kwargs)

    def test_17_429(self):
        client = api.Client("test-fixture")
        with (
            patch.object(api.http.client, "HTTPSConnection") as connection,
            patch.object(api.time, "sleep"),
        ):
            first, second = Mock(status=429), Mock(status=200)
            first.getheader.return_value = "0"
            second.read.return_value = b"ok"
            c = connection.return_value
            c.getresponse.side_effect = [first, second]
            self.assertEqual(client._request("GET", "public.invalid", "/x"), b"ok")
            self.assertEqual(c.request.call_count, 2)
            c.getresponse.side_effect = [first, second]
            self.assertRaises(api.Issue, client._request, "POST", api.HOST, "/test")
            self.assertEqual(c.request.call_count, 3)

    def test_18_states(self):
        client = api.Client("test-fixture")
        with patch.object(api.time, "sleep"), patch.object(client, "_api") as request:
            request.side_effect = [{"state": 0}, {"state": 3}, {"state": 1}]
            self.assertEqual(client.poll("visual/segmentation", "stub", 60)["state"], 1)
            self.assertEqual(request.call_count, 3)
            request.side_effect = [{"state": -3}]
            self.assertEqual(client.poll("visual/segmentation", "stub", 60)["state"], -3)

    def test_19_multiple_workers(self):
        q = self.plan("abcd")
        self.offline.fail = "second"
        self.assertTrue(self.go(q, "2", 2)["errors"])
        self.assertIn(self.offline.sent, [2, 3])
        self.offline.fail = None
        self.assertFalse(self.go(q, None, 2)["errors"])
        self.assertFalse(self.go(self.plan("abcd"), "2", 2)["errors"])
        self.assertEqual(self.offline.sent, 4)

    def test_20_local(self):
        q = self.plan(["alpha", "alpha"], "local")
        self.assertFalse(self.go(q, "0")["network"])
        self.assertEqual(self.offline.sent, 0)
        argv = [
            "render",
            "--plan",
            q["plan"],
            "--work",
            str(self.work),
            "--out",
            str(self.work / "export"),
            "--proof",
            "--jpg",
            "--contact",
            "--sizes",
            "1088,1600",
        ]
        self.assertEqual(art.render_plan(art.parser().parse_args(argv), self.work), 0)
        out = self.work / "export"
        with (out / "review.csv").open(encoding="utf-8-sig") as stream:
            rows = list(csv.reader(stream))
            self.assertEqual(rows[1][0], rows[2][0])
            self.assertTrue(rows[1][1].startswith("'="))
        qa = json.loads(next(out.glob("*/qa.json")).read_bytes())
        for item in qa["outputs"]:
            self.assertEqual(item["nonwhite_background"], 0)
            self.assertGreater(min(item["margins"]), 0)
            self.assertAlmostEqual(item["visible_fill"], 0.9, delta=0.01)
        snap = art.probe((out / "preview-001.jpg").read_bytes())
        self.assertEqual((snap["width"], snap["height"]), (320, 356))

    def test_21_inventory(self):
        folder = self.work / "fixtures"
        folder.mkdir()
        for name in ("photo1", "white", "alpha", "px6001", "a"):
            shutil.copy(self.dir / (name + ".png"), folder)
        shutil.copy(self.dir / "photo1.png", folder / "duplicate.png")
        (folder / "bad.jpg").write_bytes(b"broken")
        summary = inventory.inventory(folder, self.work / "survey")
        self.assertEqual(
            summary["unique_by_kind"], {"photo": 1, "white-check": 0, "alpha": 1, "inspect": 3}
        )
        self.assertEqual((summary["duplicate_rows"], summary["invalid"]), (1, 1))
        self.assertRaises(art.Issue, inventory.inventory, folder, folder / "results")

    def test_22_cache_corrupt(self):
        q = self.plan("a")
        self.go(q)
        (self.job() / "image.png").write_bytes(b"broken")
        self.assertRaises(art.Issue, self.go, q)
        self.assertRaises(art.Issue, self.go, q, None)
        self.assertEqual(self.offline.sent, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
