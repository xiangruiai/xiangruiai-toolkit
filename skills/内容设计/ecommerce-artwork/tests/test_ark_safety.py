"""Offline regressions for one-use approval, complete preflight and paid recovery."""

import base64
import io
import json
import os
import subprocess
import struct
import sys
import unittest
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_arkgen import (FakeHTTPResponse, OfflineCLI, SCRIPTS, arkgen, http_error,
                         image_bytes, successful_doc)
import ark_ledger


def response(doc=None):
    return FakeHTTPResponse(json.dumps(successful_doc() if doc is None else doc).encode())


class Safety(OfflineCLI):
    def setUp(self):
        super().setUp()
        self.key = "synthetic-test-key-never-log"
        os.environ["ARK_API_KEY"] = self.key
        self.out = self.tmp / "main.png"
        self.meta = self.tmp / "out.jsonl"
        self.argv = ["generate", "--input", str(self.src), "--out", str(self.out), "--subject", "slippers"]
        self.plan = self.tmp / "batch.jsonl"

    def run_json(self, argv, code=0):
        actual, raw = self._run(argv)
        self.assertEqual(actual, code, raw[:1500])
        self.assertNotIn(self.key, raw)
        return json.loads(raw)

    def dry(self, argv=None, code=0):
        return self.run_json((argv or self.argv) + ["--dry-run"], code)

    def ticket(self, argv=None):
        doc = self.dry(argv)
        self.assertTrue(doc.get("expect"), doc)
        return ["--confirmed", "--expect", doc["expect"], "--max-cost-cny", str(doc["estimate"]["total_cny"])]

    def plan_argv(self, rows):
        self.plan.write_text("\n".join(json.dumps(r) for r in rows) + "\n", "utf-8")
        return ["generate", "--plan", str(self.plan), "--meta", str(self.meta)]

    def assert_no_posts(self):
        self.network.assert_not_called()
        self.assertFalse(self.out.exists())


