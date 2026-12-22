import base64
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import arkgen  # noqa: E402


def image_bytes(w=1600, h=1600, fmt="PNG", color=(45, 97, 120), transparent=False):
    from PIL import Image
    out = io.BytesIO()
    im = Image.new("RGB", (w, h), color)
    if transparent:
        im = im.convert("RGBA")
        im.putpixel((0, 0), (0, 0, 0, 0))
    im.save(out, fmt)
    return out.getvalue()


class FakeHTTPResponse:
    def __init__(self, body):
        self._body = body

    def read(self, size=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(code, payload):
    return urllib.error.HTTPError(
        url="https://example.invalid", code=code, msg="err",
        hdrs=None, fp=io.BytesIO(json.dumps(payload).encode("utf-8")),
    )


def successful_doc(w=1600, h=1600, model="doubao-seedream-5-0-flash-260915"):
    blob = image_bytes(w, h)
    return {
        "model": model,
        "created": 1797913824,
        "data": [{
            "b64_json": base64.b64encode(blob).decode("ascii"),
            "size": f"{w}x{h}",
            "output_format": "png",
            "background": "opaque",
        }],
        "usage": {"input_images": 1, "generated_images": 1, "output_tokens": w * h // 256,
                  "total_tokens": w * h // 256},
    }


class Pricing(unittest.TestCase):
    def test_size_parsing(self):
        self.assertEqual(arkgen.size_to_pixels("1K"), 1024 * 1024)
        self.assertEqual(arkgen.size_to_pixels("1.5K"), 1536 * 1536)
        self.assertEqual(arkgen.size_to_pixels("2K"), 2048 * 2048)
        self.assertEqual(arkgen.size_to_pixels("1600x1600"), 2560000)
        self.assertEqual(arkgen.size_to_pixels("2048×2048"), 4194304)
        self.assertIsNone(arkgen.size_to_pixels("huge"))
        self.assertIsNone(arkgen.size_to_pixels(None))

    def test_seedream55_tiers_and_total(self):
        est = arkgen.estimate_cost("doubao-seedream-5-5-261028", 1, 1, "1600x1600")
        self.assertEqual(est["output_unit_cny"], 0.13)
        self.assertEqual(est["inputs_cny"], 0.05)
        self.assertEqual(est["total_cny"], 0.18)

        est2k = arkgen.estimate_cost("doubao-seedream-5-5-261028", 1, 1, "2K")
        self.assertEqual(est2k["output_unit_cny"], 0.23)
        self.assertEqual(est2k["total_cny"], 0.28)

        est_big = arkgen.estimate_cost("doubao-seedream-5-5-261028", 1, 1, "2880x2880")
        self.assertEqual(est_big["output_unit_cny"], 0.52)

    def test_tier_boundary_is_inclusive_low(self):
        price, _ = arkgen.tier_price("doubao-seedream-5-5-261028", 2610000)
        self.assertEqual(price, 0.13)
        price2, _ = arkgen.tier_price("doubao-seedream-5-5-261028", 2610001)
        self.assertEqual(price2, 0.23)

    def test_only_two_models_accept_canonical_ids_and_supported_aliases(self):
        self.assertEqual(list(arkgen.MODELS), [arkgen.FLASH_MODEL, arkgen.SEEDREAM_55])
        for model in ("5.5", "Seedream 5.5", arkgen.SEEDREAM_55):
            estimate = arkgen.estimate_cost(model, 2, 1, "1600x1600")
            self.assertEqual(estimate["model"], arkgen.SEEDREAM_55)
            self.assertEqual(estimate["total_cny"], 0.23)
        for model in ("flash", "Flash", "5.0-flash", "5.0 Flash", "Seedream 5.0 Flash", arkgen.FLASH_MODEL):
            estimate = arkgen.estimate_cost(model, 2, 1, "1600x1600")
            self.assertEqual(estimate["model"], arkgen.FLASH_MODEL)
            self.assertEqual(estimate["total_cny"], 0.12)

    def test_flash_is_flat_and_unknown_model_is_honest(self):
        est = arkgen.estimate_cost("doubao-seedream-5-0-flash-260915", 1, 1, "1600x1600")
        self.assertEqual(est["total_cny"], 0.12)
        unk = arkgen.estimate_cost("not-a-model", 1, 1, "1600x1600")
        self.assertFalse(unk["known_model"])
        self.assertIsNone(unk["total_cny"])


class PromptTemplate(unittest.TestCase):
    def test_template_has_all_mandatory_clauses(self):
        text = arkgen.build_prompt(
            "plaid wool scarf",
            remove="sunglasses; paper tag with string; wooden floor",
            keep="same plaid pattern and folds",
            fringe="fringe",
            extra="Remove gray haze over fringe.",
        )
        self.assertIn("showing ONLY the plaid wool scarf", text)
        self.assertIn("Remove completely: sunglasses; paper tag with string; wooden floor", text)
        self.assertIn("do not move, rotate, zoom, crop, mirror or recompose", text.lower())
        self.assertIn("no letters, no numbers", text)
        self.assertIn("brand lettering", text)
        self.assertIn("Remove external hangtags", text)
        self.assertIn("Remove all brand logos", text)
        self.assertIn("Keep the fringe complete", text)
        self.assertIn("#FFFFFF", text)
        self.assertIn("Remove gray haze over fringe.", text)

    def test_remove_the_whole_label_even_if_blank_and_reconnect_the_product(self):
        text = arkgen.build_prompt("一条格纹围巾", fringe="细流苏", label="left seam", zones=["left"],
                                   remove="金色品牌吊牌", keep="原有流苏和格子")
        for term in ("Remove sewn labels", "care labels", "blank beige", "metal nameplates",
                     "label-only", "stitching", "background", "plaid", "left seam", "金色品牌吊牌",
                     "原有流苏和格子", "Keep the 细流苏 complete", "entire image for labels and props"):
            self.assertIn(term, text)
        for term in ("Keep sewn labels", "blank label faces", "integral sewn labels"):
            self.assertNotIn(term, text)
        preserve = arkgen.build_prompt("一条格纹围巾", standard="preserve")
        self.assertIn("preserve all original text", preserve)
        self.assertIn("Keep hanging tags", preserve)
        self.assertNotIn("Remove sewn labels", preserve)

    def test_scarf_scene_removes_only_props_and_never_targets_the_merchandise(self):
        for subject in ("围巾", "格纹披肩", "wool scarves", "SHAWL", "original product(s)",
                        "exact product(s) shown in the source photo, with all their real accessories"):
            with self.subTest(subject=subject):
                text = arkgen.build_prompt(subject)
                for term in ("only a scarf or shawl", "black handbag", "gold clasp", "wristwatch",
                             "white coat", "seat", "sofa"):
                    self.assertIn(term, text)
        for subject in ("one black handbag", "大衣", "one wristwatch", "一张沙发"):
            with self.subTest(subject=subject):
                text = arkgen.build_prompt(subject)
                self.assertIn("showing ONLY the " + subject, text)
                self.assertNotIn("only a scarf or shawl", text)
                self.assertIn("functional hardware", text)

    def test_none_switches_and_required_subject(self):
        text = arkgen.build_prompt("navy cap", label="none", fringe="none")
        self.assertIn("no letters, no numbers", text)
        self.assertNotIn("silhouette, corners", text)
        self.assertIn("navy cap", text)
        with self.assertRaises(arkgen.ArkError):
            arkgen.build_prompt("   ")


class KeyHandling(unittest.TestCase):
    def test_env_and_file_sources(self):
        with tempfile.TemporaryDirectory() as td:
            good = Path(td) / "ark.json"
            good.write_text(json.dumps({"api_key": "file-key"}), "utf8")
            with mock.patch.dict(os.environ, {"ECOMMERCE_ARK_KEY_FILE": str(good)}, clear=True):
                self.assertEqual(arkgen.resolve_key(), ("file-key", "file:" + str(good)))
            with mock.patch.dict(os.environ, {"ARK_API_KEY": "env-key",
                                               "ECOMMERCE_ARK_KEY_FILE": str(good)}, clear=True):
                self.assertEqual(arkgen.resolve_key(), ("env-key", "env:ARK_API_KEY"))
            txt = Path(td) / "key.txt"
            txt.write_text("# comment\nARK_API_KEY='plain-key'\n", "utf8")
            with mock.patch.dict(os.environ, {"ECOMMERCE_ARK_KEY_FILE": str(txt)}, clear=True):
                self.assertEqual(arkgen.resolve_key(), ("plain-key", "file:" + str(txt)))
            with mock.patch.dict(os.environ, {}, clear=True):
                with mock.patch.object(arkgen, "key_candidates", return_value=[Path(td) / "missing"]):
                    self.assertEqual(arkgen.resolve_key(), (None, None))


class Transport(unittest.TestCase):
    def test_payload_contract_and_cost(self):
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["req"] = req
            return FakeHTTPResponse(json.dumps(successful_doc()).encode("utf-8"))

        with mock.patch.object(arkgen.urllib.request, "urlopen", side_effect=fake_urlopen):
            doc = arkgen.post_generate({"prompt": "x", "watermark": False, "size": "1600x1600",
                                        "model": "doubao-seedream-5-5-261028"}, "secret-key",
                                       timeout=30, retries=0)
        self.assertEqual(doc["usage"]["output_tokens"], 10000)
        req = captured["req"]
        self.assertEqual(req.get_header("Authorization"), "Bearer secret-key")
        body = json.loads(req.data.decode("utf-8"))
        self.assertFalse(body["watermark"])

    def test_429_retries_then_succeeds(self):
        calls = {"n": 0}

        def fake_urlopen(req, timeout=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise http_error(429, {"error": {"code": "RateLimit", "message": "slow down"}})
            return FakeHTTPResponse(json.dumps(successful_doc()).encode("utf-8"))

        with mock.patch.object(arkgen.urllib.request, "urlopen", side_effect=fake_urlopen), \
                mock.patch.object(arkgen.time, "sleep", return_value=None):
            doc = arkgen.post_generate({"model": arkgen.DEFAULT_MODEL, "prompt": "x"}, "k", timeout=30, retries=1)
        self.assertEqual(calls["n"], 2)
        self.assertIn("data", doc)

    def test_401_is_not_retried_and_explains(self):
        calls = {"n": 0}

        def fake_urlopen(req, timeout=None):
            calls["n"] += 1
            raise http_error(401, {"error": {"code": "AuthenticationError", "message": "bad key"}})

        with mock.patch.object(arkgen.urllib.request, "urlopen", side_effect=fake_urlopen), \
                mock.patch.object(arkgen.time, "sleep", return_value=None):
            with self.assertRaises(arkgen.ArkError) as ctx:
                arkgen.post_generate({"model": arkgen.DEFAULT_MODEL, "prompt": "x"}, "k", timeout=30, retries=2)
        self.assertEqual(calls["n"], 1)
        self.assertIn("401", str(ctx.exception))
        self.assertIn("ARK_API_KEY", str(ctx.exception))


class OfflineCLI(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        self.src = self.tmp / "orig.jpg"
        self.src.write_bytes(image_bytes(40, 45, "JPEG"))
        self.src2 = self.tmp / "orig2.jpg"
        self.src2.write_bytes(image_bytes(40, 45, "JPEG", (105, 30, 17)))
        env = {"HOME": str(self.tmp), "USERPROFILE": str(self.tmp),
               "ECOMMERCE_ARTWORK_HOME": str(self.tmp / "private"),
               "ECOMMERCE_ARK_KEY_FILE": str(self.tmp / "missing"),
               "ARK_API_KEY": ""}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        network = mock.patch.object(arkgen.urllib.request, "urlopen", side_effect=AssertionError("no network"))
        self.network = network.start()
        self.addCleanup(network.stop)

    def _run(self, argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = arkgen.main(argv)
        return code, buf.getvalue()

    def _authorized(self, argv):
        code, raw = self._run(argv + ["--dry-run"])
        self.assertEqual(code, 0, raw)
        quote = json.loads(raw)
        self.assertTrue(quote["expect"], raw)
        return self._run(argv + ["--confirmed", "--expect", quote["expect"],
                                 "--max-cost-cny", str(quote["estimate"]["total_cny"])])


class GenerateCLI(OfflineCLI):
    def test_inline_and_file_prompt_cannot_omit_the_clean_finish(self):
        path = self.tmp / "custom.txt"
        path.write_text("Keep all accessories.", "utf8")
        for choice in (["--prompt", "Keep all accessories."], ["--prompt-file", str(path)]):
            with self.subTest(choice=choice[0]):
                code, out = self._run([
                    "generate", "--input", str(self.src), "--out", str(self.tmp / "out.png"),
                    "--subject", "one scarf", "--extra", "Keep decorative motifs.", *choice, "--dry-run",
                ])
                self.assertEqual(code, 0, out)
                prompt = json.loads(out)["prompt"]
                self.assertTrue(prompt.startswith("Keep all accessories."))
                self.assertLess(prompt.index("Keep decorative motifs."), prompt.index("Remove sewn labels"))
                self.assertIn("metal nameplates", prompt)
                self.assertIn("gold clasp", prompt)
                self.network.assert_not_called()

    def test_dry_run_never_touches_network(self):
        with mock.patch.object(arkgen.urllib.request, "urlopen", side_effect=AssertionError("no network")):
            code, out = self._run([
                "generate", "--input", str(self.src), "--out", str(self.tmp / "out.png"),
                "--subject", "plaid wool scarf", "--dry-run",
            ])
        self.assertEqual(code, 0)
        doc = json.loads(out)
        self.assertTrue(doc["dry_run"])
        self.assertEqual(doc["estimate"]["total_cny"], 0.12)
        self.assertFalse((self.tmp / "out.png").exists())

    def test_real_generate_writes_file_meta_and_hides_key(self):
        env = {"ARK_API_KEY": "super-secret-test-key"}
        out = self.tmp / "out.png"
        meta = self.tmp / "meta.jsonl"
        with mock.patch.dict(os.environ, env, clear=False):
            with mock.patch.object(arkgen.urllib.request, "urlopen",
                                   side_effect=lambda req, timeout=None:
                                   FakeHTTPResponse(json.dumps(successful_doc()).encode("utf-8"))):
                code, stdout = self._authorized([
                    "generate", "--input", str(self.src), "--out", str(out),
                    "--subject", "plaid wool scarf", "--remove", "paper tag; wooden floor",
                    "--fringe", "fringe", "--meta", str(meta),
                ])
        self.assertEqual(code, 0, stdout)
        self.assertNotIn("super-secret-test-key", stdout)
        self.assertTrue(out.is_file())
        self.assertTrue(meta.is_file())
        self.assertNotIn("super-secret-test-key", meta.read_text("utf8"))
        row = json.loads(meta.read_text("utf8").strip())
        self.assertEqual(row["cost_estimate_cny"]["total_cny"], 0.12)
        self.assertEqual(row["request"]["watermark"], False)

    def test_existing_output_refused_before_any_request(self):
        out = self.tmp / "out.png"
        out.write_bytes(b"x")
        with mock.patch.object(arkgen.urllib.request, "urlopen", side_effect=AssertionError("must not call")):
            code, stdout = self._run([
                "generate", "--input", str(self.src), "--out", str(out), "--subject", "scarf",
            ])
        self.assertEqual(code, 2)
        self.assertIn("--overwrite", json.loads(stdout)["error"])

    def test_transparent_requires_png(self):
        code, stdout = self._run([
            "generate", "--input", str(self.src), "--out", str(self.tmp / "o.jpg"),
            "--subject", "scarf", "--background", "transparent", "--output-format", "jpeg",
        ])
        self.assertEqual(code, 2)
        self.assertIn("output_format=png", json.loads(stdout)["error"])

    def test_batch_writes_one_output_per_input_and_bundle_sends_list(self):
        second = self.tmp / "second.jpg"
        second.write_bytes(self.src2.read_bytes())
        sent = []

        def fake_urlopen(req, timeout=None):
            sent.append(json.loads(req.data.decode("utf-8")))
            doc = successful_doc(1024, 1024) if sent[-1]["size"] == "1024x1024" else successful_doc()
            if isinstance(sent[-1]["image"], list):
                doc["usage"]["input_images"] = len(sent[-1]["image"])
            return FakeHTTPResponse(json.dumps(doc).encode("utf-8"))

        with mock.patch.dict(os.environ, {"ARK_API_KEY": "k"}, clear=False), \
                mock.patch.object(arkgen.urllib.request, "urlopen", side_effect=fake_urlopen):
            outdir = self.tmp / "batch"
            code, stdout = self._authorized([
                "generate", "--input", str(self.src), str(second), "--out-dir", str(outdir),
                "--subject", "scarf", "--size", "1024x1024",
            ])
            self.assertEqual(code, 0, stdout)
            self.assertEqual(len(sent), 2)
            self.assertTrue((outdir / "orig_gen.png").is_file())
            self.assertTrue((outdir / "second_gen.png").is_file())
            self.assertIsInstance(sent[0]["image"], str)

            sent.clear()
            code2, stdout2 = self._authorized([
                "generate", "--input", str(self.src), str(second),
                "--bundle", "--out", str(self.tmp / "fused.png"), "--subject", "scarf", "--allow-repeat",
            ])
            self.assertEqual(code2, 0, stdout2)
            self.assertEqual(len(sent), 1)
            self.assertIsInstance(sent[0]["image"], list)
            self.assertEqual(len(sent[0]["image"]), 2)
            self.assertTrue(sent[0]["image"][0].startswith("data:image/jpeg;base64,"))

    def test_missing_key_is_clear_error(self):
        with mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch.object(arkgen, "key_candidates", return_value=[]):
            code, stdout = self._run([
                "generate", "--input", str(self.src), "--out", str(self.tmp / "o.png"),
                "--subject", "scarf",
            ])
        self.assertEqual(code, 2)
        self.assertIn("ARK_API_KEY", json.loads(stdout)["error"])

    def test_estimate_cli(self):
        code, stdout = self._run(["estimate", "--size", "1600x1600", "--batches", "100"])
        self.assertEqual(code, 0)
        doc = json.loads(stdout)
        self.assertEqual(doc["per_batch"]["total_cny"], 12.0)

    def test_models_cli_lists_recommended_default(self):
        code, stdout = self._run(["models"])
        self.assertEqual(code, 0)
        doc = json.loads(stdout)
        self.assertEqual(doc["default_model"], "doubao-seedream-5-0-flash-260915")


class FlattenAndIslands(unittest.TestCase):
    def test_flatten_transparent_png_to_white(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            img = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
            for x in range(6, 10):
                for y in range(6, 10):
                    img.putpixel((x, y), (200, 30, 30, 255))
            src = tmp / "t.png"
            img.save(src)
            dst = tmp / "t_white.png"
            arkgen.flatten_on_white(src.read_bytes(), str(dst))
            out = Image.open(dst).convert("RGB")
            self.assertEqual(out.getpixel((0, 0)), (255, 255, 255))
            self.assertEqual(out.getpixel((7, 7)), (200, 30, 30))
            self.assertEqual(out.mode, "RGB")

    def test_finalize_reports_isolated_islands(self):
        import subprocess
        from PIL import Image, ImageDraw
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            img = Image.new("RGB", (600, 600), (255, 255, 255))
            draw = ImageDraw.Draw(img)
            draw.rectangle((150, 150, 450, 450), fill=(40, 40, 60))
            draw.rectangle((20, 540, 40, 560), fill=(40, 40, 60))  # stray fragment
            clean = Image.new("RGB", (600, 600), (255, 255, 255))
            ImageDraw.Draw(clean).rectangle((150, 150, 450, 450), fill=(40, 40, 60))
            docs = {}
            for name, im, expect in (("dirty", img, 1), ("clean", clean, 0)):
                src = tmp / f"{name}.png"
                im.save(src)
                p = subprocess.run(
                    [sys.executable, "-B", str(SCRIPTS / "finalize.py"), "--input", str(src),
                     "--out-dir", str(tmp / name), "--sizes", "512"],
                    capture_output=True, text=True, timeout=120,
                )
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                doc = json.loads(p.stdout)
                docs[name] = doc
                self.assertEqual(doc["isolated_islands"]["count"], expect, name)
            self.assertIn("对照原图", docs["dirty"]["review_note"])
            self.assertIsNone(docs["clean"]["review_note"])


class PlanAndGuards(OfflineCLI):
    def _writer(self):
        sent = []

        def fake_urlopen(req, timeout=None):
            sent.append(json.loads(req.data.decode("utf-8")))
            return FakeHTTPResponse(json.dumps(successful_doc()).encode("utf-8"))

        return sent, fake_urlopen

    def test_plan_jsonl_writes_per_row_prompts_and_meta_md5(self):
        plan = self.tmp / "plan.jsonl"
        rows = [
            {"input": "orig.jpg", "subject": "plaid wool scarf", "remove": "paper tag; floor",
             "fringe": "fringe", "out": "gen/A.png"},
            {"input": "orig2.jpg", "prompt": "Custom full prompt for beanie.", "out": "gen/B.png"},
        ]
        plan.write_text("\n".join(json.dumps(r) for r in rows) + "\n", "utf8")
        sent, fake = self._writer()
        meta = self.tmp / "meta.jsonl"
        with mock.patch.dict(os.environ, {"ARK_API_KEY": "k"}, clear=False), \
                mock.patch.object(arkgen.urllib.request, "urlopen", side_effect=fake):
            code, out = self._authorized(["generate", "--plan", str(plan), "--meta", str(meta)])
        self.assertEqual(code, 0, out)
        self.assertEqual(len(sent), 2)
        prompts = [p["prompt"] for p in sent]
        self.assertTrue(any("plaid wool scarf" in p and "paper tag; floor" in p for p in prompts))
        self.assertTrue(any(p.startswith("Custom full prompt for beanie.") and "text-free emblems" in p for p in prompts))
        for prompt in prompts:
            self.assertIn("Remove sewn labels", prompt)
            self.assertIn("metal nameplates", prompt)
        self.assertTrue((self.tmp / "gen/A.png").is_file())
        self.assertTrue((self.tmp / "gen/B.png").is_file())
        rows_out = [json.loads(line) for line in meta.read_text("utf8").splitlines()]
        self.assertEqual(len(rows_out), 2)
        self.assertTrue(all(len(r["input_md5"]) == 1 for r in rows_out))
        self.assertTrue(all(len(r["prompt_sha1"]) == 40 for r in rows_out))
        self.assertEqual(rows_out[0]["cost_estimate_cny"]["total_cny"], 0.12)

    def test_plan_csv_uses_default_out_dir(self):
        csv_text = (
            "input,subject,remove,fringe,out\n"
            "orig.jpg,navy cap,price tag; table,none,\n"
            "orig2.jpg,wool beanie,,,gen2/x.png\n"
        )
        plan = self.tmp / "plan.csv"
        plan.write_text(csv_text, "utf8")
        sent, fake = self._writer()
        with mock.patch.dict(os.environ, {"ARK_API_KEY": "k"}, clear=False), \
                mock.patch.object(arkgen.urllib.request, "urlopen", side_effect=fake):
            code, out = self._authorized(["generate", "--plan", str(plan), "--out-dir", str(self.tmp / "gen")])
        self.assertEqual(code, 0, out)
        self.assertEqual(len(sent), 2)
        self.assertTrue((self.tmp / "gen/orig_gen.png").is_file())
        self.assertTrue((self.tmp / "gen2/x.png").is_file())
        cap_prompt = next(p["prompt"] for p in sent if "navy cap" in p["prompt"])
        self.assertNotIn("silhouette, corners", cap_prompt)
        beanie_prompt = next(p["prompt"] for p in sent if "wool beanie" in p["prompt"])
        self.assertNotIn("fringe", beanie_prompt)

    def test_bad_plan_row_fails_before_any_request(self):
        plan = self.tmp / "bad.jsonl"
        plan.write_text(
            json.dumps({"input": "missing.jpg", "subject": "cap"}) + "\n"
            + json.dumps({"input": "orig.jpg", "subject": "cap"}) + "\n", "utf8",
        )
        with mock.patch.object(arkgen.urllib.request, "urlopen", side_effect=AssertionError("no network")):
            code, out = self._run(["generate", "--plan", str(plan), "--out-dir", str(self.tmp / "g")])
        self.assertEqual(code, 2)
        self.assertIn("找不到输入图", json.loads(out)["error"])

    def test_skip_existing_rejects_unverified_outputs_without_network(self):
        pre = self.tmp / "gen" / "orig_gen.png"
        pre.parent.mkdir(parents=True)
        pre.write_bytes(b"already")
        with mock.patch.object(arkgen.urllib.request, "urlopen", side_effect=AssertionError("no network")):
            code, out = self._run(["generate", "--input", str(self.src), "--out-dir", str(self.tmp / "gen"),
                                   "--subject", "scarf", "--skip-existing"])
        self.assertEqual(code, 2, out)
        self.assertIn("--skip-existing", json.loads(out)["error"])
        self.assertEqual(pre.read_bytes(), b"already")

    def test_budget_cap_blocks_before_network_and_mentions_flag(self):
        inputs = []
        for i in range(10):
            p = self.tmp / f"in{i}.jpg"
            p.write_bytes(image_bytes(50, 50, "JPEG", (i * 20, 20, 10)))
            inputs.append(str(p))
        with mock.patch.object(arkgen.urllib.request, "urlopen", side_effect=AssertionError("no network")):
            code, out = self._run(["generate", "--input", *inputs, "--out-dir", str(self.tmp / "gencap"),
                                   "--subject", "scarf", "--max-cost-cny", "1.0"])
        self.assertEqual(code, 2)
        err = json.loads(out)["error"]
        self.assertIn("超过上限", err)
        self.assertIn("--max-cost-cny", err)
        self.assertFalse((self.tmp / "gencap").exists())
        # dry-run is never blocked; it reports the budget overrun instead
        with mock.patch.object(arkgen.urllib.request, "urlopen", side_effect=AssertionError("no network")):
            code, out = self._run(["generate", "--input", *inputs, "--out-dir", str(self.tmp / "gencap"),
                                   "--subject", "scarf", "--max-cost-cny", "1.0", "--dry-run"])
        self.assertEqual(code, 0, out)
        doc = json.loads(out)
        self.assertFalse(doc["within_budget"])
        self.assertEqual(doc["estimate"]["total_cny"], 1.2)
        self.assertIn("budget_note", doc)
        self.assertNotIn("requests", doc)
        self.assertIsNone(arkgen.cmd_models(None)["default_max_cost_cny"])

    def test_meta_reuse_copies_old_result_for_free_and_allow_repeat_regen(self):
        plan = self.tmp / "plan.jsonl"
        plan.write_text(json.dumps({"input": "orig.jpg", "subject": "navy cap", "out": "gen1/cap.png"}) + "\n", "utf8")
        meta = self.tmp / "meta.jsonl"
        sent, fake = self._writer()
        with mock.patch.dict(os.environ, {"ARK_API_KEY": "k"}, clear=False), \
                mock.patch.object(arkgen.urllib.request, "urlopen", side_effect=fake):
            code, out = self._authorized(["generate", "--plan", str(plan), "--meta", str(meta)])
            self.assertEqual(code, 0, out)
            self.assertEqual(len(sent), 1)
            plan2 = self.tmp / "plan2.jsonl"
            plan2.write_text(json.dumps({"input": "orig.jpg", "subject": "navy cap", "out": "gen2/cap.png"}) + "\n", "utf8")
            with mock.patch.object(arkgen.urllib.request, "urlopen", side_effect=AssertionError("must reuse")):
                code, out = self._run(["generate", "--plan", str(plan2), "--meta", str(meta)])
            self.assertEqual(code, 0, out)
            doc = json.loads(out)
            self.assertEqual(doc["reused"], 1)
            self.assertEqual(doc["requests"], 0)
            self.assertEqual(doc["cost_estimate_cny"], 0.0)
            self.assertEqual((self.tmp / "gen1/cap.png").read_bytes(), (self.tmp / "gen2/cap.png").read_bytes())
            with mock.patch.object(arkgen.urllib.request, "urlopen", side_effect=fake):
                code, out = self._authorized(["generate", "--plan", str(plan2), "--meta", str(meta),
                                       "--allow-repeat", "--overwrite"])
            self.assertEqual(code, 0, out)
            self.assertEqual(len(sent), 2)

    def test_invalid_response_image_is_rejected_without_writing(self):
        bad_doc = {"data": [{"b64_json": base64.b64encode(b"<html>oops</html>").decode(),
                             "size": "1600x1600"}], "usage": {}}
        with mock.patch.dict(os.environ, {"ARK_API_KEY": "k"}, clear=False), \
                mock.patch.object(arkgen.urllib.request, "urlopen",
                                  side_effect=lambda req, timeout=None: FakeHTTPResponse(json.dumps(bad_doc).encode("utf-8"))):
            code, out = self._authorized(["generate", "--input", str(self.src), "--out", str(self.tmp / "bad.png"),
                                   "--subject", "cap"])
        self.assertEqual(code, 2)
        self.assertIn("PNG/JPEG", out)
        self.assertFalse((self.tmp / "bad.png").exists())

    def test_large_batch_is_compact_and_dedupes_identical_rows(self):
        plan = self.tmp / "big.jsonl"
        rows = [{"input": "orig.jpg", "subject": "cap", "out": f"gen/c{i}.png"} for i in range(6)]
        plan.write_text("\n".join(json.dumps(r) for r in rows) + "\n", "utf8")
        sent, fake = self._writer()
        with mock.patch.dict(os.environ, {"ARK_API_KEY": "k"}, clear=False), \
                mock.patch.object(arkgen.urllib.request, "urlopen", side_effect=fake):
            code, out = self._authorized(["generate", "--plan", str(plan), "--meta", str(self.tmp / "m.jsonl")])
        self.assertEqual(code, 0, out)
        doc = json.loads(out)
        self.assertEqual(doc["planned"], 6)
        self.assertEqual(doc["requests"], 1)
        self.assertEqual(doc["succeeded"], 1)
        self.assertEqual(doc["reused"], 5)
        self.assertEqual(doc["cost_estimate_cny"], 0.12)
        self.assertEqual(len(sent), 1)
        self.assertNotIn("records", doc)
        self.assertNotIn("images", doc)
        for i in range(6):
            self.assertTrue((self.tmp / f"gen/c{i}.png").is_file())

    def test_skip_existing_and_overwrite_are_mutually_exclusive(self):
        out = self.tmp / "x.png"
        code, stdout = self._run(["generate", "--input", str(self.src), "--out", str(out),
                                  "--subject", "cap", "--skip-existing", "--overwrite"])
        self.assertEqual(code, 2)
        self.assertIn("不能同时使用", json.loads(stdout)["error"])


if __name__ == "__main__":
    unittest.main()
