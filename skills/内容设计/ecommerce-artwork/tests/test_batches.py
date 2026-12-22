"""Offline multi-step checks. Photos and paid responses are synthetic."""
import base64
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import Image

import test_workflow as fx
from test_workflow import arkgen, pictures


class Batch(unittest.TestCase):
    setUp = fx.Workflow.setUp
    image = fx.Workflow.image
    cli = fx.Workflow.cli
    cmd = fx.Workflow.cmd

    def prepare(self, count, groups=None, *, white=False):
        self.inputs = [self.image("%02d.png" % (i + 1), background="white" if white else "#dca",
                                  color=(50 + i, 50, 80)) for i in range(count)]
        scan = self.cli("inspect", "--folder", self.raw)
        self.brief = self.root / "reviewed.json"
        self.draft = json.loads(Path(scan["brief_template"]).read_bytes())
        self.common = ["--folder", self.raw, "--out", self.out, "--sizes", "256", "--brief", self.brief]
        self.saved = groups or [self.group(list(range(1, count + 1)))]
        self.write(self.saved)
        return scan

    def group(self, ids, name="一条格纹围巾", props=None, tags=None):
        return {"ids": ids, "subject": name, "keep": "格纹和流苏", "remove": props if props is not None else
                ["左侧黑色手提包及其金扣", "沙发"], "tags": tags or [], "sample": ids[-1]}

    def write(self, groups):
        self.brief.write_text(json.dumps(dict(self.draft, groups=groups)), "utf8")

    def respond(self, request, timeout=None):
        body = json.loads(request.data)
        image = Image.open(io.BytesIO(base64.b64decode(body["image"].split(",", 1)[1])))
        color = image.getpixel((image.width // 2, image.height // 3))
        output = pictures.image_bytes(fx.synthetic(color=color, background="white", width=1600))
        doc = fx.successful_doc(model=body["model"])
        doc["data"][0].update(b64_json=base64.b64encode(output).decode(), background="opaque")
        return fx.FakeHTTPResponse(json.dumps(doc).encode())

    def mock(self):
        return patch.object(arkgen.urllib.request, "urlopen", side_effect=self.respond)

    def choices(self, stage, *, reject=(), pending=()):
        data = json.loads(Path(stage["review"]["template"]).read_bytes())
        for row in data["items"]:
            if row["id"] in reject:
                row.update(status="reject", reason="左侧黑包连金扣有残留")
            elif row["id"] not in pending:
                row["status"] = "pass"
        dest = self.root / ("review-" + data["id"] + ".json")
        dest.write_text(json.dumps(data), "utf8")
        return dest

    def proceed(self, stage, *, expected=0, **kwargs):
        return self.cli("advance", "--batch", stage["batch"], "--decisions",
                        self.choices(stage, **kwargs), expected=expected)

    def test_unreviewed_folder_alias_and_raw_plan_cannot_send_47_images(self):
        self.prepare(47)
        with self.mock() as post:
            for name in ["美化", "抠图", "cutout"]:
                blocked = self.cli(name, "--direct", "--folder", self.raw, expected=2)
                self.assertEqual(blocked["status"], "needs_review")
                self.assertFalse(blocked["network"])
                self.assertTrue(Path(blocked["brief_template"]).is_file())
            no_quote = self.cli("quote", "--folder", self.raw, expected=2)
            self.assertEqual(no_quote["status"], "needs_review")
            self.assertNotIn("expect", no_quote)
            params = ["--input", *self.inputs, "--out-dir", self.root / "test", "--subject", "one scarf"]
            raw = self.cli("refine", *params, "--dry-run")
            self.assertEqual(raw["estimate"]["total_cny"], 5.64)
            self.assertIsNone(raw["expect"])
            self.cli("refine", *params, "--direct", expected=2)
            self.cli("ark", "generate", *params, "--direct", expected=2)
            self.cli("cutout", "--direct", *self.common, "--max-cost-cny", "5.63", expected=2)
            self.assertFalse(self.out.exists())
            post.assert_not_called()
            r = self.cli("cutout", "--direct", *self.common, "--max-cost-cny", "5.64")
            self.assertEqual((r["status"], r["source_ids"], r["requests"]), ("batch_review", [47], 1))
            self.assertEqual(len(r["not_started_ids"]), 46)
            self.assertFalse(r["delivery_ready"])
            self.assertFalse(self.out.exists())
            self.assertIn("左侧黑色手提包及其金扣", json.loads(post.call_args.args[0].data)["prompt"])
            paused = self.proceed(r, reject=[1], expected=2)
            self.assertEqual(paused["status"], "batch_paused")
            self.assertEqual(paused["review"]["rejected_ids"], [1])
            self.proceed(r, expected=2)
            self.cli("audit", "--out", r["out"], "--reviewed", expected=2)
            read = self.cli("batch-status", "--batch", r["batch"])
            self.assertFalse(read["network"])
            self.assertEqual((read["review"]["rejected_ids"], len(read["not_started_ids"])), ([1], 46))
            # Changing the pilot cannot demote the rejected result to a later wave.
            self.write([dict(self.saved[0], sample=1)])
            blocked = self.cli("cutout", "--direct", *self.common, expected=2)
            self.assertIn("退回", blocked["error"])
            post.assert_called_once()

    def test_group_boundaries_and_final_delivery(self):
        self.prepare(5, [self.group([1, 2, 3]), self.group([4, 5], props=["左边白色外套", "手表"])])
        with self.mock() as post:
            sample = self.cli("美化", "--direct", *self.common)
            self.assertEqual((post.call_count, sample["source_ids"]), (1, [3]))
            paused = self.proceed(sample, pending=[1], expected=2)
            self.assertEqual(paused["review"]["pending_ids"], [1])
            post.assert_called_once()
            pilot_file = self.choices(sample)
            wave = self.proceed(sample)
            self.assertEqual((post.call_count, wave["source_ids"]), (3, [1, 2]))
            self.cli("advance", "--batch", sample["batch"], "--decisions", pilot_file, expected=2)
            self.assertEqual(post.call_count, 3)
            second = self.proceed(wave)
            self.assertEqual((post.call_count, second["source_ids"], second["pilot"]), (4, [5], True))
            req = json.loads(post.call_args.args[0].data)
            self.assertIn("左边白色外套、手表", req["prompt"])
            self.assertNotIn("左侧黑色手提包", req["prompt"])
            last = self.proceed(second)
            done = self.proceed(last)
            self.assertTrue(done["delivery_ready"], done)
            self.assertEqual(done["cumulative_estimate_cny"], .60)
            self.assertEqual(sorted(p.name for p in (self.out / "white/256").iterdir()),
                             [p.with_suffix(".jpg").name for p in self.inputs])
            self.assertTrue(self.cli("audit", "--out", self.out, "--reviewed",
                                     "--pack", self.root / "verified.zip")["zip_checked"])
            self.proceed(last, expected=2)
            self.assertEqual(post.call_count, 5)

    def test_no_missing_duplicate_or_unchecked_sources(self):
        self.prepare(3)
        with self.mock() as post:
            for groups in ([self.group([1, 2])], [self.group([1, 2, 3]), self.group([3])],
                           [self.group([1, 2, 4])], [self.group([True, 2, 3])],
                           [dict(self.saved[0], subject="商品")], [self.group([1, 2, 3], props=["杂物"])],
                           [dict(self.saved[0], sample=4)], [dict(self.saved[0], tags=None)],
                           [dict(self.saved[0], remove=None)], [dict(self.saved[0], remove=["无字缝标"])],
                           [dict(self.saved[0], tags=["右下角金属牌"])]):
                self.write(groups)
                self.cli("cutout", "--direct", *self.common, expected=2)
            self.write(self.saved)
            self.inputs[1].write_bytes(self.inputs[2].read_bytes())
            self.cli("cutout", "--direct", *self.common, expected=2)
            post.assert_not_called()

    def test_paid_label_in_white_frame_needs_actual_detail(self):
        self.prepare(2, [dict(self.group([1, 2], props=[], tags=["左侧空白米色缝标", "右下金色金属铭牌"]), zones="left,bottom-right")],
                     white=True)
        with self.mock() as post:
            r = self.cli("cutout", "--direct", *self.common)
            self.assertTrue(r["review"]["pending"][0]["tag_check"])
            prompt = json.loads(post.call_args.args[0].data)["prompt"]
            self.assertIn("左侧空白米色缝标、右下金色金属铭牌", prompt)
            self.proceed(r, expected=2)
            post.assert_called_once()
            self.cli("detail", "--out", r["out"], "--id", 1, "--box", "32,50,30,30",
                     "--source-box", "32,100,30,30")
            self.proceed(r, expected=2)
            post.assert_called_once()
            self.cli("detail", "--out", r["out"], "--id", 1, "--box", "199,188,27,31",
                     "--source-box", "177,185,30,30")
            wave = self.proceed(r)
            self.assertEqual(wave["stage"], 2)
            self.assertEqual(post.call_count, 2)

    def test_staging_binds_quote_budget_and_account(self):
        self.prepare(3)
        with self.mock() as post:
            q = self.cli("quote", *self.common)
            self.assertEqual(q["estimated_cost_cny"], .36)
            post.assert_not_called()
            send = ["cutout", "--confirmed", "--expect", q["expect"], "--max-cost-cny", ".36"]
            self.write([dict(self.saved[0], sample=1)])
            self.cli(*send, *self.common, expected=2)
            post.assert_not_called()
            self.write(self.saved)
            r = self.cli(*send, *self.common)
            self.assertEqual(r["new_cost_cny"], .12)
            with patch.dict(os.environ, {"ARK_API_KEY": "another-fake"}):
                self.proceed(r, expected=2)
            post.assert_called_once()
            self.image("extra.png")
            self.proceed(r, expected=2)
            self.assertFalse(self.out.exists())
            post.assert_called_once()


    def test_old_outputs_are_recovered_and_only_rejected_item_can_be_fixed(self):
        self.prepare(3)
        with self.mock() as post:
            for i, src in enumerate(self.inputs):
                self.cli("cutout", "--input", src, "--subject", "one scarf", "--direct",
                         "--out", self.root / str(i), "--sizes", 256)
            self.assertEqual(post.call_count, 3)
            for cmd in (["cutout", "--direct"], ["quote"]):
                self.cli(*cmd, *self.common, expected=2)
            self.assertEqual(post.call_count, 3)
            saved = self.cli("recover", "--folder", self.raw, "--out", self.out, "--sizes", 256)
            self.assertEqual(saved["recovered"], 3)
            self.assertTrue(all(item["detail_needed"] for item in saved["review"]["pending"]))
            self.cli("review", "--out", self.out, "--decisions", self.choices(saved), expected=2)
            for n in (2, 3):
                self.cli("detail", "--out", self.out, "--id", n, "--box", "50,60,30,30",
                         "--source-box", "60,80,30,30")
            form = self.choices(saved, reject=[1], pending=[2])
            r = self.cli("review", "--out", self.out, "--decisions", form)
            self.assertEqual((r["approved_ids"], r["rejected_ids"], r["pending_ids"]), ([3], [1], [2]))
            self.cli("audit", "--out", self.out, "--reviewed", "--pack", self.root / "bad.zip", expected=2)
            self.assertFalse((self.root / "bad.zip").exists())
            fixed = self.root / "repair"
            auth = ["cutout", "--direct", "--repair-from", self.out, "--sizes", 256]
            self.cli(*auth, *self.common, expected=2)
            for src in self.inputs[1:]:
                self.cli(*auth, "--input", src, "--out", fixed, expected=2)
            self.assertEqual(post.call_count, 3)
            again = self.root / "again"
            self.cli("cutout", "--direct", "--subject", "one scarf", "--input", self.inputs[0],
                     "--out", again, "--sizes", 256)
            self.assertEqual(self.cli("audit", "--out", again, "--reviewed", expected=2)["rejected_ids"], [1])
            self.assertEqual(post.call_count, 3)
            post.side_effect = fx.Workflow.respond.__get__(self)
            fix = self.cli(*auth, "--input", self.inputs[0], "--out", fixed)
            self.assertIn("左侧黑包连金扣有残留", json.loads(post.call_args.args[0].data)["prompt"])
            self.assertEqual(fix["new_cost_cny"], .12)
            self.assertEqual(post.call_count, 4)
            self.cli(*auth, "--input", self.inputs[0], "--out", self.root / "duplicate",
                     "--remove", "different fix", expected=2)
            self.assertEqual(post.call_count, 4)
            self.cli("detail", "--out", fixed, "--id", 1, "--source-box", "50,60,30,30", "--box", "70,80,26,26")
            repair = self.cli("review", "--out", fixed)
            self.cli("review", "--out", fixed, "--decisions", self.choices({"review": repair}))
            combined = self.root / "final"
            merge = ["combine", "--folder", self.raw, "--out", combined, "--from", self.out, fixed]
            self.assertEqual(self.cli(*merge, expected=2)["missing"], [self.inputs[1].name])
            self.cli("review", "--out", self.out, "--decisions", self.choices({"review": r}))
            self.cli(*merge)
            self.assertTrue(self.cli("audit", "--out", combined, "--reviewed")["delivery_ready"])
            self.assertEqual((self.out / "white/256/03.jpg").read_bytes(),
                             (combined / "white/256/03.jpg").read_bytes())
            self.assertEqual(post.call_count, 4)

    def test_no_bypass_by_renaming_prompt_or_replacing_a_pending_photo(self):
        self.prepare(2)
        with self.mock() as post:
            post.side_effect = TimeoutError()
            self.cli("quick", "--direct", "--input", self.inputs[0], "--out", self.out, expected=2)
            renamed = self.root / "renamed.png"
            renamed.write_bytes(self.inputs[0].read_bytes())
            for cmd in (["quick", "--direct"], ["quote"], ["cutout", "--direct"]):
                failed = self.cli(*cmd, "--input", renamed, "--subject", "格纹围巾",
                                  "--remove", "左边黑包", "--out", self.root / "other", expected=2)
                self.assertIn("待核", failed["error"])
            r = self.cli("recover", "--input", renamed, "--out", self.root / "found", expected=2)
            self.assertTrue(r["needs_selection"][0]["pending"])
            post.assert_called_once()

    def test_sample_invalidation_blocks_later_waves(self):
        self.prepare(4)
        with self.mock() as post:
            first = self.cli("cutout", "--direct", *self.common, "--workers", 1)
            stage = self.proceed(first)
            self.assertEqual(post.call_count, 2)
            self.cli("review", "--out", first["out"], "--decisions", self.choices(first, reject=[1]))
            self.proceed(stage, expected=2)
            self.assertEqual(post.call_count, 2)

    def test_changed_plan_or_original_stops_the_remaining_jobs(self):
        self.prepare(2)
        with self.mock() as post:
            stage = self.cli("cutout", "--direct", *self.common)
            original = self.inputs[0].read_bytes()
            self.inputs[0].write_bytes(self.inputs[1].read_bytes())
            self.proceed(stage, expected=2)
            self.inputs[0].write_bytes(original)
            plan = next(self.app.glob("workspace/requests/*/plan.jsonl"))
            plan.write_bytes(plan.read_bytes() + b"\n")
            self.proceed(stage, expected=2)
            post.assert_called_once()

    def test_timeout_stops_batch_and_keeps_prior_results(self):
        self.prepare(3)
        with self.mock() as post:
            stage = self.cli("cutout", "--direct", *self.common, "--workers", 1)
            post.side_effect = TimeoutError()
            failed = self.proceed(stage, expected=2)
            self.assertIsNone(failed["new_cost_cny"])
            self.assertIsNone(failed["cumulative_estimate_cny"])
            self.assertEqual((failed["pending"], failed["not_started_ids"]), (1, [2]))
            read = self.cli("batch-status", "--batch", failed["batch"])
            self.assertFalse(read["network"])
            self.assertEqual(read["state"], "stopped")
            self.assertIsNone(read["cumulative_estimate_cny"])
            self.proceed(stage, expected=2)
            r = self.cli("recover", "--folder", self.raw, "--out", self.root / "recovery",
                         "--sizes", 256, expected=2)
            self.assertEqual(r["recovered"], 1)
            self.assertEqual(len(r["needs_selection"]), 2)
            self.assertEqual(post.call_count, 2)


    def test_existing_47_white_photos_are_not_47_failed_jobs(self):
        # All names, statuses and images are synthetic. A partly reviewed set
        # must neither be sold as final nor treated as a list to regenerate.
        self.prepare(47, white=True)
        with self.mock() as post:
            result = self.cli("local", "--folder", self.raw, "--out", self.out, "--sizes", 256)
            self.assertTrue(result["results"]["per_item_review"])
            self.cli("audit", "--out", self.out, "--reviewed", expected=2)
            previous = self.cli("review", "--out", self.out)
            form = self.choices({"review": previous}, reject=range(1, 27), pending=range(27, 47))
            doc = json.loads(form.read_bytes())
            failures = ["右侧手表残留", "上方白色外套残留", "靠背沙发残留", "金色金属标牌残留", "左侧无字布标"]
            for entry, reason in zip(doc["items"], failures):
                entry["reason"] = reason
            form.write_text(json.dumps(doc), "utf8")
            checked = self.cli("review", "--out", self.out, "--decisions", form)
            self.assertEqual(checked["approved_ids"], [47])
            self.assertEqual(checked["rejected_ids"], list(range(1, 27)))
            self.assertEqual(checked["pending_ids"], list(range(27, 47)))
            self.assertEqual([i["reason"] for i in checked["rejected"][:5]], failures)
            self.cli("audit", "--out", self.out, "--reviewed", "--pack", self.root / "bad.zip", expected=2)
            self.assertFalse((self.root / "bad.zip").exists())
            params = ["--folder", self.raw, "--out", self.root / "all", "--brief", self.brief,
                      "--repair-from", self.out, "--sizes", "256"]
            for command in (["cutout", "--direct"], ["quote"]):
                blocked = self.cli(*command, *params, expected=2)
                self.assertIn("不可整批重做", blocked["error"])
            post.assert_not_called()

    def test_missing_ledger_and_edited_brief_are_safe(self):
        scan = self.prepare(3)
        draft = Path(scan["brief_template"])
        draft.write_bytes(self.brief.read_bytes())
        again = self.cli("inspect", "--folder", self.raw)
        self.assertNotEqual(Path(again["brief_template"]), draft)
        self.assertEqual(draft.read_bytes(), self.brief.read_bytes())
        self.brief.write_text('{"groups": [],' + draft.read_text("utf8")[1:], "utf8")
        with self.mock() as post:
            self.cli("cutout", "--direct", *self.common, expected=2)
            no_db = self.cli("recover", "--folder", self.raw, "--out", self.out, expected=2)
            self.assertFalse(no_db["network"])
            self.assertEqual((no_db["recovered"], len(no_db["needs_selection"])), (0, 3))
            self.assertFalse(self.out.exists())
            post.assert_not_called()

    def test_identical_paid_repair_cannot_be_charged_again(self):
        self.prepare(2)
        with self.mock() as post:
            ticket = ["--input", self.inputs[0], "--subject", "scarf", "--sizes", 256]
            self.cli("cutout", "--direct", *ticket, "--out", self.out)
            reviewed = self.cli("review", "--out", self.out)
            self.cli("review", "--out", self.out, "--decisions", self.choices({"review": reviewed}, reject=[1]))
            first = self.root / "first"
            params = ["cutout", "--direct", "--repair-from", self.out, *ticket]
            self.cli(*params, "--out", first)
            self.assertEqual(self.cli("review", "--out", first)["rejected_ids"], [1])
            self.cli(*params, "--remove", "changed intent", "--out", self.root / "other", expected=2)
            self.assertEqual(post.call_count, 2)

    def test_explicit_single_tag_needs_a_zoom_but_never_a_second_post(self):
        raw = self.image("scarf.png", background="white")
        with self.mock() as post:
            q = self.cli("quick", "--direct", "--input", raw, "--out", self.out, "--subject", "一条围巾",
                         "--issue", "tag", "--remove", "左侧伸出的米色布标")
            self.assertEqual(q["detail_required"], 1)
            self.assertTrue(Path(q["comparison"]).is_file())
            self.cli("audit", "--out", self.out, "--reviewed", expected=2)
            self.cli("detail", "--out", self.out, "--id", 1, "--source-box", "45,80,30,30",
                     "--box", "165,480,110,100")
            self.assertTrue(self.cli("audit", "--out", self.out, "--reviewed")["delivery_ready"])
            post.assert_called_once()

    def test_imported_photo_is_not_a_fresh_paid_order(self):
        original = self.image("围巾.png", background="#dca")
        other = self.image("已生成.png", background="white")
        with self.mock() as post:
            self.cli("local", "--input", original, "--candidate", other, "--out", self.out, "--sizes", 256)
            new = self.root / "same-raw.png"
            new.write_bytes(original.read_bytes())
            for flags in (["quick", "--direct"], ["cutout", "--direct"], ["quote"]):
                err = self.cli(*flags, "--input", new, "--out", self.root / "new",
                               "--subject", "围巾", "--issue", "tag", expected=2)
                self.assertIn("本地候选", err["error"])
            saved = self.cli("review", "--out", self.out)
            form = self.choices({"review": saved}, reject=[1])
            self.cli("review", "--out", self.out, "--decisions", form)
            post.assert_not_called()
            self.cli("cutout", "--direct", "--input", original, "--repair-from", self.out, "--out",
                     self.root / "repair", "--sizes", 256)
            post.assert_called_once()

    def test_default_shipping_is_one_actual_1088_jpeg_per_position(self):
        from PIL.JpegImagePlugin import get_sampling
        import zipfile
        self.prepare(3)
        with self.mock() as post:
            sample = self.cli("抠图", "--direct", "--folder", self.raw, "--brief", self.brief,
                              "--out", self.out)
            max_white = Path(sample["review"]["pending"][0]["max_white"])
            self.assertEqual(max_white.suffix, ".jpg")
            self.assertEqual(sample["results"]["sizes"], [1088])
            self.assertEqual(sample["results"]["white_format"], "jpg")
            first_bytes = max_white.read_bytes()
            group = self.proceed(sample)
            done = self.proceed(group)
            self.assertTrue(done["delivery_ready"])
            self.assertEqual(done["delivery_dirs"], [str(self.out / "white/1088")])
            self.assertEqual(done["delivery_count"], 3)
            self.assertNotIn("delivery_dirs", sample)
            self.assertNotIn("delivery_dirs", group)
            self.assertEqual(post.call_count, 3)
            self.assertEqual({json.loads(c.args[0].data)["size"] for c in post.call_args_list}, {"1600x1600"})
            self.assertEqual((self.out / "white/1088/03.jpg").read_bytes(), first_bytes)
            pack = self.root / "deliver.zip"
            result = self.cli("audit", "--out", self.out, "--reviewed", "--pack", pack)
            self.assertEqual((result["packed_files"], result["white_format"], result["sizes"]), (3, "jpg", [1088]))
            self.assertFalse((self.out / "alpha").exists())
            self.assertFalse((self.out / "white/1600").exists())
            with zipfile.ZipFile(pack) as z:
                self.assertEqual(sorted(z.namelist()), ["white/1088/%02d.jpg" % i for i in (1, 2, 3)])
                for path in z.namelist():
                    data = z.read(path)
                    self.assertEqual(data, (self.out / path).read_bytes())
                    with Image.open(io.BytesIO(data)) as photo:
                        self.assertEqual((photo.format, photo.mode, photo.size), ("JPEG", "RGB", (1088, 1088)))
                        self.assertEqual(get_sampling(photo), 0)  # 4:4:4
                        self.assertEqual([photo.getpixel(p) for p in ((0, 0), (1087, 0), (0, 1087), (1087, 1087))],
                                         [(255, 255, 255)] * 4)
            self.assertEqual(post.call_count, 3)

    def test_changing_delivery_format_keeps_the_provider_master_and_no_new_post(self):
        raw = self.image("围巾.png", background="tan")
        with self.mock() as post:
            old = self.cli("cutout", "--direct", "--input", raw, "--sizes", "1088,1600",
                           "--format", "png", "--out", self.out)
            self.assertEqual(old["requests"], 1)
            self.assertTrue((self.out / "white/1600/围巾.png").is_file())
            restored = self.cli("recover", "--input", raw, "--out", self.root / "restored")
            white = Path(restored["review"]["pending"][0]["max_white"])
            self.assertEqual((white.parent.name, white.suffix), ("1088", ".jpg"))
            self.assertEqual(restored["review"]["pending"][0]["master_sha256"],
                             json.loads(Path(old["results"]["manifest"]).read_bytes())["items"][0]["master_sha256"])
            for i, flags in enumerate(([], ["--jpg"], ["--format", "jpg"], ["--format", "both"])):
                target = self.root / f"new-{i}"
                r = self.cli("cutout", "--direct", "--input", raw, *flags, "--out", target)
                self.assertEqual((r["requests"], r["reused"], r["new_cost_cny"]), (0, 1, 0))
                jpg = target / "white/1088/围巾.jpg"
                self.assertEqual(jpg.read_bytes(), white.read_bytes())
                self.assertEqual((target / "white/1088/围巾.png").exists(), i == 3)
                self.assertEqual(r["results"]["white_format"], "both" if i == 3 else "jpg")
                self.assertEqual(Path(r["results"]["first"]["max_white"]).suffix, ".png" if i == 3 else ".jpg")
            post.assert_called_once()

    def test_jpeg_detail_and_audit_cannot_be_certified_after_replacement(self):
        raw = self.image("光泽杯.png", background="white")
        with self.mock() as post:
            self.cli("quick", "--direct", "--input", raw, "--out", self.out)
            path = self.out / "white" / "1088" / "光泽杯.jpg"
            with Image.open(path) as img:
                checked = img.crop((152, 332, 181, 356)).resize((29 * 6, 24 * 6), Image.Resampling.NEAREST)
            detail = self.cli("detail", "--out", self.out, "--id", 1, "--box", "152,332,29,24",
                              "--source-box", "48,90,29,24")
            with Image.open(detail["comparison"]) as panel:
                self.assertEqual(panel.crop((panel.width - checked.width, 0, *panel.size)).tobytes(),
                                 checked.tobytes())
            self.assertTrue(self.cli("audit", "--out", self.out, "--reviewed")["delivery_ready"])
            path.write_bytes(raw.read_bytes())  # PNG disguised as JPG
            pack = self.root / "changed.zip"
            r = self.cli("audit", "--out", self.out, "--reviewed", "--pack", pack, expected=2)
            self.assertFalse(r["delivery_ready"])
            self.assertFalse(pack.exists())
            self.assertNotIn("delivery_dirs", r)
            self.assertNotIn("files", r)
            post.assert_not_called()

    def test_explicit_transparent_request_keeps_real_png_and_jpeg_white(self):
        original = self.image("透明袋.png")
        result = self.cli("local", "--input", original, "--transparent", "--out", self.out)
        self.assertFalse(result["network"])
        with Image.open(result["results"]["first"]["transparent"]) as alpha:
            self.assertEqual((alpha.format, alpha.mode, alpha.size), ("PNG", "RGBA", (1088, 1088)))
            self.assertEqual(alpha.getextrema()[3], (0, 255))
        with Image.open(result["results"]["first"]["max_white"]) as white:
            self.assertEqual((white.format, white.mode, white.size), ("JPEG", "RGB", (1088, 1088)))
        self.assertFalse(list((self.out / "white").rglob("*.png")))
        ready = self.cli("audit", "--out", self.out, "--reviewed")
        self.assertEqual(ready["delivery_dirs"], [str(self.out / f"{s}/1088") for s in ("white", "alpha")])
        self.assertEqual(ready["files"], [result["results"]["first"][k] for k in ("max_white", "transparent")])
        self.assertEqual(ready["delivery_count"], 2)

    def test_mixed_formats_cannot_be_combined_as_a_uniform_catalogue(self):
        raw = [self.image("A.png"), self.image("B.png", color="#333366")]
        folders = [self.root / "first", self.root / "second"]
        for original, folder, fmt in zip(raw, folders, ("jpg", "both")):
            self.cli("local", "--input", original, "--out", folder, "--format", fmt)
        failed = self.cli("combine", "--folder", self.raw, "--out", self.out, "--from", *folders, expected=2)
        self.assertIn("规格", failed["error"])
        self.assertFalse(self.out.exists())