class Approval(Safety):
    def test_all_three_guards_and_preflight_are_required(self):
        ticket = self.ticket()
        for args in [[], ["--confirmed"], ticket[1:], ticket[:3], ticket[:1] + ticket[3:],
                     ["--confirmed", "--expect", "made-up", "--max-cost-cny", "99"]]:
            self.run_json(self.argv + args, 2)
        self.assert_no_posts()

    def test_empty_credential_never_produces_executable_quote(self):
        os.environ["ARK_API_KEY"] = ""
        f = Path(os.environ["ECOMMERCE_ARK_KEY_FILE"])
        for content in ("", "# test", "  ", "{}", "[]", "null", "ARK_API_KEY=''", '{"api_key":" "}'):
            f.write_text(content, "utf-8")
            self.assertEqual(arkgen.resolve_key(), (None, None))
            q = self.dry()
            self.assertIsNone(q["expect"])
            self.assertEqual(q["estimate"]["total_cny"], .12)
        self.assert_no_posts()

    def test_credential_file_and_inline_key_can_never_be_used_as_prompt(self):
        f = Path(os.environ["ECOMMERCE_ARK_KEY_FILE"])
        f.write_text(json.dumps({"api_key": self.key}), "utf8")
        self.dry(self.argv + ["--prompt-file", str(f)], 2)
        self.dry(self.argv + ["--prompt", "copied text " + self.key], 2)
        self.assert_no_posts()

    def test_invalid_or_insufficient_budget_and_unpriced_jobs(self):
        ticket = self.ticket()
        for value in ("nan", "NaN", "inf", "Infinity", "-1", "0", "1e999", "0.11999999"):
            self.run_json(self.argv + ticket[:-1] + [value], 2)
        self.assertIsNone(self.dry(self.argv + ["--max-cost-cny", ".11"])["expect"])
        for flag, val in [("--size", "512x512"), ("--size", "4K"), ("--size", "4800x4000"),
                          ("--size", "0x2048"), ("--size", "8000x120"), ("--size", "auto"),
                          ("--model", "not-priced")]:
            self.dry(self.argv + [flag, val], 2)
            self.run_json(["estimate", flag, val], 2)
        for flag in ("--inputs", "--images", "--batches"):
            self.run_json(["estimate", flag, "0"], 2)
        self.assert_no_posts()

    def test_binding_includes_account_effective_options_hashes_and_output(self):
        ticket = self.ticket()
        with mock.patch.dict(os.environ, {"ARK_API_KEY": "different-test-key"}):
            self.run_json(self.argv + ticket, 2)
        for change in (["--extra", "remove the board"], ["--size", "1K"], ["--timeout", "5"],
                       ["--retries", "1"], ["--skip-existing"], ["--meta", str(self.meta)],
                       ["--flatten-white"], ["--allow-repeat"], ["--out", str(self.tmp / "new.png")]):
            self.run_json(self.argv + change + ticket, 2)
        self.src.write_bytes(self.src2.read_bytes())
        self.run_json(self.argv + ticket, 2)
        self.assert_no_posts()

    def test_binding_includes_entire_plan_and_target_preimage(self):
        argv = self.plan_argv([{"input": self.src.name, "subject": "cap", "out": self.out.name}])
        ticket = self.ticket(argv)
        self.plan.write_text(self.plan.read_text("utf8") + "\n", "utf8")
        self.run_json(argv + ticket, 2)
        self.out.write_bytes(b"old")
        argv += ["--overwrite"]
        ticket = self.ticket(argv)
        self.out.write_bytes(b"new")
        self.run_json(argv + ticket, 2)
        self.network.assert_not_called()
        self.assertEqual(self.out.read_bytes(), b"new")

    def test_expiry_predeclared_budget_and_replay_after_rejected_post(self):
        argv = self.argv + ["--max-cost-cny", "1"]
        token = self.dry(argv)["expect"]
        self.run_json(self.argv + ["--confirmed", "--expect", token, "--max-cost-cny", ".18"], 2)
        with mock.patch.object(ark_ledger.time, "time", return_value=4102444800):
            self.run_json(argv + ["--confirmed", "--expect", token], 2)
        self.assert_no_posts()
        self.network.side_effect = http_error(401, {"error": {"message": self.key}})
        paid = argv + ["--confirmed", "--expect", token]
        rejected = self.run_json(paid, 2)
        self.assertEqual((rejected["pending"], rejected["requests"]), (0, 1))
        self.assertIn("确认码", self.run_json(paid, 2)["error"])
        self.assertEqual(self.network.call_count, 1)

    def test_per_item_receipts_and_private_permissions(self):
        argv = self.argv + ["--meta", str(self.meta)]
        ticket = self.ticket(argv)
        self.network.side_effect = [response()]
        result = self.run_json(argv + ticket)
        self.assertEqual(result["succeeded"], 1)
        private = ark_ledger.private_dir()
        self.assertTrue((private / "ledger.sqlite3").is_file())
        if os.name != "nt":
            self.assertEqual(private.stat().st_mode & 0o777, 0o700)
        for p in [self.meta, *private.iterdir()]:
            self.assertNotIn(self.key.encode(), p.read_bytes())
            self.assertNotIn(ticket[2].encode(), p.read_bytes())
            if os.name != "nt":
                self.assertEqual(p.stat().st_mode & 0o077, 0)

    def test_second_process_cannot_claim_shared_quote_during_submission(self):
        paid = self.argv + self.ticket()
        with ark_ledger.open_ledger():
            # Real second process, with transport disabled even if locking regresses.
            code = ("import sys, urllib.request; "
                    "urllib.request.urlopen=lambda *a, **k: sys.exit(91); "
                    "import arkgen; sys.exit(arkgen.main(sys.argv[1:]))")
            proc = subprocess.run([sys.executable, "-B", "-c", code, *paid],
                                  cwd=SCRIPTS, capture_output=True, text=True, timeout=10)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn("正在运行", json.loads(proc.stdout)["error"])
        self.network.side_effect = [response()]
        self.run_json(paid)
        self.assertEqual(self.network.call_count, 1)


