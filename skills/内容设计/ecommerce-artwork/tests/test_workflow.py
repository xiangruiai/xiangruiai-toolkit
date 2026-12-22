"""Offline end-to-end coverage of the three routes. Generated fixtures only."""
import base64
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import sys
import threading
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import arkgen
import credentials
import ecommerce
import pictures
import recognize
import workflow
from test_arkgen import FakeHTTPResponse, successful_doc


def synthetic(color="#AA4020", background=None, count=1, width=256):
    im = Image.new("RGBA" if background is None else "RGB", (width, width),
                   (5, 12, 21, 0) if background is None else background)
    pen = ImageDraw.Draw(im)
    for i in range(count):
        x0 = int(width * (.1 + (.82 * i) / count))
        x1 = x0 + int(width * .68 / count)
        pen.rounded_rectangle((x0, width // 5, x1, 4 * width // 5), width // 30, fill=color)
        pen.rectangle((x0 + 8, width // 2, x1 - 8, width // 2 + 4), fill="#DBB960")
    return im


class Workflow(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.raw = self.root / "原图"
        self.raw.mkdir()
        self.app = self.root / "private"
        self.out = self.root / "result"
        self.guard_key = "offline-key-for-synthetic-only"
        for guard in (
            patch.dict(os.environ, {"ECOMMERCE_ARTWORK_HOME": str(self.app),
                                    "HOME": str(self.root), "USERPROFILE": str(self.root),
                                    "ARK_API_KEY": self.guard_key,
                                    "ECOMMERCE_ARK_KEY_FILE": str(self.root / "unused.json")}),
            patch("socket.socket.connect", side_effect=AssertionError("network")),
            patch("socket.getaddrinfo", side_effect=AssertionError("network")),
        ):
            guard.start()
            self.addCleanup(guard.stop)

    def image(self, name="杯子.png", **opts):
        file = self.raw / name
        file.parent.mkdir(parents=True, exist_ok=True)
        synthetic(**opts).save(file)
        return file

    def cmd(self, *args, parameters=()):
        parsed = ecommerce.parser().parse_args(list(map(str, args)))
        return ecommerce.run(parsed, parameters=list(map(str, parameters)))

    def cli(self, *args, expected=0):
        buf = io.StringIO()
        with redirect_stdout(buf):
            status = ecommerce.main(list(map(str, args)))
        result = buf.getvalue()
        self.assertEqual(status, expected, result[:600])
        self.assertNotIn(self.guard_key, result)
        return json.loads(result)

    def respond(self, request, timeout=None):
        body = json.loads(request.data)
        doc = successful_doc(model=body["model"])
        doc["usage"]["input_images"] = len(body["image"]) if isinstance(body["image"], list) else 1
        bg = None if body["background"] == "transparent" else "white"
        blob = pictures.image_bytes(synthetic(background=bg, width=1600))
        doc["data"][0].update(b64_json=base64.b64encode(blob).decode(), background=body["background"])
        return FakeHTTPResponse(json.dumps(doc).encode())

    def test_quick_proof_uses_delivered_1088_jpeg_without_a_second_encode(self):
        raw = self.image("配件.png", background="tan")
        args = ["quick", "--direct", "--input", raw, "--issue", "external", "--pair"]
        with patch.object(arkgen.urllib.request, "urlopen", side_effect=self.respond) as post, \
                patch.object(arkgen, "_quote", side_effect=AssertionError("not an inquiry")):
            r = self.cli(*args, "--out", self.out)
            self.assertEqual(post.call_count, 1)
            sent = json.loads(post.call_args[0][0].data)
            self.assertEqual(sent["model"], arkgen.FLASH_MODEL)
            self.assertIn("exactly 2", sent["prompt"])
            self.assertIn("hands", sent["prompt"])
            self.assertEqual(r["status"], "ready_for_review")
            self.assertFalse(r["delivery_ready"])
            self.assertEqual(r["detail_required"], 0)
            self.assertEqual(r["expected_count"], 2)
            self.assertNotIn("files", r)
            self.assertNotIn("price_breakdown", r)
            self.assertNotIn("expect", r)
            self.assertIn("数量", r["check"])
            page = Path(r["comparison"])
            largest = next((self.out / "white/1088").glob("*.jpg"))
            self.assertEqual((r["sizes"], r["white_format"]), ([1088], "jpg"))
            self.assertEqual([p for p in (self.out / "white").rglob("*") if p.is_file()], [largest])
            self.assertEqual(sent["size"], "1600x1600")
            self.assertEqual(sent["output_format"], "png")
            self.assertEqual(sent["model"], arkgen.FLASH_MODEL)
            with Image.open(page) as sheet, Image.open(largest) as final, Image.open(raw) as orig:
                self.assertEqual(sheet.format, "PNG")
                self.assertEqual((final.format, final.size, final.mode), ("JPEG", (1088, 1088), "RGB"))
                self.assertEqual(final.getpixel((0, 0)), (255, 255, 255))
                self.assertEqual(sheet.size, (orig.width + 12 + final.width, final.height))
                self.assertEqual(sheet.crop((orig.width + 12, 0, *sheet.size)).tobytes(), final.tobytes())
                y = (sheet.height - orig.height) // 2
                self.assertEqual(sheet.crop((0, y, orig.width, y + orig.height)).tobytes(), orig.tobytes())
            audit = self.cli("audit", "--out", self.out)
            self.assertFalse(audit["delivery_ready"])
            self.assertNotIn("files", audit)
            verified = self.cli("audit", "--out", self.out, "--reviewed")
            self.assertTrue(verified["delivery_ready"])
            self.assertEqual(verified["files"], [str(largest)])
            again = self.cli(*args, "--out", self.root / "reuse", "--max-cost-cny", ".01")
            self.assertEqual((again["requests"], again["reused"]), (0, 1))
            self.assertFalse(again["delivery_ready"])
            post.assert_called_once()

    def test_quick_white_source_with_tab_and_props_needs_one_edit_then_delivers_only_jpeg(self):
        raw = self.image("浅色格纹.png", background="white")
        remove = "左边的黑包及金扣、右下的手表、白外套、沙发边、米色空白布标和金色金属牌"
        with patch.object(arkgen.urllib.request, "urlopen", side_effect=self.respond) as post:
            result = self.cli("quick", "--direct", "--input", raw, "--out", self.out,
                              "--subject", "一条格纹围巾", "--issue", "tag", "--issue", "external",
                              "--remove", remove, "--keep", "原格纹、黑色流苏和摆法")
            self.assertEqual(result["detail_required"], 1)
            self.assertIn(remove, json.loads(post.call_args.args[0].data)["prompt"])
            blocked = self.cli("audit", "--out", self.out, "--reviewed", expected=2)
            self.assertFalse(blocked["delivery_ready"])
            self.assertNotIn("files", blocked)
            self.assertNotIn("delivery_dirs", blocked)
            self.cli("detail", "--out", self.out, "--id", 1, "--source-box", "45,80,30,30",
                     "--box", "191,340,127,127")
            accepted = self.cli("audit", "--out", self.out, "--reviewed")
            self.assertTrue(accepted["delivery_ready"])
            self.assertEqual(accepted["delivery_count"], 1)
            self.assertEqual(accepted["files"], [str(self.out / "white/1088/浅色格纹.jpg")])
            self.assertEqual(accepted["delivery_dirs"], [str(self.out / "white/1088")])
            post.assert_called_once()

    def test_quick_rejects_unscoped_or_advanced_inputs_before_processing(self):
        from contextlib import redirect_stderr
        pic = self.image(background="tan")
        with patch.object(arkgen.urllib.request, "urlopen") as post, redirect_stderr(io.StringIO()):
            fixed = ["quick", "--input", pic, "--out", self.out]
            for tail in ([], ["--direct", "--zones", "left,right"], ["--direct", "--compare"],
                         ["--direct", "--model", "5.5"], ["--direct", "--confirmed"],
                         ["--direct", "--issue", "fake"], ["--direct", "--marks"],
                         ["--direct", "--input", pic], ["--direct", "--expect", "stale"],
                         ["--direct", "--dry-run"]):
                with self.assertRaises(SystemExit):
                    self.cmd(*fixed, *tail)
            for tail in (["--max-cost-cny", ".01"], ["--issue", "uncertain-mark"], ["--issue", "occluded"]):
                self.cli(*fixed, "--direct", *tail, expected=2)
            with patch.dict(os.environ, {"ARK_API_KEY": ""}):
                self.assertEqual(self.cli(*fixed, "--direct", expected=2)["status"], "needs_key")
            self.assertFalse(self.out.exists())
            post.assert_not_called()

    def test_quick_proof_changes_block_reviewed_pack(self):
        pic = self.image(background="white")
        with patch.object(arkgen.urllib.request, "urlopen") as post:
            r = self.cli("quick", "--direct", "--input", pic, "--out", self.out)
            self.assertEqual(r["requests"], 0)
            self.assertFalse(r["network"])
            page = Path(r["comparison"])
            self.assertTrue(page.is_file())
            page.write_bytes(pic.read_bytes())
            pack = self.root / "bad.zip"
            rejected = self.cli("audit", "--out", self.out, "--reviewed", "--pack", pack, expected=2)
            self.assertFalse(rejected["complete"])
            self.assertFalse(rejected["delivery_ready"])
            self.assertFalse(pack.exists())
            self.assertNotIn("files", rejected)
            post.assert_not_called()

    def test_quick_review_needs_only_pillow_and_checks_the_source_again(self):
        src = self.image(background="white")
        self.cli("quick", "--direct", "--input", src, "--out", self.out)
        calls = []
        load = ecommerce.importlib.import_module

        def record(module, *args):
            calls.append(module)
            return load(module, *args)

        with patch.object(ecommerce.importlib, "import_module", side_effect=record):
            ok = self.cli("audit", "--out", self.out, "--reviewed")
            self.assertEqual(len(ok["files"]), 1)
            self.assertTrue(ok["files"][0].endswith(".jpg"))
            src.write_bytes(b"changed")
            bad = self.cli("audit", "--out", self.out, "--reviewed", expected=2)
            self.assertFalse(bad["complete"])
            self.assertNotIn("files", bad)
        self.assertIn("PIL.Image", calls)
        self.assertFalse(set(calls).intersection({"scipy", "scipy.ndimage", "numpy"}))

    def test_quick_timeout_never_reposts_and_quote_is_offline(self):
        raw = self.image(background="tan")
        params = ["--input", raw, "--out", self.out, "--pair", "--issue", "external", "--issue", "text"]
        with patch.object(arkgen.urllib.request, "urlopen", side_effect=TimeoutError) as post:
            estimate = self.cli("quote", *params)
            self.assertFalse(estimate["network"])
            self.assertEqual(estimate["to_generate"], 1)
            self.assertEqual(estimate["estimated_cost_cny"], .12)
            post.assert_not_called()
            failed = self.cli("quick", "--direct", *params, expected=2)
            self.assertEqual(failed["pending"], 1)
            self.assertFalse(failed["delivery_ready"])
            self.assertNotIn("files", failed)
            self.cli("quick", "--direct", "--input", raw, "--out", self.root / "second",
                     "--pair", "--issue", "external", "--issue", "text", expected=2)
            post.assert_called_once()

    def test_quick_hard_fail_never_offers_delivery(self):
        raw = self.image(background="tan")
        with patch.object(arkgen.urllib.request, "urlopen", side_effect=self.respond), \
                patch.object(workflow.delivery, "_write_item", return_value=("fail", ["subject_loss"], [], {})):
            r = self.cli("quick", "--direct", "--input", raw, "--out", self.out, expected=2)
        self.assertEqual(r["status"], "partial")
        self.assertFalse(r["delivery_ready"])
        self.assertNotIn("files", r)
        self.assertNotIn("comparison", r)
        self.assertFalse(self.cli("audit", "--out", self.out, "--reviewed", expected=2)["delivery_ready"])

    def test_quick_pair_checks_components_after_background_normalization(self):
        import numpy as np
        fake = synthetic(background="white", count=2, width=1600)
        rgb = np.array(fake)
        rng = np.random.default_rng(420)
        gray = rng.integers(250, 255, size=rgb.shape[:2], dtype=np.uint8)
        rgb = np.where((rgb.min(axis=2) >= 250)[:, :, None], gray[:, :, None], rgb)

        def reply(request, timeout=None):
            data = successful_doc(model=arkgen.FLASH_MODEL)
            data["data"][0].update(b64_json=base64.b64encode(pictures.image_bytes(Image.fromarray(rgb))).decode(),
                                   background="opaque")
            return FakeHTTPResponse(json.dumps(data).encode())

        raw = self.image(background="tan", count=2)
        with patch.object(arkgen.urllib.request, "urlopen", side_effect=reply):
            r = self.cli("quick", "--direct", "--input", raw, "--pair", "--out", self.out)
        self.assertFalse(r["delivery_ready"])
        self.assertEqual(r["expected_count"], 2)
        manifest = json.loads((self.out / "manifest.json").read_bytes())
        self.assertFalse(any(x.startswith("check_quantity:") for x in manifest["items"][0]["reasons"]))
        self.assertNotIn("detail --", r["next"])

    def test_direct_detects_file_and_plan_changes_before_post(self):
        original = self.image("a.png", background="tan")
        changed = self.image("b.png", background="gray")
        before = original.read_bytes()
        start = workflow.delivery.start
        for target in ("source", "plan"):
            original.write_bytes(before)

            def swap(folder):
                start(folder)
                if target == "source":
                    original.write_bytes(changed.read_bytes())
                else:
                    for plan in recognize.home_ok().glob("requests/*/plan.jsonl"):
                        plan.write_bytes(plan.read_bytes().replace(b'"model":', b'"other":0, "model":'))

            with patch.object(workflow.delivery, "start", side_effect=swap), \
                    patch.object(arkgen.urllib.request, "urlopen") as post:
                r = self.cli("美化", "--input", original, "--direct", "--out", self.root / target, expected=2)
                self.assertIn("变化", r["error"])
                self.assertFalse((self.root / target).exists())
                post.assert_not_called()

    def test_direct_concurrent_jobs_keep_visual_review_and_exact_positions(self):
        files = [self.image(f"{i}.png", background=(71 + 5*i, 60, 50)) for i in range(5)]
        scan = self.cli("inspect", "--input", *files)
        brief = self.root / "scope.json"
        brief.write_text(json.dumps({"inventory": scan["inventory_id"], "groups": [
            {"ids": [1, 2, 3, 4, 5], "subject": "mug", "keep": "handle",
             "remove": ["props on the desk"], "tags": []}]}), "utf8")
        gate = threading.Barrier(4, timeout=15)

        def respond(req, timeout=None):
            if post.call_count > 1:  # the pilot is submitted alone
                gate.wait()
            body = json.loads(req.data)
            raw = base64.b64decode(body["image"].split(",", 1)[1])
            color = Image.open(io.BytesIO(raw)).getpixel((0, 0))
            blob = pictures.image_bytes(synthetic(color=color, background="white", width=1600))
            doc = successful_doc(model=body["model"])
            doc["data"][0].update(b64_json=base64.b64encode(blob).decode(), background="opaque")
            return FakeHTTPResponse(json.dumps(doc).encode())

        with patch.object(arkgen.urllib.request, "urlopen", side_effect=respond) as post:
            r = self.cli("cutout", "--direct", "--input", *files, "--out", self.out,
                         "--sizes", 256, "--max-cost-cny", ".60", "--brief", brief)
            self.assertEqual((post.call_count, r["requests"], r["new_cost_cny"]), (1, 1, .12))
            for count in (1, 4):
                self.assertFalse(r["delivery_ready"])
                path = Path(r["review"]["template"])
                data = json.loads(path.read_bytes())
                self.assertEqual(len(data["items"]), count)
                for row in data["items"]:
                    row["status"] = "pass"
                path.write_text(json.dumps(data), "utf8")
                r = self.cli("advance", "--batch", r["batch"], "--decisions", path)
                if count == 1:
                    self.assertEqual((post.call_count, r["requests"], r["new_cost_cny"]), (5, 4, .48))
            self.assertTrue(r["delivery_ready"])
        self.assertEqual({f.with_suffix(".jpg").name for f in files},
                         {s.name for s in (self.out / "white" / "256").iterdir()})
        self.assertTrue(self.cli("audit", "--out", self.out, "--reviewed")["delivery_ready"])

    def test_direct_uses_clean_local_files_and_keeps_untrusted_marks_for_detail(self):
        raw = self.image("white.png", background="white")
        with patch.dict(os.environ, {"ARK_API_KEY": ""}), patch.object(arkgen, "cmd_generate") as gen:
            r = self.cli("美化", "--direct", "--input", raw, "--out", self.out, "--sizes", 256)
            self.assertFalse(r["network"])
            self.assertEqual(float(r["new_cost_cny"]), 0)
            gen.assert_not_called()
        hint = {"available": True, "regions": [{"kind": "text", "box": [5, 8, 50, 40]}]}
        with patch.object(recognize, "vision_binary", return_value="stub"), \
                patch.object(recognize, "classify", return_value=hint):
            check = self.cli("audit", "--out", self.out, "--marks", "--reviewed", expected=2)
            self.assertFalse(check["delivery_ready"])
            self.assertEqual(check["detail_needed"], [1])

    def test_direct_scarf_one_call_then_tag_review_and_local_reuse(self):
        raw = self.image("围巾格纹.png", background="tan")
        args = ["--input", raw, "--issue", "tag", "--fringe", "multicolour fringe",
                "--keep", "深色格纹和黑色流苏", "--sizes", 256]
        with patch.object(arkgen.urllib.request, "urlopen", side_effect=self.respond) as post, \
                patch.object(arkgen, "_quote", side_effect=AssertionError("unnecessary estimate round trip")):
            done = self.cli("美化", "--direct", *args, "--out", self.out)
            self.assertEqual(done["status"], "ready_for_review")
            self.assertFalse(done["delivery_ready"])
            self.assertEqual((done["requests"], done["new_cost_cny"]), (1, .12))
            self.assertNotIn("expect", done)
            self.assertNotIn("price_breakdown", done)
            self.assertGreaterEqual(done["timing_s"]["total"], done["timing_s"]["generation"])
            self.assertGreaterEqual(done["timing_s"]["export"], 0)
            self.assertTrue(Path(done["results"]["comparison"]).is_file())
            self.assertEqual(done["results"]["detail_required"], 1)
            item = json.loads(Path(done["results"]["manifest"]).read_bytes())["items"][0]
            self.assertEqual(item["keep"], "深色格纹和黑色流苏")
            self.assertNotIn("compare_to_original", item["reasons"])
            self.assertFalse(self.cli("audit", "--out", self.out, "--reviewed", expected=2)["delivery_ready"])
            self.cli("detail", "--out", self.out, "--id", 1, "--source-box", "45,80,30,30",
                     "--box", "40,79,30,30")
            self.assertTrue(self.cli("audit", "--out", self.out, "--reviewed")["delivery_ready"])
            master = next(recognize.home_ok().glob("requests/*/generated/*.png"))
            alias = self.root / "preview.png"
            os.link(master, alias)
            saved = master.read_bytes()
            again = self.cli("美美化", "--direct", *args, "--out", self.root / "again")
            self.assertEqual((again["reused"], again["requests"], again["new_cost_cny"]), (1, 0, 0))
            self.assertEqual(alias.read_bytes(), saved)
            post.assert_called_once()
            for cached in recognize.home_ok().glob("requests/*/generated/*.png"):
                cached.write_bytes(b"broken")
            self.cli("抠图", "--direct", *args, "--out", self.root / "broken", expected=2)
            post.assert_called_once()

    def test_direct_partial_failure_has_no_blind_retry_or_recharge(self):
        src = self.image(background="gray")
        args = ["美化", "--direct", "--input", src, "--out", self.out]
        with patch.object(arkgen.urllib.request, "urlopen", side_effect=TimeoutError) as post:
            r = self.cli(*args, expected=2)
            self.assertEqual(r["pending"], 1)
            self.assertIsNone(r["new_cost_cny"])
            self.assertFalse(r["delivery_ready"])
            self.cli(*args, expected=2)
            post.assert_called_once()

    def test_direct_respects_budget_scope_and_never_upgrades_quote(self):
        src = self.image(background="tan")
        args = ["--input", src, "--out", self.out, "--sizes", 256]
        with patch.object(arkgen.urllib.request, "urlopen", side_effect=self.respond) as post:
            q = self.cli("quote", *args)
            self.assertTrue(q["confirmation_required"])
            self.assertEqual(q["estimated_cost_cny"], .12)
            for extra in (["--expect", q["expect"]], ["--max-cost-cny", ".11"], ["--max-cost-cny", "0"],
                          ["--compare", "--max-cost-cny", ".12"], ["--issue", "occluded"],
                          ["--issue", "uncertain-mark"], ["--view", "flat-lay"]):
                self.cli("美化", "--direct", *args, *extra, expected=2)
            with self.assertRaises(SystemExit):
                self.cmd("quote", "--direct", *args)
            with patch.dict(os.environ, {"ARK_API_KEY": ""}):
                no = self.cli("美化", "--direct", *args, expected=2)
                self.assertEqual(no["status"], "needs_key")
                self.assertFalse(no["network"])
                self.assertNotIn("expect", no)
            post.assert_not_called()
            self.assertFalse(self.out.exists())

    def test_direct_batch_deduplicates_before_cap_and_checks_requested_regions(self):
        src = self.image("一.png", background="gray")
        duplicate = self.image("二.png", background="gray")
        with patch.object(arkgen.urllib.request, "urlopen", side_effect=self.respond) as post:
            done = self.cli("抠图", "--direct", "--input", src, duplicate, "--out", self.out,
                            "--max-cost-cny", ".12", "--zones", "left,bottom", "--sizes", 256)
            post.assert_called_once()
        self.assertEqual((done["requested"], done["generated"], done["reused"]), (2, 1, 1))
        self.assertEqual(done["new_cost_cny"], .12)
        args = ["audit", "--out", self.out, "--reviewed"]
        self.assertFalse(self.cli(*args, expected=2)["delivery_ready"])
        for box, missing in (("3,100,30,30", 2), ("95,190,40,40", 0)):
            self.cli("detail", "--out", self.out, "--id", 1, "--source-box", box, "--box", box)
            audit = self.cli(*args, expected=2 if missing else 0)
            self.assertEqual(audit["unchecked_zone_count"], missing)
            self.assertEqual(audit["delivery_ready"], not missing)

    def test_direct_refine_readonly_receipts_with_links_and_cost_guards(self):
        raw = self.image(background="tan")
        output = self.root / "render.png"
        args = ["--input", raw, "--subject", "scarf", "--out", output]
        with patch.object(arkgen.urllib.request, "urlopen", side_effect=self.respond) as post:
            for more in (["--dry-run"], ["--confirmed"], ["--expect", "old"], ["--retries", "1"],
                         ["--overwrite"], ["--max-cost-cny", ".11"]):
                self.cli("refine", "--direct", *args, *more, expected=2)
            post.assert_not_called()
            self.assertFalse(output.exists())
            result = self.cli("refine", "--direct", *args)
            self.assertEqual(result["cost_estimate_cny"], .12)
            os.link(output, self.root / "view.png")
            self.assertEqual(arkgen.verified_outputs(list(map(str, args)))[0]["sha256"], pictures.sha(output.read_bytes()))
            self.cli("refine", *args, "--overwrite", "--dry-run", expected=2)
            self.cli("refine", *args, "--skip-existing", "--direct")
            self.assertRaises(arkgen.ArkError, arkgen.verified_outputs, ["--direct", *map(str, args)])
            post.assert_called_once()

    def test_legacy_shortcuts_quote_then_submit_one_flash_edit_only_when_confirmed(self):
        src = self.image("格纹衬衫.png", background="white")
        args = ["--input", src, "--issue", "overlay", "--issue", "packaging", "--issue", "tag",
                "--zones", "bottom-left,top-right,center", "--out", self.out, "--sizes", 256]
        with patch.object(arkgen.urllib.request, "urlopen", side_effect=self.respond) as post:
            for word in ("美化", "美美化", "抠图", "beautify", "cutout"):
                q = self.cli(word, *args, expected=2)
                self.assertEqual(q["status"], "needs_confirmation")
                self.assertEqual(q["estimated_cost_cny"], .12)
                self.assertEqual(q["price_breakdown"][0]["model"], "doubao-seedream-5-0-flash-260915")
                self.assertEqual(q["images_sent"], 0)
                self.assertTrue(q["confirmation_required"])
                for requirement in ("keep a folded item folded", "packing bands", "flame",
                                    "every layer", "text-free emblems", "bottom-left"):
                    self.assertIn(requirement, q["prompt"])
            post.assert_not_called()
            auth = ["--confirmed", "--expect", q["expect"], "--max-cost-cny", ".12"]
            self.cli("美化", *args, "--model", "5.5", *auth[:-1], ".18", expected=2)
            old = self.cli("quote", *args, "--model", "5.5")
            self.cli("美化", *args, "--confirmed", "--expect", old["expect"], "--max-cost-cny", ".18", expected=2)
            post.assert_not_called()
            done = self.cli("美化", *args, *auth)
            self.assertEqual(done["new_cost_cny"], .12)
            post.assert_called_once()
            body = json.loads(post.call_args.args[0].data)
            self.assertEqual(body["model"], arkgen.FLASH_MODEL)
            self.assertEqual(body["background"], "opaque")
            self.assertEqual(body["size"], "1600x1600")

    def test_beautify_clean_local_file_needs_neither_key_nor_generation(self):
        src = self.image(background="white")
        with patch.dict(os.environ, {"ARK_API_KEY": ""}), patch.object(credentials, "prompt") as prompt:
            r = self.cli("美化", "--input", src, "--out", self.out, "--sizes", 256)
            self.assertEqual(r["status"], "ready_for_review")
            self.assertEqual((r["network"], r["images_sent"], float(r["new_cost_cny"])), (False, 0, 0.0))
            self.assertTrue(Path(r["results"]["first"]["white"]).is_file())
            prompt.assert_not_called()

    def test_desktop_setup_hidden_prompt_runs_once_and_does_not_expose_or_test_key(self):
        env = {"ARK_API_KEY": "", "ECOMMERCE_ARK_KEY_FILE": ""}
        with patch.dict(os.environ, env), patch.object(credentials, "can_prompt", return_value=True), \
                patch.object(credentials, "prompt", return_value=self.guard_key) as popup:
            self.assertFalse(self.cli("setup")["key_configured"])
            self.assertIsNone(self.cli("setup", "--skip-key-check")["key_configured"])
            popup.assert_not_called()
            result = self.cli("setup", "--prompt-key")
            self.assertEqual(result["key_prompt"], "configured")
            self.assertTrue(result["key_configured"])
            self.assertFalse(result["verified_online"])
            self.assertEqual((result["network"], result["images_sent"], result["new_cost_cny"]), (False, 0, "0.00"))
            self.assertEqual(self.cli("setup", "--prompt-key")["key_prompt"], "already_configured")
            popup.assert_called_once_with(True, False)
            path = self.root / ".config/ecommerce-artwork/ark.json"
            self.assertEqual(json.loads(path.read_bytes())["api_key"], self.guard_key)
            if os.name != "nt":
                self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_cancel_or_missing_desktop_keeps_local_use_and_no_key(self):
        with patch.dict(os.environ, {"ARK_API_KEY": "", "ECOMMERCE_ARK_KEY_FILE": ""}), \
                patch.object(credentials, "prompt", side_effect=credentials.PromptCancelled("cancel")) as popup:
            for desktop, status in ((False, "unavailable"), (True, "cancelled")):
                with patch.object(credentials, "can_prompt", return_value=desktop):
                    result = self.cli("setup", "--prompt-key")
                    self.assertEqual(result["key_prompt"], status)
                    self.assertFalse(result["key_configured"])
                    self.assertTrue(result["ready"])
                    self.assertFalse(result["network"])
            popup.assert_called_once()
            self.assertFalse((self.root / ".config/ecommerce-artwork/ark.json").exists())
            src = self.image(background="tan")
            q = self.cli("美美化", "--input", src, expected=2)
            self.assertIsNone(q["expect"])
            self.assertEqual(q["estimated_cost_cny"], .12)
            popup.assert_called_once()

    def test_setup_does_not_overwrite_or_repeat_on_unreadable_or_invalid_config(self):
        target = self.root / ".config/ecommerce-artwork/ark.json"
        target.parent.mkdir(parents=True)
        target.write_text('{"other_field": 1}', encoding="utf8")
        with patch.dict(os.environ, {"ARK_API_KEY": "", "ECOMMERCE_ARK_KEY_FILE": ""}), \
                patch.object(credentials, "can_prompt", return_value=True), \
                patch.object(credentials, "prompt", return_value="bad key") as popup:
            blocked = self.cli("setup", "--prompt-key")
            self.assertEqual(blocked["key_prompt"], "needs_attention")
            self.assertEqual(json.loads(target.read_bytes()), {"other_field": 1})
            popup.assert_not_called()
            target.unlink()
            invalid = self.cli("setup", "--prompt-key")
            self.assertEqual(invalid["key_prompt"], "needs_attention")
            self.assertFalse(invalid["key_configured"])
            self.assertFalse(target.exists())
            popup.assert_called_once()

    def test_prompt_command_keeps_key_out_of_windows_and_mac_command_lines(self):
        import subprocess
        result = subprocess.CompletedProcess([], 0, stdout=self.guard_key.encode(), stderr=b"")
        with patch.object(credentials, "run_hidden", return_value=result) as launch:
            for platform, os_name, flag in (("darwin", "posix", "with hidden answer"),
                                            ("win32", "nt", "UseSystemPasswordChar = $true")):
                with patch.object(credentials.sys, "platform", platform), patch.object(credentials.os, "name", os_name):
                    self.assertEqual(credentials.prompt(gui=True), self.guard_key)
                args = " ".join(launch.call_args.args[0])
                self.assertIn(flag, args)
                self.assertNotIn(self.guard_key, args)

    def test_all_categories_use_the_selected_finish_standard(self):
        for name in ("围巾", "手提包", "玻璃杯", "套装", "首饰", "数码相机", "拖鞋"):
            src = self.image(name + ".PNG", background="#B0A595")
            for issue in ("occluded", "uncertain-mark"):
                q = self.cmd("quote", "--input", src, "--issue", issue)
                self.assertEqual(q["status"], "needs_review")
                self.assertNotIn("expect", q)
            for issue in ("tag", "brand", "text", "edge"):
                q = self.cmd("quote", "--input", src, "--issue", issue, "--subject", name)
                self.assertEqual(q["estimate"]["total_cny"], .12)
                self.assertIn("text-free emblems", q["prompt"])
                self.assertIn("Remove sewn labels", q["prompt"])
                self.assertIn(name, q["prompt"])
                self.assertFalse(q["network"])
            preserve = self.cmd("quote", "--input", src, "--standard", "preserve", "--issue", "text")
            self.assertEqual(preserve["standard"], "preserve")
            self.assertIn("preserve all original text", preserve["prompt"])
            self.assertNotIn("Remove all brand logos", preserve["prompt"])

    def test_full_stacks_promo_graphics_and_packing_on_existing_white_are_edits(self):
        pic = self.image("折叠格衬衫.png", background="white")
        for issue in ("tag", "overlay", "packaging"):
            request = self.cli("quote", "--input", pic, "--issue", issue,
                               "--zones", "bottom-left,top-right,center")
            self.assertEqual(request["to_generate"], 1)
            self.assertEqual(request["sample"][0]["view"], "original")
            for phrase in ("every layer", "stacked", "plastic fasteners", "tag shadows",
                           "flame", "corner badges", "textless", "packing bands",
                           "bottom-left", "top-right", "keep a folded item folded",
                           "Do not move", "do not erase", "no blank"):
                self.assertIn(phrase, request["prompt"], phrase)
            self.assertNotIn("unfold the garment", request["prompt"])
            self.assertFalse(request["network"])
        self.cli("quote", "--input", pic, "--issue", "tag", "--zones", "guess", expected=2)
        self.cli("local", "--input", pic, "--issue", "overlay", expected=2)

    def test_flat_lay_requires_unique_same_item_reference_and_its_price(self):
        pic = self.image("folded.png", background="white")
        ref = self.image("laid out.png", background="#777777")
        copy = self.image("copy.png", background="white")
        args = ["--input", pic, "--view", "flat-lay", "--issue", "overlay", "--out", self.out,
                "--sizes", 256, "--subject", "one shirt"]
        self.assertEqual(self.cli("quote", *args, expected=2)["status"], "needs_review")
        self.cli("quote", *args, "--reference", copy, expected=2)
        self.cli("quote", "--folder", self.raw, "--reference", ref, "--view", "flat-lay", expected=2)
        args.extend(["--reference", ref])
        q = self.cli("quote", *args)
        self.assertEqual(q["estimated_cost_cny"], .12)
        self.assertEqual(q["price_breakdown"][0]["input_images_per_request"], 2)
        self.assertEqual(q["sample"][0]["inputs"], [str(pic.resolve()), str(ref.resolve())])
        self.assertIn("unfold the garment", q["prompt"])
        self.assertIn("same product", q["prompt"])
        self.assertNotIn("keep a folded item folded", q["prompt"])
        self.assertNotIn("Do not move", q["prompt"])
        self.assertEqual(self.cli("quote", *args, "--model", "5.5")["estimated_cost_cny"], .23)
        auth = ["--confirmed", "--expect", q["expect"], "--max-cost-cny", ".12"]
        with patch.object(arkgen.urllib.request, "urlopen", side_effect=self.respond) as post:
            original = ref.read_bytes()
            self.image("laid out.png", background="#313131")
            self.cli("cutout", *args, *auth, expected=2)
            post.assert_not_called()
            ref.write_bytes(original)
            r = self.cli("cutout", *args, *auth)
            self.assertEqual(r["status"], "ready_for_review")
            post.assert_called_once()
            item = json.loads((self.out / "manifest.json").read_bytes())["items"][0]
            self.assertEqual(item["view"], "flat-lay")
            self.assertEqual((r["requests"], r["images_sent"]), (1, 2))
            self.assertEqual(json.loads(post.call_args.args[0].data)["model"], arkgen.DEFAULT_MODEL)
            self.assertEqual(len(json.loads(post.call_args.args[0].data)["image"]), 2)
            ref.unlink()
            self.assertFalse(self.cli("audit", "--out", self.out, expected=2)["complete"])

    def test_one_zoom_cannot_clear_other_corner_or_center_checks(self):
        pic = self.image("折叠.png", background="white")
        args = ["--input", pic, "--out", self.out, "--sizes", 256,
                "--zones", "bottom-left,top-right,center", "--issue", "overlay", "--issue", "packaging"]
        with patch.object(arkgen.urllib.request, "urlopen", side_effect=self.respond):
            q = self.cli("quote", *args)
            self.cli("cutout", *args, "--confirmed", "--expect", q["expect"], "--max-cost-cny", ".18")
        target = self.root / "approved.zip"
        audit = ["audit", "--out", self.out, "--reviewed", "--pack", target]
        for box, missing in (("4,207,40,40", {"center","top-right"}),
                             ("220,2,30,30", {"center"}), ("96,96,64,64", set())):
            self.cli("detail", "--out", self.out, "--id", 1, "--source-box", box, "--box", box)
            check = self.cli(*audit, expected=2 if missing else 0)
            self.assertEqual(target.exists(), not missing)
            if missing:
                self.assertEqual(set(check["unchecked_zones"][0]["zones"]), missing)
            else:
                self.assertTrue(check["delivery_ready"])
                self.assertEqual(check["verified_detail_regions"], 3)

    def test_cutout_confirm_once_bind_original_and_reuse(self):
        src = self.image(background="#B0A595")
        raw = src.read_bytes()
        shutil.copyfile(src, self.raw / "同款.png")
        self.image("透明.png", color="#483b95")
        inventory = self.cli("inspect", "--folder", self.raw)
        brief = self.root / "mixed.json"
        brief.write_text(json.dumps({"inventory": inventory["inventory_id"], "groups": [
            {"ids": [1, 2, 3], "subject": "cup", "keep": "把手、金线", "remove": [], "tags": []}]}), "utf8")
        args = ["--folder", self.raw, "--out", self.out, "--sizes", "256,320", "--brief", brief]
        quote = self.cmd("quote", *args)
        self.assertEqual((quote["requested"], quote["unique_images"], quote["to_generate"]), (3, 2, 1))
        self.assertEqual(quote["same_batch_duplicates"], 1)
        self.assertEqual(quote["estimate"]["total_cny"], .12)
        self.assertEqual(self.cmd("cutout", *args)["status"], "needs_confirmation")
        auth = ["--max-cost-cny", ".12", "--expect", quote["expect"], "--confirmed"]
        with patch.object(arkgen.urllib.request, "urlopen", side_effect=self.respond) as post:
            for change in (["--count", 3], ["--standard", "preserve"], ["--no-originals"],
                           ["--format", "both"], ["--format", "png"], ["--model", "5.5"]):
                with self.assertRaises((ValueError, arkgen.ArkError)):
                    self.cmd("cutout", *args, *change, *auth)
            self.assertFalse(self.out.exists())
            post.assert_not_called()
            done = self.cmd("cutout", *args, *auth)
            self.assertEqual(done["new_cost_cny"], .12)
            for n in (2, 1):
                self.assertEqual(done["status"], "batch_review", done)
                self.assertFalse(done["delivery_ready"])
                path = Path(done["review"]["template"])
                data = json.loads(path.read_bytes())
                self.assertEqual(len(data["items"]), n)
                for row in data["items"]:
                    row["status"] = "pass"
                path.write_text(json.dumps(data), "utf8")
                done = self.cmd("advance", "--batch", done["batch"], "--decisions", path)
            self.assertTrue(done["delivery_ready"])
            self.assertEqual(src.read_bytes(), raw)
            manifest = json.loads((self.out / "manifest.json").read_bytes())
            self.assertEqual(len(manifest["items"]), 3)
            self.assertEqual(set(manifest["items"][0]["checks"]), {"256", "320"})
            self.assertIn("把手", manifest["items"][0]["keep"])
            q = self.cmd("quote", "--folder", self.raw, "--brief", brief)
            self.assertEqual(q["estimate"]["total_cny"], 0)
            rerun = self.cmd("cutout", "--input", src, "--sizes", 300, "--subject", "cup", "--keep", "把手、金线")
            self.assertEqual(rerun["reused"], 1)
            self.assertEqual(rerun["new_cost_cny"], 0)
            self.assertFalse(rerun["network"])
            post.assert_called_once()

    def test_local_uses_clean_input_only_and_detects_touching_sets(self):
        raw = self.image(background="tan")
        with self.assertRaises(ValueError):
            self.cmd("local", "--input", raw, "--sizes", 256)
        white = self.image("white.png", background="white")
        q = self.cmd("quote", "--input", white, "--white-only")
        self.assertEqual(q["new_cost_cny"], "0.00")
        transparent = self.image("set.png")
        done = self.cmd("local", "--input", transparent, "--count", "3", "--out", self.out, "--sizes", "256")
        self.assertEqual(done["results"]["counts"]["warn"], 1)
        data = json.loads((self.out / "manifest.json").read_bytes())
        self.assertIn("check_quantity:expected=3", str(data["items"][0]["reasons"]))
        self.assertEqual(data["items"][0]["standard"], "clean")

    def test_compare_requires_one_source_separate_authorization_and_never_auto_charges(self):
        src = self.image(background="tan")
        other = self.image("另一款.png", background="gray")
        args = ["--input", src, "--compare", "--out", self.out, "--sizes", "256"]
        with patch.object(arkgen.urllib.request, "urlopen", side_effect=self.respond) as post:
            with self.assertRaises(ValueError):
                self.cmd("quote", "--input", src, other, "--compare")
            q = self.cli("quote", *args)
            self.assertEqual(q["estimate"]["total_cny"], .30)
            self.assertEqual(q["sample"][0]["prompt"], q["sample"][1]["prompt"])
            self.assertEqual(self.cli("cutout", *args, expected=2)["status"], "needs_confirmation")
            self.cli("cutout", *args, "--confirmed", "--expect", q["expect"], "--max-cost-cny", ".18", expected=2)
            post.assert_not_called()
            r = self.cli("cutout", *args, "--confirmed", "--expect", q["expect"], "--max-cost-cny", ".30")
            self.assertEqual((r["status"], post.call_count), ("comparison_ready", 2))
            self.assertEqual([(Path(c["out"]).name, c["model"], c["unit_cny"]) for c in r["choices"]],
                             [("5.5", arkgen.SEEDREAM_55, .18), ("flash", arkgen.FLASH_MODEL, .12)])
            self.assertTrue(Path(r["comparison"]).is_file())
            self.assertFalse((self.out / "manifest.json").exists())
            selected = self.cli("cutout", "--input", src, "--model", "flash", "--sizes", 256)
            self.assertEqual((selected["network"], selected["reused"], post.call_count), (False, 1, 2))

    def test_transparent_output_requires_supported_model_and_real_alpha(self):
        src = self.image(background="tan")
        args = ["--input", src, "--transparent", "--out", self.out, "--sizes", 256]
        self.cli("quote", *args, expected=2)
        self.cli("quote", *args, "--model", "flash", expected=2)
        self.cli("quote", *args, "--compare", expected=2)
        args.extend(["--model", "5.5"])
        with patch.object(arkgen.urllib.request, "urlopen", side_effect=self.respond) as post:
            q = self.cli("quote", *args)
            r = self.cli("cutout", *args, "--confirmed", "--expect", q["expect"], "--max-cost-cny", ".18")
            self.assertTrue(Path(r["results"]["first"]["transparent"]).is_file())
            post.assert_called_once()

    def approve_synthetic_items(self, folder, ids):
        response = self.cli("review", "--out", folder)
        self.assertEqual(response["pending_ids"], list(ids))
        file = Path(response["template"])
        data = json.loads(file.read_bytes())
        for item in data["items"]:
            item["status"] = "pass"
        file.write_text(json.dumps(data), "utf8")
        ready = self.cli("review", "--out", folder, "--decisions", file)
        self.assertEqual(ready["approved_ids"], list(ids))

    def test_local_default_batch_includes_originals_but_customer_zip_does_not(self):
        for sub in ("A", "B"):
            self.image(sub + "/同款.PNG", count=2)
            self.image(sub + "/同款.jpg", background="white", count=2)
        result = self.cmd("local", "--folder", self.raw, "--recursive", "--sizes", "256",
                          "--out", self.out, "--count", 2)
        self.assertEqual(result["results"]["total"], 4)
        self.assertTrue(result["results"]["complete"], result)
        self.assertEqual(len(list((self.out / "white").rglob("*.jpg"))), 4)
        self.assertFalse(list((self.out / "white").rglob("*.png")))
        self.assertEqual(len(list((self.out / "originals").rglob("*.*"))), 4)
        pack = self.root / "成品.zip"
        no = self.cli("audit", "--out", self.out, "--pack", pack, expected=2)
        self.assertFalse(no["delivery_ready"])
        self.cli("audit", "--out", self.out, "--reviewed", "--pack", pack, expected=2)
        self.assertFalse(pack.exists())
        self.approve_synthetic_items(self.out, range(1, 5))
        doc = self.cli("audit", "--out", self.out, "--reviewed", "--pack", pack)
        self.assertTrue(doc["zip_checked"])
        with zipfile.ZipFile(pack) as z:
            self.assertEqual(len(z.namelist()), 4)
            self.assertTrue(all(n.startswith("white/") and n.endswith(".jpg") for n in z.namelist()))
        pack = self.root / "备份.zip"
        checked = self.cli("audit", "--out", self.out, "--reviewed", "--pack", pack, "--include-originals")
        self.assertEqual(checked["packed_files"], 8)
        self.assertTrue(checked["delivery_ready"])
        self.image("追加.png")
        self.assertFalse(self.cli("audit", "--out", self.out, "--reviewed", expected=2)["complete"])

    def test_changed_manifests_content_or_extras_never_pack(self):
        src = self.image()
        self.cmd("local", "--input", src, "--sizes", "256", "--out", self.out)
        pack = self.root / "not-ready.zip"
        args = ["audit", "--out", self.out, "--reviewed", "--pack", pack]
        for path in (src, self.out / "manifest.json", next((self.out / "white").rglob("*.jpg"))):
            data = path.read_bytes()
            path.write_bytes(b"{}")
            self.cli(*args, expected=2)
            self.assertFalse(pack.exists())
            path.write_bytes(data)
        (self.out / "white" / "extra.png").write_bytes(src.read_bytes())
        self.assertEqual(self.cli(*args, expected=2)["unexpected_total"], 1)
        self.assertFalse(pack.exists())

    def test_reviewed_master_is_bound_to_content_and_requires_verification(self):
        master = self.image("approved.png")
        orig = self.image(background="#514C49")
        args = ["remember", "--input", orig, "--master", master]
        with self.assertRaises(ValueError):
            self.cmd(*args)
        self.cmd(*args, "--reviewed", "--angle", -3)
        other = self.root / "新名字.png"
        other.write_bytes(orig.read_bytes())
        q = self.cmd("quote", "--input", other)
        self.assertEqual(q["by_kind"], {"reviewed": 1})
        self.assertEqual(q["new_cost_cny"], "0.00")
        next(recognize.home_ok().rglob("master.png")).write_bytes(b"bad")
        with self.assertRaises(ValueError):
            self.cmd("quote", "--input", other)

    def test_existing_edited_candidates_require_zoom_and_audit(self):
        src = self.image("格纹.PNG", background="gray")
        candidate = self.root / "无字.png"
        synthetic(background="white").save(candidate)
        result = self.cmd("local", "--input", src, "--candidate", candidate,
                          "--issue", "text", "--out", self.out, "--sizes", 256)
        self.assertEqual(result["results"]["detail_required"], 1)
        self.assertFalse(self.cmd("audit", "--out", self.out, "--reviewed")["delivery_ready"])
        info = self.cli("detail", "--out", self.out, "--id", 1, "--box", "100,110,40,30",
                        "--source-box", "100,110,40,30", "--zoom", 8)
        with Image.open(info["comparison"]) as im:
            self.assertEqual(im.size, (656, 240))
        self.assertTrue(self.cmd("audit", "--out", self.out, "--reviewed")["delivery_ready"])
        Path(info["comparison"]).write_bytes(b"changed")
        self.assertFalse(self.cmd("audit", "--out", self.out, "--reviewed")["delivery_ready"])

    def test_ark_confirm_mock_finish_then_combine_with_local(self):
        src = self.image("A/原图.png", background="#556677")
        self.image("B/原图.png")
        local = self.root / "local"
        args = ["--input", src, "--out", self.root / "edited.png", "--subject", "insulated mug",
                "--keep", "raised flower, handle", "--meta", self.root / "receipt.jsonl"]
        quote = self.cli("refine", *args, "--dry-run")
        self.assertEqual(quote["estimate"]["total_cny"], .12)
        self.assertNotIn("fringe", quote["prompt"].lower())
        self.assertIn("sewn labels", quote["prompt"])
        response = successful_doc()
        blob = pictures.image_bytes(synthetic(background="white", width=1600))
        response["data"][0]["b64_json"] = base64.b64encode(blob).decode()
        with patch.object(arkgen.urllib.request, "urlopen",
                          return_value=FakeHTTPResponse(json.dumps(response).encode())) as post:
            self.cli("refine", *args, expected=2)
            post.assert_not_called()
            self.cli("refine", *args, "--confirmed", "--expect", quote["expect"], "--max-cost-cny", ".18")
            post.assert_called_once()
        finish = self.cli("finish", "--out", self.out, "--sizes", 256, "--", *args)
        self.assertEqual(finish["generated_verified"], 1)
        self.cli("detail", "--out", self.out, "--id", 1, "--box", "90,110,50,40",
                 "--source-box", "80,110,50,40")
        self.cmd("local", "--folder", self.raw / "B", "--out", local, "--sizes", 256)
        together = self.root / "combined"
        command = ["combine", "--folder", self.raw, "--recursive", "--out", together, "--from", local]
        missing = self.cli(*command, expected=2)
        self.assertEqual(missing["missing"], ["A/原图.png"])
        self.assertFalse(together.exists())
        with self.assertRaises(ValueError):
            self.cmd(*command, self.out, self.out)
        combined = self.cli(*command, self.out)
        self.assertTrue(combined["complete"], combined)
        self.assertEqual(combined["total"], 2)
        self.assertEqual(combined["detail_needed_total"], 0)
        self.assertFalse(combined["delivery_ready"])
        self.assertFalse(self.cmd("audit", "--out", together, "--reviewed")["delivery_ready"])
        self.approve_synthetic_items(together, [1, 2])
        self.assertTrue(self.cmd("audit", "--out", together, "--reviewed")["delivery_ready"])
        self.assertEqual((together / "originals/A/原图.png").read_bytes(), src.read_bytes())
        (self.root / "edited.png").write_bytes(b"truncated")
        self.cli("finish", "--out", self.root / "bad", "--", *args, expected=2)

    def test_inventory_blocks_intermediate_missing_or_changed_originals(self):
        a = self.image()
        b = self.image("duplicate.png")
        c = self.cli("inspect", "--folder", self.raw, "--no-sheets")
        args = ["--folder", self.raw, "--inventory", c["inventory"]]
        group = self.cmd("local", "--input", a, "--sizes", 256)
        part = group["results"]["out"]
        self.assertEqual(self.cmd("quote", *args)["to_generate"], 0)
        b.unlink()
        for command in (["combine", *args, "--out", self.out, "--from", part],
                        ["quote", *args], ["cutout", *args], ["local", *args]):
            with self.assertRaisesRegex(ValueError, "预检"):
                self.cmd(*command)
        self.image("duplicate.png", color="green")
        with self.assertRaises(ValueError):
            self.cmd("local", *args)

    def test_cutout_timeout_remains_pending_no_repost_or_fake_zero(self):
        src = self.image(background="#958488")
        args = ["--input", src, "--out", self.out, "--sizes", 256]
        q = self.cmd("quote", *args)
        with patch.object(arkgen.urllib.request, "urlopen", side_effect=TimeoutError()) as post:
            result = self.cli("cutout", *args, "--confirmed", "--expect", q["expect"],
                              "--max-cost-cny", ".18", expected=2)
            self.assertEqual(result["pending"], 1)
            self.assertIsNone(result["new_cost_cny"])
            self.assertFalse(self.out.exists())
            self.cli("quote", *args, expected=2)
            self.assertEqual(self.cli("ark", "pending")["pending"], 1)
            post.assert_called_once()

    def test_marks_do_not_store_recognized_text_or_silently_approve_product(self):
        src = self.image()
        self.cmd("local", "--input", src, "--out", self.out, "--sizes", "256")
        hints = {"available": True, "regions": [{"kind": "barcode", "box": [4, 5, 40, 20]}]}
        with patch.object(recognize, "vision_binary", return_value="stub"), \
                patch.object(recognize, "classify", return_value=hints):
            q = self.cmd("audit", "--out", self.out, "--marks", "--reviewed")
        self.assertFalse(q["delivery_ready"])
        self.assertEqual(q["detail_needed"], [1])
        self.assertEqual(q["marks"]["possible_marks"], 1)
        self.assertEqual(q["marks"]["sample"][0]["regions"], hints["regions"])
        self.assertFalse(self.cmd("audit", "--out", self.out, "--reviewed")["delivery_ready"])
        with patch.object(recognize, "vision_binary", return_value=None):
            result = self.cli("inspect", "--input", src, "--marks", "--no-sheets")
        self.assertEqual((result["marks"]["status"], result["marks"]["scanned"]), ("unavailable", 0))

    def test_estimate_with_no_key_is_not_permission_or_zero_price(self):
        src = self.image(background="tan")
        with patch.dict(os.environ, {"ARK_API_KEY": ""}):
            for option, price in (([], .12), (["--model", "flash"], .12), (["--model", "5.5"], .18),
                                  (["--compare"], .30)):
                q = self.cli("quote", "--input", src, *option)
                self.assertIsNone(q["expect"])
                self.assertIn("隐藏输入框", q["next"])
                self.assertEqual((q["charged_now_cny"], q["estimated_cost_cny"]), ("0.00", price))
                self.assertTrue(q["confirmation_required"])
                self.assertFalse(q["network"])
                self.assertEqual(q["images_sent"], 0)

    def test_setup_rejects_empty_ark_file_and_reports_missing_key(self):
        with patch.dict(os.environ, {"ARK_API_KEY": ""}):
            Path(os.environ["ECOMMERCE_ARK_KEY_FILE"]).write_text("{}")
            setup = self.cli("setup")
            self.assertEqual(setup["default_delivery"], {"sizes": [1088], "white_format": "jpg", "quality": 95})
            self.assertEqual(setup["ark_api"]["default_size"], "1600x1600")
            self.assertFalse(setup["ark_api"]["configured"])
            self.assertFalse(setup["key_configured"])
            self.assertIn("API Key", setup["next"])
            self.assertFalse(setup["network"])


if __name__ == "__main__":
    unittest.main()
