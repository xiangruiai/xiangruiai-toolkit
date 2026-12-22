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
        self.build(rows)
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