class Preflight(Safety):
    def test_setup_and_pricing_do_not_import_image_dependencies(self):
        for program, arguments in (("ecommerce.py", ["setup", "--skip-key-check"]), ("arkgen.py", ["estimate"])):
            proc = subprocess.run([sys.executable, "-B", "-S", str(SCRIPTS / program), *arguments],
                                  capture_output=True, text=True, timeout=15)
            self.assertNotIn("Traceback", proc.stderr)
            self.assertNotIn(self.key, proc.stdout)
            doc = json.loads(proc.stdout)
            if program == "ecommerce.py":
                self.assertFalse(doc["dependencies"]["ready"])
                self.assertIn("Pillow", proc.stdout)
            else:
                self.assertEqual(doc["total_cny"], .12)

    def test_exif_rotation_and_metadata_are_resolved_before_charging(self):
        from PIL import Image
        marker = "QR-private-test-token"
        im = Image.new("RGB", (28, 53), (72, 46, 21))
        exif = im.getexif()
        exif[274] = 6
        exif[270] = marker
        im.save(self.src, exif=exif)
        original = self.src.read_bytes()
        self.assertIn(marker.encode(), original)
        argv = self.argv + ["--meta", str(self.meta)]
        q = self.dry(argv)
        self.assertEqual(q["normalized_references"], 1)
        self.assertNotIn(marker, json.dumps(q))
        self.network.side_effect = [response()]
        actual = self.run_json(argv + self.ticket(argv))
        payload = json.loads(self.network.call_args.args[0].data)
        self.assertNotIn(marker, payload["prompt"])
        raw = base64.b64decode(payload["image"].split(",", 1)[1])
        self.assertNotIn(marker.encode(), raw)
        with Image.open(io.BytesIO(raw)) as edited:
            self.assertEqual(edited.size, (53, 28))
            self.assertEqual(edited.format, "PNG")
            self.assertFalse(edited.getexif())
        self.assertEqual(self.src.read_bytes(), original)
        rec = actual["records"][0]
        self.assertEqual(rec["input_sha256"], [arkgen.digest(original)])
        self.assertEqual(rec["upload_sha256"], [arkgen.digest(raw)])
        self.assertNotIn(marker, self.meta.read_text("utf8"))

    def test_wrong_extension_is_rejected_on_preflight_even_for_same_bytes(self):
        disguised = self.tmp / "wrong.png"
        disguised.write_bytes(self.src.read_bytes())
        argv = self.argv + ["--input", str(self.src), str(disguised), "--bundle"]
        self.assertIn("扩展名", self.dry(argv, 2)["error"])
        self.assert_no_posts()

    def test_preserves_bear_logo_and_pair_without_prompting_for_fringe(self):
        doc = self.dry(self.argv + ["--model", "5.5", "--standard", "preserve",
                                    "--keep", "both slippers; bear logo; color, texture and angle",
                                    "--extra", "Retain the complete pair.", "--background", "transparent"])
        prompt = doc["prompt"].lower()
        for term in ("both slippers", "bear logo", "color", "texture", "angle", "original text", "logos",
                     "hanging tags", "accessories", "transparent background", "complete pair"):
            self.assertIn(term, prompt)
        for term in ("fringe", "#ffffff", "white", "no logo", "blank"):
            self.assertNotIn(term, prompt)
        explicit = self.dry(self.argv + ["--remove", "text on the price tag; loose string"])
        self.assertIn("Remove completely: text on the price tag; loose string", explicit["prompt"])
        self.assert_no_posts()

    def test_last_bad_reference_or_model_prevents_the_whole_plan(self):
        bad = self.tmp / "bad.png"
        first = {"input": self.src.name, "out": "first.png", "subject": "cap"}
        last = dict(first, out="second.png")
        for blob in (b"", image_bytes()[:33], image_bytes(14, 30), image_bytes(20, 321),
                     image_bytes(70, 70, "JPEG")[:-32]):
            bad.write_bytes(blob)
            self.dry(self.plan_argv([first, dict(last, input=bad.name)]), 2)
        # Supply a valid IHDR above the 36 MP ceiling without allocating that image.
        huge = bytearray(image_bytes(20, 20))
        huge[16:24] = struct.pack(">II", 6001, 6000)
        huge[29:33] = struct.pack(">I", zlib.crc32(huge[12:29]))
        bad.write_bytes(huge)
        self.assertIn("36M", self.dry(self.plan_argv([first, dict(last, input=bad.name)]), 2)["error"])
        for changed in ({"input": [self.src.name] * 11}, {"model": "new-model"}, {"size": "bad"},
                        {"size": "0x2048"}, {"background": "unknown"}, {"output_format": "jpeg"}):
            self.dry(self.plan_argv([first, dict(last, **changed)]), 2)
        with mock.patch.object(arkgen, "MAX_INPUT_BYTES", 50):
            self.dry(self.argv, 2)
        self.assert_no_posts()

    def test_budget_for_each_model_and_multireference_count(self):
        q = self.dry(self.argv + ["--model", "5.5", "--input", *([str(self.src)] * 10), "--bundle"])
        self.assertEqual(q["estimate"]["total_cny"], .63)
        self.assertEqual(self.dry(self.argv + ["--model", "5.5", "--size", "3840x2160"])["estimate"]["total_cny"], .57)
        for model in ("flash", "5.0-flash", arkgen.FLASH_MODEL):
            self.dry(self.argv + ["--model", model, "--size", "2880x2880"], 2)
            self.dry(self.argv + ["--model", model, "--background", "transparent"], 2)
        self.assert_no_posts()

    def test_unlisted_models_block_pricing_transport_and_entire_mixed_plan(self):
        models = self.run_json(["models"])
        self.assertEqual([m["model"] for m in models["models"]], [arkgen.FLASH_MODEL, arkgen.SEEDREAM_55])
        self.assertEqual(models["default_model"], arkgen.DEFAULT_MODEL)
        for model in ("doubao-seedream-4-0-20260415", "doubao-seedream-5-0-pro-260628", "5.0", "unknown"):
            self.run_json(["estimate", "--model", model], 2)
            self.assertEqual(arkgen.tier_price(model, 2560000), (None, None))
            self.dry(self.argv + ["--model", model], 2)
            with self.assertRaises(arkgen.ArkError):
                arkgen.post_generate({"model": model}, self.key, timeout=3, retries=0)
            bad = self.plan_argv([{"input": self.src.name, "subject": "cup", "out": "a.png"},
                                  {"input": self.src.name, "subject": "cup", "out": "b.png", "model": model}])
            self.dry(bad, 2)
        self.assert_no_posts()

    def test_flash_only_accepts_a_single_actually_transparent_reference_for_transparent_output(self):
        from PIL import Image
        src = self.tmp / "rgba.png"
        argv = self.argv + ["--input", str(src), "--model", "5.0-flash", "--background", "transparent"]
        im = Image.new("RGBA", (64, 64), (12, 20, 30, 255))
        im.save(src)
        self.assertIn("透明或半透明", self.dry(argv, 2)["error"])
        im.putpixel((0, 0), (12, 20, 30, 128))
        im.save(src)
        q = self.dry(argv)
        self.assertEqual(q["model"], arkgen.FLASH_MODEL)
        self.assertEqual(q["estimate"]["total_cny"], .12)
        self.dry(argv + ["--input", str(src), str(src), "--bundle"], 2)
        im.putalpha(0)
        im.save(src)
        self.dry(argv, 2)
        self.assert_no_posts()

    def test_same_subject_two_models_compare_normal_price_and_verified_prompt_identity(self):
        common = {"input": self.src.name, "subject": "cup", "keep": "ceramic handle"}
        argv = self.plan_argv([dict(common, model="5.5", out="default.png"),
                               dict(common, model="5.0-flash", out="flash.png"),
                               dict(common, model=arkgen.FLASH_MODEL, out="flash-copy.png")])
        argv += ["--concurrency", "1"]
        q = self.dry(argv)
        self.assertEqual((q["to_generate"], q["reused"], q["estimate"]["total_cny"]), (2, 1, .30))
        self.network.side_effect = [response(successful_doc(model=arkgen.SEEDREAM_55)), response()]
        run = self.run_json(argv + self.ticket(argv))
        self.assertEqual((run["requests"], run["reused"], run["cost_estimate_cny"]), (2, 1, .30))
        sent = [json.loads(call.args[0].data) for call in self.network.call_args_list]
        self.assertEqual([p.pop("model") for p in sent], [arkgen.SEEDREAM_55, arkgen.FLASH_MODEL])
        self.assertEqual(sent[0], sent[1])
        verified = arkgen.verified_outputs(argv[1:])
        self.assertEqual([v["model"] for v in verified], [arkgen.SEEDREAM_55, arkgen.FLASH_MODEL, arkgen.FLASH_MODEL])
        self.assertEqual([v["estimated_cny"] for v in verified], [.18, .12, .12])
        self.assertEqual({v["prompt_sha256"] for v in verified}, {arkgen.digest(sent[0]["prompt"].encode())})
        self.assertEqual({(v["size"], v["background"]) for v in verified}, {("1600x1600", "opaque")})
        self.assertEqual(self.network.call_count, 2)

    def test_primary_sidecar_meta_conflicts_and_original_protection(self):
        orig = self.tmp / "prod_white.png"
        orig.write_bytes(image_bytes(42, 42))
        before = orig.read_bytes()
        originals = ["generate", "--subject", "cap", "--input", str(orig), "--overwrite"]
        self.dry(originals + ["--out", str(orig)], 2)
        self.dry(originals + ["--out", str(self.tmp / "prod.png"), "--flatten-white"], 2)
        self.dry(self.argv + ["--meta", str(self.src), "--overwrite"], 2)
        orig2 = self.tmp / "main_white.png"
        orig2.write_bytes(b"do not replace")
        self.dry(self.argv + ["--flatten-white"], 2)
        self.assertEqual(orig2.read_bytes(), b"do not replace")
        first = {"input": self.src.name, "out": "A.png", "subject": "cap"}
        for name in ("a.png", "A_white.png", "foo/../A.png", "A.png/other.png"):
            self.dry(self.plan_argv([first, dict(first, out=name)]) + ["--flatten-white"], 2)
        self.assertEqual(orig.read_bytes(), before)
        self.assert_no_posts()

    def test_output_aliases_and_unrelated_meta_are_rejected(self):
        linked = self.tmp / "linked.png"
        os.link(self.src, linked)
        self.dry(self.argv + ["--out", str(linked), "--overwrite"], 2)
        if os.name != "nt":
            symlink = self.tmp / "symlink.png"
            symlink.symlink_to(self.src)
            self.dry(self.argv + ["--out", str(symlink), "--overwrite"], 2)
        for data in (b"not json", b"{}\n", b"\xff\xd8\xff", b'{"ok":true}'):
            self.meta.write_bytes(data)
            self.dry(self.argv + ["--meta", str(self.meta)], 2)
            self.assertEqual(self.meta.read_bytes(), data)
        self.assert_no_posts()

    def test_no_late_overwrite_after_quote_or_during_post(self):
        ticket = self.ticket()
        self.out.write_bytes(b"new file")
        self.run_json(self.argv + ticket, 2)
        self.assertEqual(self.out.read_bytes(), b"new file")
        self.network.assert_not_called()
        self.out.unlink()

        def collide(*_, **__):
            self.out.write_bytes(b"concurrent file")
            return response()

        self.network.side_effect = collide
        result = self.run_json(self.argv + self.ticket(), 2)
        self.assertEqual(result["pending"], 1)
        self.assertEqual(self.out.read_bytes(), b"concurrent file")

    def test_large_plan_compact_dedup_and_effective_quote(self):
        rows = [{"input": self.src.name, "subject": "bag", "out": f"render/{n}.png"} for n in range(4000)]
        argv = self.plan_argv(rows)
        q = self.dry(argv)
        self.assertEqual((q["planned"], q["to_generate"], q["reused"]), (4000, 1, 3999))
        self.assertEqual(q["estimate"]["total_cny"], .12)
        for i, row in enumerate(rows):
            row["extra"] = str(i)
        q = self.dry(self.plan_argv(rows) + ["--max-cost-cny", "50"])
        self.assertEqual((q["to_generate"], q["estimate"]["total_cny"]), (4000, 480.0))
        self.assertFalse(q["within_budget"])
        self.assertIsNone(q["expect"])
        self.assertNotIn("requests", q)
        self.assert_no_posts()


    def test_every_category_gets_the_same_clean_standard_and_real_parts_survive(self):
        cases = ("ceramic mug with a separate lid", "wool scarf", "crossbody bag",
                 "digital camera with a strap", "toy with detachable pieces", "a pair of slippers")
        for category in cases:
            with self.subTest(category=category):
                p = arkgen.build_prompt(category)
                self.assertIn(category, p)
                for term in ("Remove all text", "brand lettering", "printed text", "pseudo-characters",
                             "Remove sewn labels", "care labels", "metal nameplates", "same material",
                             "external hangtags", "price cards", "solely to attach those tags",
                             "decorative beads", "non-text graphics", "exact product count", "camera angle",
                             "text-free emblems", "graphic trademarks", "brand-only patches",
                             "detachable component", "positions", "original colors", "texture"):
                    self.assertIn(term, p)
                self.assertNotIn("preserve all original text", p)
                self.assertNotIn("Keep sewn labels", p)
                self.assertNotIn("fringe", p)
        q = self.dry(self.argv + ["--model", "5.5", "--keep", "both slippers and their embroidered bear motifs",
                                  "--remove", "unrelated white coat", "--background", "transparent"])
        self.assertIn("embroidered bear motifs", q["prompt"])
        self.assertIn("unrelated white coat", q["prompt"])
        self.assertNotIn("white background", q["prompt"].lower())
        self.assertNotIn("#ffffff", q["prompt"].lower())
        self.assertIn("transparent", q["prompt"])

    def test_plan_cannot_bypass_flat_lay_or_corner_requirements(self):
        row = {"input": self.src.name, "out": "flat.png", "view": "flat-lay",
               "zones": "right,bottom-left", "prompt": "Only this product."}
        self.dry(self.plan_argv([row]), 2)
        row["input"] = [self.src.name, self.src.name]
        self.dry(self.plan_argv([row]), 2)
        row["input"] = [self.src.name, self.src2.name]
        plan = self.plan_argv([row])
        q = self.dry(plan)
        self.assertIn("every layer", q["prompt"])
        self.assertIn("right, bottom-left", q["prompt"])
        self.assertIn("unfold the garment", q["prompt"])
        self.assertEqual(q["estimate"]["total_cny"], .12)
        self.assertEqual(q["sample"][0]["zones"], ["right","bottom-left"])
        row["view"] = "invent"
        self.dry(self.plan_argv([row]), 2)
        self.assert_no_posts()

    def test_row_standard_survives_custom_prompt_and_label(self):
        rows = [
            {"input": self.src.name, "out": "a.png", "subject": "cup"},
            {"input": self.src.name, "out": "b.png", "subject": "cup", "standard": "preserve"},
            {"input": self.src.name, "out": "c.png", "subject": "cup", "label": "Only remove the price."},
            {"input": self.src.name, "out": "d.png", "prompt": "A precise custom edit."},
        ]
        argv = self.plan_argv(rows)
        q = self.dry(argv + ["--verbose"])
        self.assertEqual(q["to_generate"], 4)
        a, b, c, d = q["requests"]
        self.assertEqual([r["standard"] for r in (a, b, c, d)], ["clean", "preserve", "clean", "clean"])
        self.assertIn("Remove all text", a["prompt"])
        self.assertIn("preserve all original text", b["prompt"])
        self.assertIn("Remove all text", c["prompt"])
        self.assertIn("Only remove the price.", c["prompt"])
        self.assertTrue(d["prompt"].startswith("A precise custom edit."))
        self.assertIn("Remove all brand logos", d["prompt"])
        self.assertIn("Remove all text", self.dry(self.argv + ["--label", "none"])["prompt"])
        self.dry(self.plan_argv([dict(rows[0], standard="unknown")]), 2)
        self.assert_no_posts()


