"""Exercise the offline delivery API on synthetic inputs only."""

from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import delivery
from pictures import sha


class Delivery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.work = self.root / "private"
        self.raw = self.root / "raw"
        self.out = self.root / "output"
        self.pack = self.root / "customer.zip"

    def image(self, name, color, alpha=False):
        path = self.raw / name
        path.parent.mkdir(parents=True, exist_ok=True)
        im = Image.new("RGBA" if alpha else "RGB", (200, 180), (0, 0, 0, 0) if alpha else "white")
        draw = ImageDraw.Draw(im)
        draw.rectangle((25, 25, 174, 154), color)
        draw.ellipse((54, 61, 89, 97), "#332010")
        draw.rectangle((116, 37, 128, 139), "#445566")
        im.save(path)
        return path

    def row(self, name="A/红鞋.PNG", color="#bd2135", *, candidate=None, kind="refine", model="model-A"):
        src = self.image(name, color)
        candidate = candidate or src
        return {"path": str(src), "sha256": sha(src.read_bytes()), "name": name,
                "kind": kind, "master": str(candidate), "master_sha256": sha(candidate.read_bytes()),
                "standard": "preserve", "model": model, "prompt_sha256": sha(model.encode())}

    def build(self, rows, out=None, sizes=(256,), jpg=False):
        out = out or self.out
        delivery.start(out)
        result = delivery.build(out, rows, self.work, sizes=list(sizes), originals=True, jpg=jpg)
        self.assertTrue(result["complete"], result)
        return delivery.load(out, self.work)[1]

    def zoom(self, box="50,65,25,20", *, index=1, out=None, size=None, scale=6):
        args = Namespace(out=out or self.out, id=index, box=box, source_box=box, zoom=scale, size=size)
        return Path(delivery.detail(args, self.work)["comparison"])

    def index_path(self, out=None):
        out = out or self.out
        _, m = delivery.load(out, self.work)
        key = delivery._detail_key(m["items"][0])
        return self.work / "deliveries" / m["id"] / (key + ".json")

    def combine(self, rows, parts):
        dest = self.root / "combined"
        selections = {}
        for part in parts:
            anchor, manifest = delivery.load(part, self.work)
            for source, item in zip(anchor["sources"], manifest["items"]):
                selections[source["path"]] = part, source, item
        delivery.start(dest)
        delivery.combined(dest, rows, self.work, selections, manifest["sizes"], manifest["jpg"], True, None)
        return dest

    def generated(self, name, color="#bd2135", **options):
        return {**self.row(name, color), "standard": "clean", "full_review": True, **options}

    def decide(self, manifest, *items, out=None):
        path = self.root / "decisions.json"
        path.write_text(json.dumps({"id": manifest["id"], "items": list(items)}))
        return delivery.review(out or self.out, self.work, path)

    def test_paid_batch_needs_an_individual_decision_for_each_unique_source(self):
        rows = [self.generated("A.png", subject="围巾", remove="左侧黑包和金锁扣", keep="格纹和流苏"),
                self.generated("B.png", "#2367ab"), self.generated("C.png", "#8e1290")]
        manifest = self.build(rows, sizes=(256, 320))
        self.assertEqual(delivery.review_status(self.out, self.work, manifest),
                         {1: "pending", 2: "pending", 3: "pending"})
        audit = delivery.audit(self.out, self.work, reviewed=True, pack=self.pack)
        self.assertFalse(audit["delivery_ready"])
        self.assertFalse(self.pack.exists())
        result = delivery.review(self.out, self.work)
        self.assertFalse(result["network"])
        self.assertEqual(result["approved_ids"], [])
        self.assertEqual(result["pending_ids"], [1, 2, 3])
        template = json.loads(Path(result["template"]).read_bytes())
        self.assertEqual(template["id"], manifest["id"])
        self.assertEqual([r["status"] for r in template["items"]], ["pending"] * 3)
        first = result["pending"][0]
        self.assertEqual(first["subject"], rows[0]["subject"])
        self.assertEqual(first["remove"], rows[0]["remove"])
        self.assertEqual(first["keep"], rows[0]["keep"])
        self.assertIn("320", Path(first["max_white"]).parts)
        self.assertEqual(first["max_white_sha256"], sha(Path(first["max_white"]).read_bytes()))
        result = self.decide(manifest, {"id": 1, "status": "reject", "reason": "左侧黑包和锁扣"},
                             {"id": 2, "status": "pass"})
        self.assertEqual(result["approved_ids"], [2])
        self.assertEqual(result["rejected_ids"], [1])
        self.assertEqual(result["pending_ids"], [3])
        self.assertEqual(result["rejected"][0]["source"], rows[0]["path"])
        self.assertEqual(result["rejected"][0]["source_sha256"], rows[0]["sha256"])
        self.assertEqual(result["rejected"][0]["master_sha256"], rows[0]["master_sha256"])
        result = self.decide(manifest, {"id": 3, "status": "pass"})
        self.assertEqual(result["approved_ids"], [2, 3])
        self.assertEqual(result["rejected"][0]["reason"], "左侧黑包和锁扣")
        report = json.loads(Path(result["report"]).read_bytes())
        self.assertEqual(report["rejected"], result["rejected"])
        audit = delivery.audit(self.out, self.work, reviewed=True, pack=self.pack)
        self.assertEqual(audit["rejected_ids"], [1])
        self.assertFalse(audit["delivery_ready"])
        self.assertFalse(self.pack.exists())

    def test_opening_optional_review_keeps_pending_and_corrupt_decisions_block(self):
        manifest = self.build([self.generated("orig.png")])
        self.assertIsNone(delivery.review_status(self.out, self.work, manifest))
        delivery.review(self.out, self.work)
        self.assertFalse(delivery.audit(self.out, self.work, reviewed=True)["delivery_ready"])
        decision = {"id": 1, "status": "pass"}
        for doc, rows in (({"id": "another-job"}, [decision]), (manifest, [decision, decision]),
                          (manifest, [{"id": True, "status": "pass"}]),
                          (manifest, [{"id": 0, "status": "pass"}]),
                          (manifest, [{"id": 2, "status": "pass"}]),
                          (manifest, [{"id": 1, "status": "reject"}]),
                          (manifest, [{"id": 1, "status": "yes"}])):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.decide(doc, *rows)
        self.assertEqual(delivery.review_status(self.out, self.work, manifest), {1: "pending"})
        self.decide(manifest, decision)
        self.assertTrue(delivery.audit(self.out, self.work, reviewed=True)["delivery_ready"])
        ledger = self.work / "deliveries" / (manifest["id"] + "-triage.json")
        saved = ledger.read_bytes()
        ledger.write_bytes(saved.replace(b'"pass"', b'"pending"'))
        with self.assertRaises(ValueError):
            delivery.review_status(self.out, self.work, manifest)
        ledger.unlink()
        with self.assertRaises(ValueError):
            delivery.audit(self.out, self.work, reviewed=True, pack=self.pack)
        self.assertFalse(self.pack.exists())

    def test_tag_and_named_zones_both_require_actual_evidence_before_approval(self):
        row = self.generated("scarf.png", remove="无字布标、金属铭牌", tag_check=True)
        manifest = self.build([row])
        yes = {"id": 1, "status": "pass"}
        self.assertFalse(delivery.audit(self.out, self.work, reviewed=True)["delivery_ready"])
        with self.assertRaises(ValueError):
            self.decide(manifest, yes)
        report = delivery.review(self.out, self.work)
        self.assertTrue(report["pending"][0]["tag_check"])
        zoom = self.zoom()
        result = self.decide(manifest, yes)
        self.assertEqual(result["approved_ids"], [1])
        self.assertFalse(result["delivery_ready"])
        zoom.unlink()
        self.assertEqual(delivery.review_status(self.out, self.work, manifest), {1: "pending"})
        self.assertFalse(delivery.audit(self.out, self.work, reviewed=True)["delivery_ready"])
        with self.assertRaises(ValueError):
            self.decide(manifest, yes)

    def test_one_missing_image_does_not_force_its_sound_siblings_to_be_repeated(self):
        rows = [self.generated("a.png"), self.generated("b.png", "#998755")]
        manifest = self.build(rows)
        (self.out / manifest["items"][0]["files"][0]["path"]).unlink()
        result = self.decide(manifest, {"id": 2, "status": "pass"})
        self.assertEqual(result["approved_ids"], [2])
        self.assertEqual(result["pending_ids"], [1])
        with self.assertRaises(ValueError):
            self.decide(manifest, {"id": 1, "status": "pass"})
        Path(rows[1]["path"]).write_bytes(b"tampered")
        self.assertEqual(delivery.review_status(self.out, self.work, manifest),
                         {1: "pending", 2: "pending"})

    def test_combined_keeps_only_verified_passes_and_does_not_leak_the_rejected_candidate(self):
        a, b = self.generated("a.png"), self.generated("b.png", "#625510")
        manifest = self.build([a, b])
        self.decide(manifest, {"id": 2, "status": "reject", "reason": "金属牌"},
                    {"id": 1, "status": "pass"})
        fixed = self.root / "fixed"
        master = self.image("better.png", "#622210")
        revised = {**b, "master": str(master), "master_sha256": sha(master.read_bytes())}
        replacement = self.build([revised], fixed)
        self.decide(replacement, {"id": 1, "status": "pass"}, out=fixed)
        dest = self.combine([b, a], [self.out, fixed])
        merged = delivery.load(dest, self.work)[1]
        self.assertEqual(delivery.review_status(dest, self.work, merged), {1: "pass", 2: "pass"})
        self.assertEqual(merged["items"][0]["master_sha256"], revised["master_sha256"])
        result = delivery.audit(dest, self.work, reviewed=True, pack=self.pack)
        self.assertTrue(result["delivery_ready"])
        with zipfile.ZipFile(self.pack) as z:
            self.assertEqual(sorted(z.namelist()), ["white/256/a.png", "white/256/b.png"])

    def test_combine_cannot_relabel_rejected_as_pass_or_infer_an_unseen_pass(self):
        a, b = self.generated("a.png"), self.generated("b.png", "#625510")
        first = self.build([a])
        self.decide(first, {"id": 1, "status": "reject", "reason": "布标"})
        with self.assertRaises(ValueError):
            self.combine([a], [self.out])
        other, alt = self.root / "other", self.root / "alternate"
        self.build([b], other)
        copy = self.root / "same-bytes"
        duplicate = self.build([a], copy)
        with self.assertRaises(ValueError):
            self.decide(duplicate, {"id": 1, "status": "pass"}, out=copy)
        fixed = self.image("replacement.png", "#6c1e54")
        version = self.build([dict(a, master=str(fixed), master_sha256=sha(fixed.read_bytes()))], alt)
        self.decide(version, {"id": 1, "status": "pass"}, out=alt)
        dest = self.root / "mixed"
        delivery.start(dest)
        choices = {}
        for part in [alt, other]:
            anchor, source_manifest = delivery.load(part, self.work)
            for source, item in zip(anchor["sources"], source_manifest["items"]):
                choices[source["path"]] = part, source, item
        delivery.combined(dest, [b, a], self.work, choices, [256], False, True, None)
        merged = delivery.load(dest, self.work)[1]
        self.assertEqual(delivery.review_status(dest, self.work, merged), {1: "pending", 2: "pass"})
        self.assertFalse(delivery.audit(dest, self.work, reviewed=True)["delivery_ready"])

    def test_out_of_order_updates_do_not_reset_other_people_or_accept_an_old_rejection(self):
        rows = [self.generated(f"{i}.png", f"#{i+24:02x}4466") for i in range(4)]
        manifest = self.build(rows)
        initial = delivery.review(self.out, self.work)
        template = Path(initial["template"])
        self.assertIn(self.work, Path(initial["report"]).parents)
        self.assertNotIn(str(self.raw), template.read_text())
        updates = []
        for i in range(len(rows)):
            form = json.loads(template.read_bytes())
            form["items"][i]["status"] = "pass"
            update = self.root / f"review-{i}.json"
            update.write_text(json.dumps(form))
            updates.append(update)
        with ThreadPoolExecutor(max_workers=4) as pool:
            reports = list(pool.map(lambda path: delivery.review(self.out, self.work, path), updates))
        self.assertEqual(max(len(r["approved_ids"]) for r in reports), 4)
        self.assertTrue(delivery.audit(self.out, self.work, reviewed=True)["delivery_ready"])
        self.decide(manifest, {"id": 2, "status": "reject", "reason": "左上角白色外套"})
        with self.assertRaises(ValueError):
            self.decide(manifest, {"id": 2, "status": "pass"})
        result = delivery.review(self.out, self.work, updates[0])
        self.assertEqual(result["approved_ids"], [1, 3, 4])
        self.assertEqual(result["rejected_ids"], [2])
        self.assertFalse(delivery.audit(self.out, self.work, reviewed=True)["delivery_ready"])

    def test_grouped_updates_bind_to_batch_proof_and_do_not_trust_a_modified_report(self):
        rows = [self.generated("A.png"), self.generated("B.png", "#318050")]
        manifest = self.build(rows)
        yes = {"id": 1, "status": "pass"}
        report = self.decide(manifest, yes, {"id": 2, "status": "reject", "reason": "左侧黑包"})
        Path(report["report"]).write_bytes(b'{"approved_ids":[1,2]}')
        result = delivery.review(self.out, self.work)
        self.assertEqual(result["rejected_ids"], [2])
        self.assertNotEqual(report["report"], result["report"])
        (self.out / "review/compare-0001.jpg").write_bytes(b"replacement")
        checked = delivery.review_status(self.out, self.work, manifest)
        self.assertEqual(checked, {1: "pending", 2: "reject"})
        with self.assertRaises(ValueError):
            self.decide(manifest, yes)

    def test_required_zone_cannot_be_substituted_with_an_unrelated_closeup(self):
        row = self.generated("scarf.png", tag_check=True, zones=["right"], width=200, height=180)
        manifest = self.build([row])
        self.zoom("20,65,25,20")
        yes = {"id": 1, "status": "pass"}
        with self.assertRaises(ValueError):
            self.decide(manifest, yes)
        self.zoom("145,65,20,20")
        self.assertEqual(self.decide(manifest, yes)["status"], "review_complete")
        self.assertTrue(delivery.audit(self.out, self.work, reviewed=True)["delivery_ready"])

    def test_all_rejections_returned_even_beyond_audit_preview_limit(self):
        rows = [self.generated(f"{i}.png", f"#{i+24:02x}4455") for i in range(52)]
        rows[-1]["tag_check"] = True
        manifest = self.build(rows)
        updates = [{"id": i, "status": "reject", "reason": "上方沙发边"} for i in range(1, 52)]
        result = self.decide(manifest, *updates)
        self.assertEqual(len(result["rejected"]), 51)
        self.assertEqual(result["pending_ids"], [52])
        self.assertEqual(result["rejected"][-1]["source"], rows[50]["path"])
        with self.assertRaises(ValueError):
            self.decide(manifest, {"id": 52, "status": "pass"})
        self.assertFalse(delivery.audit(self.out, self.work, reviewed=True)["delivery_ready"])

    def test_two_regions_are_checked_and_repeat_requests_are_idempotent(self):
        row = self.row()
        self.build([row], sizes=(256, 320))
        first = self.zoom(size=256)
        second = self.zoom("110,30,20,50", size=320, scale=8)
        self.assertEqual(first, self.zoom(size=256))
        self.assertNotEqual(first, second)
        self.assertEqual(len(json.loads(self.index_path().read_bytes())["regions"]), 2)
        self.assertTrue(delivery.audit(self.out, self.work, reviewed=True)["delivery_ready"])
        first.write_bytes(b"tampered")
        result = delivery.audit(self.out, self.work, reviewed=True, pack=self.pack)
        self.assertFalse(result["delivery_ready"])
        self.assertFalse(result["complete"])
        self.assertFalse(self.pack.exists())
        with self.assertRaises(ValueError):
            self.combine([row], [self.out])

    def test_parallel_registrations_do_not_lose_a_region(self):
        self.build([self.row()])
        boxes = [f"{x},40,20,30" for x in range(30, 120, 10)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            paths = list(pool.map(self.zoom, boxes))
        data = json.loads(self.index_path().read_bytes())
        self.assertEqual({r["name"] for r in data["regions"]}, {p.name for p in paths})
        self.assertTrue(delivery.audit(self.out, self.work, reviewed=True)["delivery_ready"])

    def test_combining_overlapping_regions_for_two_locations_preserves_union_once(self):
        rows = [self.row(), self.row("B/红鞋.PNG")]
        other = self.root / "other"
        self.build(rows[:1])
        self.build(rows[1:], other)
        shared = self.zoom()
        first = self.zoom("115,38,12,35")
        self.assertEqual(self.zoom(out=other).name, shared.name)
        last = self.zoom("40,75,40,20", out=other)
        dest = self.combine(rows, [self.out, other])
        expected = {p.name: p.read_bytes() for p in (first, shared, last)}
        self.assertEqual({p.name: p.read_bytes() for p in (dest / "review").glob("detail-*.png")}, expected)
        self.assertEqual(len(json.loads(self.index_path(dest).read_bytes())["regions"]), 3)
        result = delivery.audit(dest, self.work, reviewed=True)
        self.assertEqual(result["detail_needed_total"], 0)
        self.assertTrue(result["delivery_ready"])
        (dest / "review" / first.name).unlink()
        blocked = delivery.audit(dest, self.work, reviewed=True, pack=self.pack)
        self.assertFalse(blocked["delivery_ready"])
        self.assertFalse(self.pack.exists())

    def test_same_content_in_one_batch_can_share_multiple_regions(self):
        rows = [self.row(), self.row("B/红鞋.PNG")]
        self.build(rows)
        p1 = self.zoom()
        p2 = self.zoom("32,85,44,15", index=2)
        dest = self.combine(rows, [self.out])
        self.assertEqual({p.name for p in (dest / "review").glob("detail-*")}, {p1.name, p2.name})
        self.assertTrue(delivery.audit(dest, self.work, reviewed=True)["delivery_ready"])

    def test_local_optional_detail_cannot_be_lost_or_silently_replaced(self):
        self.build([self.row(kind="white")])
        old = self.zoom()
        new = self.zoom("70,50,30,50")
        old.unlink()
        self.assertTrue(new.exists())
        result = delivery.audit(self.out, self.work, reviewed=True, pack=self.pack)
        self.assertFalse(result["delivery_ready"])
        self.assertFalse(self.pack.exists())
        with self.assertRaises(ValueError):
            self.zoom("20,50,15,10")

    def test_deleting_all_optional_comparisons_and_their_index_still_blocks(self):
        row = self.row(kind="white")
        self.build([row])
        self.zoom().unlink()
        self.index_path().unlink()
        doc = delivery.audit(self.out, self.work, reviewed=True, pack=self.pack)
        self.assertFalse(doc["delivery_ready"])
        self.assertFalse(self.pack.exists())
        with self.assertRaises(ValueError):
            self.combine([row], [self.out])

    def test_each_corrupt_region_is_reported_without_losing_valid_siblings(self):
        self.build([self.row()])
        first = self.zoom()
        second = self.zoom("35,45,10,10")
        self.zoom("105,55,20,40")
        first.write_bytes(b"damaged")
        second.unlink()
        doc = delivery.audit(self.out, self.work, reviewed=True)
        self.assertEqual(doc["verified_detail_regions"], 1)
        self.assertEqual({row["path"] for row in doc["issues"]}, {"review/" + p.name for p in (first, second)})
        self.assertFalse(doc["delivery_ready"])

    def test_detail_index_rejects_invalid_entries_and_missing_registry(self):
        self.build([self.row()])
        self.zoom()
        self.zoom("61,30,40,20")
        index = self.index_path()
        saved = index.read_bytes()
        metadata = json.loads(saved)
        metadata["regions"].pop(0)
        index.write_text(json.dumps(metadata))
        self.assertFalse(delivery.audit(self.out, self.work, reviewed=True)["delivery_ready"])
        index.write_bytes(saved)
        self.assertTrue(delivery.audit(self.out, self.work, reviewed=True)["delivery_ready"])
        index.unlink()
        self.assertFalse(delivery.audit(self.out, self.work, reviewed=True)["delivery_ready"])

    def test_old_single_region_index_is_preserved_when_another_is_added(self):
        self.build([self.row()])
        first = self.zoom()
        index = self.index_path()
        record = json.loads(index.read_bytes())["regions"][0]
        index.write_text(json.dumps(record))
        second = self.zoom("115,50,12,45")
        names = {r["name"] for r in json.loads(index.read_bytes())["regions"]}
        self.assertEqual(names, {first.name, second.name})
        self.assertTrue(delivery.audit(self.out, self.work, reviewed=True)["delivery_ready"])

    def test_zip_whitelist_excludes_original_alpha_masters_even_when_requesting_originals(self):
        candidate = self.image("source-alpha.png", "#b01230", alpha=True)
        m = self.build([self.row(candidate=candidate, kind="alpha")], sizes=(256, 320), jpg=True)
        self.assertTrue((self.out / "alpha/master/A/红鞋.png").is_file())
        expected = {f"{prefix}/{sz}/A/红鞋.{ext}" for sz in (256, 320)
                    for prefix, ext in (("alpha", "png"), ("white", "png"), ("white", "jpg"))}
        self.assertEqual(len(m["items"][0]["files"]), len(expected) + 2)
        for include in (False, True):
            target = self.pack if not include else self.root / "with-originals.zip"
            result = delivery.audit(self.out, self.work, reviewed=True, pack=target, include_originals=include)
            self.assertTrue(result["delivery_ready"])
            with zipfile.ZipFile(target) as z:
                self.assertEqual(set(z.namelist()), expected | ({"originals/A/红鞋.PNG"} if include else set()))
                self.assertEqual(result["packed_files"], len(z.namelist()))

    def test_originals_keep_distinct_extensions_for_same_stem_in_build_and_combine(self):
        rows = [self.row("A/冬.款.PNG", kind="white"), self.row("A/冬.款.jpg", "#436dc2", kind="white")]
        manifest = self.build(rows)
        self.assertFalse(delivery.audit(self.out, self.work, reviewed=True)["delivery_ready"])
        self.decide(manifest, {"id": 1, "status": "pass"}, {"id": 2, "status": "pass"})
        dest = self.combine(rows, [self.out])
        for out in (self.out, dest):
            for r in rows:
                self.assertEqual((out / "originals" / r["name"]).read_bytes(), Path(r["path"]).read_bytes())
            self.assertEqual(len(list((out / "white" / "256" / "A").glob("*.png"))), 2)

    def test_only_actual_name_collisions_are_renamed(self):
        names = ("item.PNG", "item.jpg", "item.PNG", "item-2.PNG")
        result = delivery._labels([{"name": n} for n in names], originals=True)
        self.assertEqual([p.name for p in result], ["item.PNG", "item.jpg", "item-3.PNG", "item-2.PNG"])

    def test_different_originals_cannot_share_one_candidate_even_across_batches(self):
        candidate = self.image("candidate.png", "#bc2131")
        rows = [self.row(candidate=candidate), self.row("B/蓝鞋.png", "#1634ab", candidate=candidate)]
        with self.assertRaisesRegex(ValueError, "跨款"):
            self.build(rows)
        part1, part2 = self.root / "part1", self.root / "part2"
        self.build(rows[:1], part1)
        self.build(rows[1:], part2)
        with self.assertRaisesRegex(ValueError, "跨款"):
            self.combine(rows, [part1, part2])

    def test_model_and_prompt_are_kept_for_different_candidates_for_one_original(self):
        p1 = self.image("first.png", "#a12345")
        p2 = self.image("second.png", "#bb3456")
        rows = [self.row(candidate=p1), self.row(candidate=p2, model="model-B")]
        m = self.build(rows)
        for row, item in zip(rows, m["items"]):
            self.assertEqual((item["model"], item["prompt_sha256"]), (row["model"], row["prompt_sha256"]))
        self.assertEqual(delivery.DETAIL_ROUTES, {"refine", "external"})

    def test_only_edited_results_use_generated_background_handling(self):
        import finalize
        rows = [self.row("A.png", "#aa3010", kind="refine"),
                self.row("B.png", "#304586", kind="external"),
                self.row("C.png", "#bc5101", kind="white")]
        with patch.object(finalize, "run_one", wraps=finalize.run_one) as calls:
            self.build(rows)
        self.assertEqual([c.kwargs.get("generated") for c in calls.call_args_list], [True, True, None])

    def test_missing_one_size_never_marks_its_valid_siblings_as_unexpected(self):
        self.build([self.row(kind="white")], sizes=(1088, 1600))
        missing = "white/1088/A/红鞋.png"
        (self.out / missing).unlink()
        doc = delivery.audit(self.out, self.work, reviewed=True, pack=self.pack)
        self.assertFalse(doc["delivery_ready"])
        self.assertEqual(doc["unexpected"], [])
        self.assertEqual(doc["verified_files"], 2)
        self.assertEqual([r["path"] for r in doc["issues"]], [missing])
        self.assertFalse(self.pack.exists())

    def test_missing_and_corrupt_siblings_are_independently_reported(self):
        m = self.build([self.row(kind="white")], sizes=(256, 320), jpg=True)
        records = m["items"][0]["files"]
        missing = records[0]["path"]
        damaged = records[1]["path"]
        (self.out / missing).unlink()
        (self.out / damaged).write_bytes(b"bad")
        doc = delivery.audit(self.out, self.work, reviewed=True, pack=self.pack)
        self.assertFalse(doc["complete"])
        self.assertFalse(doc["delivery_ready"])
        self.assertEqual(doc["unexpected"], [])
        self.assertEqual(doc["verified_files"], len(records) - 2)
        self.assertEqual({row["path"] for row in doc["issues"]}, {missing, damaged})
        self.assertFalse(self.pack.exists())


if __name__ == "__main__":
    unittest.main()