class Recovery(Safety):
    def test_pending_captures_service_receipt_but_not_sensitive_body_or_header(self):
        error = http_error(502, {"error": {"message": self.key}})
        error.headers = {"X-Request-Id": "receipt-12345"}
        self.network.side_effect = [error]
        self.run_json(self.argv + self.ticket(), 2)
        item = self.run_json(["pending"])["items"][0]
        self.assertEqual(item["provider_request_id"], "receipt-12345")
        # A pending source blocks every prompt. Use a different source for the second failure.
        other = self.argv + ["--input", str(self.src2), "--extra", "another", "--out", str(self.tmp / "other.png")]
        failure = response({"data": []})
        failure.headers = {"X-Request-Id": self.key}
        self.network.side_effect = [failure]
        self.run_json(other + self.ticket(other), 2)
        self.assertIsNone(self.run_json(["pending"])["items"][1]["provider_request_id"])

    def test_unknown_network_outcomes_never_repost_and_block_new_quotes(self):
        cases = [TimeoutError(self.key), http_error(503, {"error": {"message": self.key}}),
                 http_error(429, {"error": {"message": "uncertain"}}),
                 FakeHTTPResponse(b"oops"), response({"data": [], "message": self.key})]
        for index, error in enumerate(cases):
            # Each simulated network failure needs a distinct unbilled original.
            self.src.write_bytes(image_bytes(64 + index, 64, "JPEG"))
            argv = self.argv + ["--extra", str(index), "--out", str(self.tmp / f"unknown-{index}.png"),
                                "--retries", "3", "--meta", str(self.meta)]
            self.network.side_effect = [error, response()]
            doc = self.run_json(argv + self.ticket(argv), 2)
            self.assertEqual((doc["requests"], doc["pending"]), (1, 1))
            self.assertIsNone(doc["cost_estimate_cny"])
            self.assertEqual(self.network.call_count, index + 1)
            self.assertIn("待核", self.dry(argv + ["--allow-repeat"], 2)["error"])
        self.assertNotIn(self.key, self.meta.read_text("utf8"))
        self.assertEqual(self.run_json(["pending"])["pending"], len(cases))

    def test_default_does_not_resubmit_even_on_rate_limit(self):
        self.network.side_effect = [http_error(429, {"error": {"code": "RateLimit"}}), response()]
        doc = self.run_json(self.argv + self.ticket(), 2)
        self.assertEqual((doc["requests"], doc["succeeded"], self.network.call_count), (1, 0, 1))

    def test_only_explicit_rate_limit_rejections_retry_and_count_attempts(self):
        self.network.side_effect = [http_error(429, {"error": {"code": "RateLimit"}}), response()]
        argv = self.argv + ["--retries", "1"]
        with mock.patch.object(arkgen.time, "sleep"):
            doc = self.run_json(argv + self.ticket(argv))
        self.assertEqual((doc["requests"], doc["succeeded"], doc["pending"]), (2, 1, 0))
        self.assertEqual(doc["cost_estimate_cny"], .12)
        self.assertEqual(self.network.call_count, 2)

    def test_reconciliation_records_only_and_requires_fresh_confirmation(self):
        self.network.side_effect = [TimeoutError(), TimeoutError(), response()]
        self.run_json(self.argv + self.ticket(), 2)
        item = self.run_json(["pending"])["items"][0]
        argv = ["reconcile", "--id", item["id"], "--outcome", "not-billed", "--evidence", "test-proof-1"]
        self.run_json(argv)
        self.run_json(argv, 2)
        self.run_json(self.argv, 2)
        self.assertEqual(self.network.call_count, 1)
        self.run_json(self.argv + self.ticket(), 2)
        item = self.run_json(["pending"])["items"][0]
        self.run_json(["reconcile", "--id", item["id"], "--outcome", "billed", "--evidence", "test-proof-2"])
        self.assertIn("--allow-repeat", self.dry(code=2)["error"])
        argv = self.argv + ["--allow-repeat"]
        self.run_json(argv + self.ticket(argv))
        self.assertEqual(self.network.call_count, 3)

    def test_crash_after_intent_is_recoverable_and_blocks_replay(self):
        self.network.side_effect = KeyboardInterrupt
        paid = self.argv + self.ticket()
        with self.assertRaises(KeyboardInterrupt):
            self._run(paid)
        items = self.run_json(["pending"])["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["pre_estimate_cny"], .12)
        self.assertIsNone(items[0]["cost_estimate_cny"])
        self.assertIn("待核", self.dry(code=2)["error"])
        self.run_json(paid, 2)
        self.assertEqual(self.network.call_count, 1)

    def test_crash_between_submissions_keeps_completed_record_and_resumes(self):
        rows = [{"input": f.name, "subject": "camera", "out": f.stem + ".png"} for f in (self.src, self.src2)]
        argv = self.plan_argv(rows) + ["--skip-existing", "--concurrency", "1"]
        original = arkgen._payload
        self.network.side_effect = [response(), response()]

        def interrupted(job):
            if job.row == 2:
                raise KeyboardInterrupt
            return original(job)

        with mock.patch.object(arkgen, "_payload", side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                self._run(argv + self.ticket(argv))
        self.assertTrue((self.tmp / "orig.png").is_file())
        self.assertEqual(len(self.meta.read_text("utf8").splitlines()), 1)
        self.assertEqual(self.run_json(["pending"])["pending"], 0)
        partial = self.dry(argv)
        self.assertEqual((partial["skipped"], partial["to_generate"]), (1, 1))
        resumed = self.run_json(argv + self.ticket(argv))
        self.assertEqual((resumed["skipped"], resumed["requests"]), (1, 1))
        self.assertEqual(len(self.meta.read_text("utf8").splitlines()), 2)
        self.assertEqual(self.network.call_count, 2)
        self.assertEqual([r["row"] for r in arkgen.verified_outputs(argv[1:])], [1, 2])

    def test_one_good_one_unknown_and_one_unsent_are_accounted_for(self):
        rows = [{"input": self.src.name, "subject": str(i), "out": f"item{i}.png"} for i in range(3)]
        argv = self.plan_argv(rows) + ["--concurrency", "1"]
        self.network.side_effect = [response(), TimeoutError()]
        result = self.run_json(argv + self.ticket(argv), 2)
        self.assertEqual((result["requests"], result["pending"], result["succeeded"]), (2, 1, 1))
        self.assertIsNone(result["cost_estimate_cny"])
        self.assertEqual(result["known_cost_estimate_cny"], .12)
        self.assertEqual(self.network.call_count, 2)


class ReceiptValidation(Safety):
    def test_https_result_download_has_no_key_and_no_signed_url_in_metadata(self):
        argv = self.argv + ["--response-format", "url", "--meta", str(self.meta)]
        url = "https://example.invalid/graphic.png?token=private-test-url"
        doc = {"data": [{"url": url, "size": "1600x1600"}]}
        self.network.side_effect = [response(doc), FakeHTTPResponse(image_bytes())]
        result = self.run_json(argv + self.ticket(argv))
        self.assertEqual(result["requests"], 1)
        req = self.network.call_args_list[1].args[0]
        self.assertEqual(req.get_method(), "GET")
        self.assertIsNone(req.get_header("Authorization"))
        self.assertNotIn("private-test-url", self.meta.read_text("utf-8"))

    def test_jpeg_and_preset_use_real_result_dimensions_and_formats(self):
        dest = self.tmp / "other.jpg"
        argv = self.argv + ["--model", "5.5", "--out", str(dest), "--output-format", "jpeg", "--size", "2K"]
        data = {"b64_json": base64.b64encode(image_bytes(2368, 1776, "JPEG")).decode(),
                "size": "2368x1776", "background": "opaque", "output_format": "jpeg"}
        self.network.side_effect = [response({"data": [data]})]
        result = self.run_json(argv + self.ticket(argv))
        self.assertEqual(result["cost_estimate_cny"], .28)
        self.assertEqual(result["images"][0]["format"], "jpeg")
        self.assertEqual(len(arkgen.verified_outputs(argv[1:])), 1)

    def test_missing_size_uses_verified_pixels_instead_of_provider_default(self):
        doc = successful_doc()
        del doc["data"][0]["size"]
        self.network.side_effect = [response(doc)]
        result = self.run_json(self.argv + self.ticket())
        self.assertEqual(result["pre_estimate_cny"], result["cost_estimate_cny"])
        self.assertEqual(result["cost_estimate_cny"], .12)

    def test_corrupt_and_contradictory_responses_never_create_good_records(self):
        base = successful_doc()
        data = base["data"][0]
        cases = [dict(data, b64_json=base64.b64encode(image_bytes()[:33]).decode()),
                 dict(data, size="2048x2048"), dict(data, output_format="jpeg"),
                 dict(data, background="transparent"),
                 dict(data, b64_json=base64.b64encode(image_bytes(1024, 1024)).decode(), size="1024x1024"),
                 dict(data, b64_json=base64.b64encode(image_bytes(fmt="JPEG")).decode())]
        docs = [dict(base, data=[item]) for item in cases]
        docs.extend([dict(base, data=[data, data]), dict(base, usage={"generated_images": 2}),
                     dict(base, model="another-model")])
        self.network.side_effect = [response(doc) for doc in docs]
        for i in range(len(docs)):
            self.src.write_bytes(image_bytes(64 + i, 64, "JPEG"))
            dest = self.tmp / f"invalid-{i}.png"
            argv = self.argv + ["--out", str(dest), "--extra", str(i)]
            result = self.run_json(argv + self.ticket(argv), 2)
            self.assertEqual(result["pending"], 1)
            self.assertFalse(dest.exists())
            self.assertIsNone(result["cost_estimate_cny"])
        self.assertEqual(self.network.call_count, len(docs))

    def test_validated_skip_rejects_changed_source_output_and_old_metadata(self):
        argv = self.argv + ["--meta", str(self.meta)]
        self.network.side_effect = [response()]
        self.run_json(argv + self.ticket(argv))
        with mock.patch.object(arkgen, "resolve_key", side_effect=AssertionError("must not read credentials")):
            valid = self.run_json(argv + ["--skip-existing"])
            self.assertEqual((valid["skipped"], valid["requests"], valid["cost_estimate_cny"]), (1, 0, 0))
            verified = arkgen.verified_outputs(argv[1:])
            self.assertEqual(verified[0]["sha256"], arkgen.digest(self.out.read_bytes()))
            self.assertEqual(verified[0]["standard"], "clean")
        original = self.src.read_bytes()
        self.src.write_bytes(self.src2.read_bytes())
        self.run_json(argv + ["--skip-existing"], 2)
        self.src.write_bytes(original)
        self.out.write_bytes(image_bytes(color=(222, 40, 36)))
        self.run_json(argv + ["--skip-existing"], 2)
        other = self.tmp / "another.png"
        new_argv = argv + ["--out", str(other)]
        stale = self.dry(new_argv, 2)
        self.assertIn("recover", stale["error"])
        self.assertNotIn("expect", stale)
        # Only an explicitly requested new purchase can even be quoted.
        q = self.dry(new_argv + ["--allow-repeat"])
        self.assertEqual((q["reused"], q["to_generate"]), (0, 1))
        self.run_json(new_argv, 2)
        self.assertFalse(other.exists())
        self.out.write_bytes(b"")
        self.dry(argv + ["--skip-existing"], 2)
        self.assertEqual(self.network.call_count, 1)

    def test_verified_outputs_is_readonly_and_requires_all_originals_and_results(self):
        rows = [{"input": [self.src.name, self.src2.name], "subject": "toy", "standard": "preserve",
                 "out": self.out.name}]
        argv = self.plan_argv(rows)
        doc = successful_doc()
        doc["usage"]["input_images"] = 2
        self.network.side_effect = [response(doc)]
        self.run_json(argv + self.ticket(argv))
        snapshots = {p: (p.read_bytes(), p.stat().st_mtime_ns)
                     for p in [self.out, self.meta, *ark_ledger.private_dir().iterdir()]}
        with mock.patch.object(arkgen, "resolve_key", side_effect=AssertionError("read key")):
            result = arkgen.verified_outputs(argv[1:])
            self.assertEqual(result[0]["standard"], "preserve")
            self.assertEqual(result[0]["input_sha256"],
                             [arkgen.digest(p.read_bytes()) for p in (self.src, self.src2)])
            for flag in (["--confirmed"], ["--allow-repeat"], ["--expect", "abc"], ["--overwrite"]):
                with self.assertRaises(arkgen.ArkError):
                    arkgen.verified_outputs(argv[1:] + flag)
        for path, before in snapshots.items():
            self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)
        self.plan_argv([*rows, {"skip": True}])
        with self.assertRaises(arkgen.ArkError):
            arkgen.verified_outputs(argv[1:])
        self.plan_argv(rows)
        self.src2.write_bytes(self.src.read_bytes())
        with self.assertRaises(arkgen.ArkError):
            arkgen.verified_outputs(argv[1:])
        self.assertEqual(self.network.call_count, 1)

    def test_transparent_background_and_flattened_sidecar_require_matched_hashes(self):
        argv = self.argv + ["--model", "5.5", "--background", "transparent", "--flatten-white"]
        doc = successful_doc(model=arkgen.SEEDREAM_55)
        doc["data"][0].update(background="transparent",
                              b64_json=base64.b64encode(image_bytes(transparent=True)).decode())
        self.network.side_effect = [response(doc)]
        self.run_json(argv + self.ticket(argv))
        side = self.tmp / "main_white.png"
        self.assertTrue(side.is_file())
        self.assertEqual(len(arkgen.verified_outputs(argv[1:])), 1)
        side.write_bytes(image_bytes())
        self.run_json(argv + ["--skip-existing"], 2)
        with self.assertRaises(arkgen.ArkError):
            arkgen.verified_outputs(argv[1:])
        side.unlink()
        self.dry(argv + ["--skip-existing"], 2)
        self.assertEqual(self.network.call_count, 1)


if __name__ == "__main__":
    unittest.main()
