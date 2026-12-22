"""Build candidates in a new folder. Only a checked, complete roster can be packed."""

import csv
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import tempfile
import zipfile

from PIL import Image, ImageDraw

import regions as review_regions
import triage
from pictures import atomic, canon, digest, image_bytes, on_white, opened, save_json, secure_bytes, sha, white_record

DETAIL_ROUTES = {"refine", "external"}


def _needs_detail(item):
    # Original manifests and third-party candidates retain the zoom check.
    if item["standard"] == "clean" and item.get("tag_check"):
        return True
    return bool(item.get("zones")) or (item["kind"] in DETAIL_ROUTES and
                                       not (item["kind"] == "refine" and item.get("full_review") is True))


def review_next(detail_required, per_item=False):
    step = ("先用 detail 核对指定区域和标签位置，再目检。" if detail_required else
            "直接对照原图和最大白底图，清楚的部位不用重复放大。")
    final = ("用 review --decisions 逐图登记，未查项和退回项不可打包。" if per_item else
             "目检通过后执行 audit --reviewed。")
    return (step + "按原片核对外物。clean 图须整块去掉无字缝标、洗标、金属铭牌、吊牌和专用挂绳，"
            "保留原流苏、功能件和普通装饰。" + final)


def labels(rows):
    return _labels(rows, originals=False)


def _labels(rows, *, originals):
    """Full original names and exported stems have independent collision sets."""
    names = []
    for row in rows:
        parts = Path(row["name"]).parts
        if not parts or Path(row["name"]).is_absolute() or ".." in parts:
            raise ValueError("源文件名不应包含上级目录或绝对路径。")
        safe = [re.sub(r'[\x00-\x1f\\/:*?"<>|]', "_", name).rstrip(" .") or "item" for name in parts]
        leaf = Path(safe[-1]).stem
        suffix = Path(safe[-1]).suffix if originals else ""
        names.append((Path(*safe[:-1]) / (leaf + suffix), leaf, suffix))
    reserved = {canon(base) for base, _, _ in names}
    used, result = set(), []
    for base, leaf, suffix in names:
        label, n = base, 1
        while canon(label) in used or (n > 1 and canon(label) in reserved):
            n += 1
            label = base.with_name(f"{leaf}-{n}{suffix}")
        used.add(canon(label))
        result.append(label)
    return result


def reserve(path, scope=None, private=None):
    """Reserve nothing at quote time. Output always lives outside inputs and private data."""
    dest = Path(path).expanduser()
    if dest.exists() or dest.is_symlink():
        raise ValueError("输出位置已存在。请使用新目录，保留已有成品。")
    dest = dest.resolve()
    if scope and (scope == dest or scope in dest.parents):
        raise ValueError("请把结果放在输入文件夹外。")
    if private and (private == dest or private in dest.parents or dest in private.parents):
        raise ValueError("交付目录与私有工作区应分开。")
    parent = next((p for p in dest.parents if p.exists()), None)
    if not parent or not parent.is_dir() or not os.access(parent, os.W_OK):
        raise ValueError("目标目录不可写。")
    return dest


def validate_source(row):
    secure_bytes(row["path"], row["sha256"])
    for other in row.get("additional", []):
        secure_bytes(other["path"], other["sha256"])


def _check_candidates(pairs):
    """Identical source bytes can occupy several slots, but never cross products."""
    owners = {}
    for source_sha, master_sha in pairs:
        if master_sha and owners.setdefault(master_sha, source_sha) != source_sha:
            raise ValueError("不同原片共用了同一个候选图，可能跨款，请逐张核对原片和候选图。")


def _prepare(row, folder):
    src = Path(row["master"])
    data = secure_bytes(src, row["master_sha256"])
    im, fmt, rewrite = opened(data, src.suffix)
    alpha = im.getchannel("A") if im.mode == "RGBA" else None
    has_alpha = alpha is not None and alpha.getextrema()[0] < 255
    master = None
    if has_alpha:
        master = folder / "original-alpha.png"
        atomic(master, image_bytes(im))
    # The existing verified PNG bytes are already a private snapshot. Do not
    # re-encode an opaque 1600px master just to open it again for the layout.
    if fmt == "PNG" and not rewrite and not has_alpha and not row.get("angle"):
        rendered = folder / "working.png"
        atomic(rendered, data)
        return rendered, master
    if row.get("angle", 0):
        if not has_alpha:
            raise ValueError("仅透明底稿可使用复核过的旋转角度。")
        im = im.rotate(-row["angle"], resample=Image.Resampling.BICUBIC, expand=True)
    rendered = folder / "working.png"
    atomic(rendered, image_bytes(im))
    return rendered, master


def _write_item(row, folder, sizes, jpg, white_only, count, jpg_only=False):
    import finalize

    prepared, master = _prepare(row, folder)
    alpha = bool(master and not white_only)
    if row.get("alpha_required") and not alpha:
        raise ValueError("要求交付透明稿，但结果没有真实透明度。")
    options = {"generated": True} if row["kind"] in DETAIL_ROUTES else {}
    result = finalize.run_one(prepared, folder, "result", sizes, jpg, False, transparent=alpha,
                              expected_count=count, jpg_only=jpg_only, **options)
    verdict = result["auto_verdict"]
    reasons = result["auto_reasons"]
    assets = []
    for bitmap in result["outputs"]:
        size = bitmap["size"]
        for field, kind, suffix in (("png", "white", ".png"), ("jpg", "white", ".jpg"),
                                    ("transparent", "alpha", ".png")):
            if field in bitmap:
                assets.append((Path(bitmap[field]), f"{kind}/{size}", size, suffix))
    if alpha:
        assets.append((master, "alpha/master", None, ".png"))
    checks = {str(o["size"]): o["checks"] for o in result["outputs"]}
    return verdict, reasons, assets, checks


def _copy_once(source, dest):
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with Path(source).open("rb") as src, dest.open("xb") as out:
        shutil.copyfileobj(src, out, 1024 * 1024)


def _file_record(dest, root, size, transparent):
    data = secure_bytes(dest)
    img, fmt, _ = opened(data, dest.suffix)
    if size and img.size != (size, size):
        raise ValueError("导出尺寸不符。")
    if transparent and (img.mode != "RGBA" or img.getextrema()[3][0] == 255
                        or img.getextrema()[3][1] == 0):
        raise ValueError("透明成品通道不完整。")
    return {"path": dest.relative_to(root).as_posix(), "sha256": sha(data),
            "width": img.width, "height": img.height, "format": fmt}


def _proof(tile, column, file, background):
    with Image.open(file) as src:
        from PIL import ImageOps
        im = ImageOps.exif_transpose(src).convert("RGBA")
        im.thumbnail((218, 208))
        box = Image.new("RGB", (224, 214), background)
        box.paste(im, ((224 - im.width) // 2, (214 - im.height) // 2), im)
    tile.paste(box, (column * 226, 0))


def _quick_proof(out, item, row):
    """Use the decoded delivery bytes on the right without further resampling or compression."""
    white = white_record(item["files"])
    src = Path(row["path"])
    before = on_white(opened(secure_bytes(src, row["sha256"]), src.suffix)[0])
    before.thumbnail((white["width"], white["height"]), Image.Resampling.LANCZOS)
    path = out / white["path"]
    after = opened(secure_bytes(path, white["sha256"]), path.suffix)[0]
    if after.mode != "RGB" or after.size != (white["width"], white["height"]):
        raise ValueError("单图复核页与白底规格不一致。")
    sheet = Image.new("RGB", (before.width + 12 + after.width, after.height), "#eef1f3")
    sheet.paste(before, (0, (after.height - before.height) // 2))
    sheet.paste(after, (before.width + 12, 0))
    page = out / "review" / "compare-0001.png"
    data = image_bytes(sheet, compress_level=1)
    atomic(page, data)
    return page, sha(data)


def _single_check(item):
    checks = ["数量、原摆法、配色、纹理和配件", "接触位置、边缘和残留外物"]
    if item["standard"] == "clean":
        checks.append("去净文字和品牌，整块去除无字缝标、洗标、金属铭牌、外挂吊牌和专用挂绳，保留原流苏、功能件和非品牌装饰")
    for field, title in (("subject", "核对主体"), ("keep", "保留"), ("remove", "移除")):
        if item.get(field):
            checks.append(title + " " + item[field])
    if item.get("tag_check") and item["standard"] == "clean":
        checks.append("用 detail 核对原标签位置和修补处")
    # Explain advisory flags in the same response so the host need not parse
    # the manifest, guess from pixel regions, or automatically request zooms.
    follow_up = []
    for reason in item["reasons"]:
        if reason == "studio_white_normalized":
            continue
        if reason.startswith("check_quantity:"):
            checks.append("相接商品可能算成一块，按原片目检实际件数")
        elif reason.startswith("isolated_islands:"):
            checks.append("分开的区域可能是成套商品，逐件对照，不凭分区数判残留")
        else:
            follow_up.append(reason)
    if follow_up:
        checks.append("重点核实 " + "、".join(follow_up))
    return "。".join(checks)


def _proof_pages(out, items, rows):
    # Keep visual comparisons separate from the images a customer receives.
    directory = out / "review"
    directory.mkdir(exist_ok=True)
    if len(items) == 1 and items[0].get("full_review") and items[0]["verdict"] != "fail":
        # A single source/white pair can be inspected in one view. The full
        # PNG remains authoritative, and transparent runs keep the third panel.
        files = items[0]["files"]
        if not any(f["path"].startswith("alpha/") for f in files):
            white = white_record(files)
            panels = []
            for img_path in (rows[0]["path"], out / white["path"]):
                frame, _, _ = opened(secure_bytes(img_path), Path(img_path).suffix)
                pane = on_white(frame)
                pane.thumbnail((1200, 1200), Image.Resampling.LANCZOS)
                panels.append(pane)
            h = max(p.height for p in panels)
            sheet = Image.new("RGB", (sum(p.width for p in panels) + 12, h), "#eef1f3")
            for pane, x in zip(panels, [0, panels[0].width + 12]):
                sheet.paste(pane, (x, (h - pane.height) // 2))
            atomic(directory / "compare-0001.jpg", image_bytes(sheet, "JPEG", quality=94))
            return directory
    for offset in range(0, len(items), 8):
        page = Image.new("RGB", (1368, 4 * 245), "#edf0f1")
        for local, item in enumerate(items[offset:offset + 8]):
            entry = rows[offset + local]
            tile = Image.new("RGB", (676, 240), "white")
            draw = ImageDraw.Draw(tile)
            try:
                _proof(tile, 0, entry["path"], "white")
                for col, prefix, bg in ((1, "white/", "white"), (2, "alpha/", "#888888")):
                    target = next((f for f in item["files"] if f["path"].startswith(prefix)), None)
                    if target:
                        _proof(tile, col, out / target["path"], bg)
                    elif col == 2:
                        draw.text((500, 100), "No alpha", fill="#68757b")
            except (ValueError, OSError):
                draw.text((236, 100), "Check source / output", fill="#951d10")
            draw.text((7, 219), f"{item['id']:05d}     SOURCE                  WHITE"
                                f"                       ALPHA          {item['verdict'].upper()}",
                      fill="#962614" if item["verdict"] != "pass" else "#165950")
            page.paste(tile, (4 + local % 2 * 683, 2 + local // 2 * 245))
        atomic(directory / f"compare-{offset // 8 + 1:04d}.jpg", image_bytes(page, "JPEG", quality=91))
    return directory


def _csv_file(path, rows):
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow(["编号", "来源", "路线", "规范", "预期件数", "保留项", "预筛", "复核原因", "首张白底",
                     "文件数", "摆法", "必查区域", "原图问题", "商品主体", "移除项", "需放大标签"])

    def cell(text):
        if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")):
            return "'" + text
        return text

    for item in rows:
        white = next((f["path"] for f in item["files"] if f["path"].startswith("white/")), "")
        writer.writerow([item["id"], cell(item["source"]), item["kind"], item["standard"], item["count"],
                         cell(item["keep"]), item["verdict"], cell(" / ".join(item["reasons"])), white,
                         len(item["files"]), item.get("view", "original"), " / ".join(item.get("zones", [])),
                         " / ".join(item.get("declared_issues", [])), cell(item.get("subject") or ""),
                         cell(item.get("remove") or ""), "是" if item.get("tag_check") else ""])
    atomic(path, buf.getvalue().encode("utf-8-sig"))


def white_format(manifest):
    """Before 4.5, jpg=True added an extra file alongside each PNG."""
    return manifest.get("white_format", "both" if manifest["jpg"] else "png")


def build(out, rows, work, *, sizes, jpg=False, originals=False, white_only=False, count=None, keep="",
          source_scope=None, jpg_only=False):
    """out must have just been reserved by the caller. Every original gets one row."""
    if not rows or not sizes or not (out / ".ecommerce-output").is_file():
        raise ValueError("缺少原始清单、导出尺寸或本次输出位置。")
    _check_candidates((r["sha256"], r.get("master_sha256")) for r in rows)
    original_names = _labels(rows, originals=True) if originals else []
    items, private_rows, memo = [], [], {}
    for i, (row, label) in enumerate(zip(rows, labels(rows)), 1):
        entry = {"id": i, "source": row["name"], "source_sha256": row["sha256"],
                 "kind": row["kind"], "standard": row["standard"], "count": count,
                 "subject": row.get("subject") or "", "keep": row.get("keep", keep) or "",
                 "remove": row.get("remove") or "", "tag_check": bool(row.get("tag_check")),
                 "model": row.get("model"), "prompt_sha256": row.get("prompt_sha256"),
                 "full_review": row.get("full_review", False),
                 "master_sha256": row.get("master_sha256"),
                 "declared_issues": row.get("declared_issues", []),
                 "view": row.get("view", "original"), "zones": row.get("zones", []),
                 "source_size": [row["width"], row["height"]] if row.get("zones") else None,
                 "verdict": "fail", "reasons": [], "files": []}
        if row.get("quick"):
            entry["quick"] = True
        private_rows.append({"path": row["path"], "sha256": row["sha256"], "additional": row.get("additional", [])})
        try:
            validate_source(row)
            if not row.get("master"):
                raise ValueError("没有可用结果，请核查原任务。")
            key = (row["sha256"], row["master_sha256"], row["kind"], row.get("angle", 0),
                   bool(row.get("alpha_required")))
            previous = memo.get(key)
            with tempfile.TemporaryDirectory(dir=out, prefix=".render-") as td:
                if previous:
                    secure_bytes(row["master"], row["master_sha256"])
                    verdict, reasons, assets, checks = previous
                else:
                    verdict, reasons, assets, checks = _write_item(row, Path(td), sizes, jpg, white_only, count,
                                                                  jpg_only=jpg_only)
                entry.update(verdict=verdict, reasons=reasons, checks=checks)
                if verdict == "fail":
                    # Failed renders stay out of the white/alpha directories and all exported packs.
                    for src, _, _, _ in assets:
                        _copy_once(src, out / "rejected" / str(i) / src.name)
                else:
                    copied = []
                    for src, subdir, size, ext in assets:
                        target = out / subdir / Path(str(label) + ext)
                        _copy_once(src, target)
                        rec = _file_record(target, out, size, subdir.startswith("alpha/"))
                        if size:
                            fmt = "transparent" if subdir.startswith("alpha/") else ("jpg" if ext == ".jpg" else "png")
                            if rec["sha256"] != checks[str(size)][fmt]["sha256"]:
                                raise ValueError("成品和预筛校验值不符。")
                        if previous and rec["sha256"] != sha(secure_bytes(src)):
                            raise ValueError("复用时图片内容发生变化。")
                        entry["files"].append(rec)
                        copied.append((target, subdir, size, ext))
                    if originals:
                        origin = Path(row["path"])
                        target = out / "originals" / original_names[i - 1]
                        _copy_once(origin, target)
                        rec = _file_record(target, out, None, False)
                        if rec["sha256"] != row["sha256"]:
                            raise ValueError("原图复制校验失败。")
                        entry["files"].append(rec)
                    if not previous:
                        memo[key] = (verdict, reasons, copied, checks)
        except (OSError, ValueError, KeyError) as exc:
            entry.update(verdict="fail", reasons=[str(exc) if isinstance(exc, ValueError) else "读取或导出失败"])
        items.append(entry)
    return seal(out, work, items, private_rows, sizes, jpg, originals, source_scope, jpg_only)


def seal(out, work, items, private_rows, sizes, jpg, originals, source_scope, jpg_only=False):
    counts = {"pass": 0, "warn": 0, "fail": 0}
    for item in items:
        counts[item["verdict"]] += 1
    if len(items) == 1 and items[0].get("quick") and not counts["fail"]:
        comparison, proof_hash = _quick_proof(out, items[0], private_rows[0])
        review = comparison.parent
    else:
        review = _proof_pages(out, items, private_rows)
        comparison = review / "compare-0001.jpg"
        proof_hash = None
    _csv_file(out / "checklist.csv", items)
    _csv_file(out / "issues.csv", [e for e in items if e["verdict"] != "pass"])
    token = (out / ".ecommerce-output").read_text("ascii")
    manifest = {"version": 2, "id": token, "sizes": sizes, "jpg": jpg,
                "white_format": "jpg" if jpg_only else "both" if jpg else "png",
                "originals": originals, "total": len(items), "counts": counts,
                "manual_review_required": True, "items": items}
    if proof_hash:
        manifest["comparison_sha256"] = proof_hash
    else:
        manifest["proofs"] = {p.name: sha(secure_bytes(p)) for p in sorted(review.glob("compare-*.jpg"))}
    save_json(out / "manifest.json", manifest)
    save_json(work / "deliveries" / (token + ".json"), {
        "target": str(out), "sources": private_rows, "scope": source_scope, "manifest_sha256": digest(manifest),
    })
    for item in items:
        if item["kind"] == "external":
            triage.remember_candidate(work, item, token)
    first = next((entry for entry in items if entry["verdict"] != "fail"), {})
    first_paths = {}
    for prefix, key in (("white/", "white"), ("alpha/", "transparent"), ("alpha/master/", "master")):
        match = next((f for f in first.get("files", []) if f["path"].startswith(prefix)), None)
        if match:
            first_paths[key] = str(out / match["path"])
    largest = white_record(first.get("files", []))
    if largest:
        first_paths["max_white"] = str(out / largest["path"])
    return {"out": str(out), "counts": counts, "total": len(items), "first": first_paths,
            "comparison": str(comparison), "sizes": sizes, "white_format": manifest["white_format"],
            **({"single_check": _single_check(first)} if proof_hash else {}),
            "proofs": str(review), "manifest": str(out / "manifest.json"), "checklist": str(out / "checklist.csv"),
            "issues": str(out / "issues.csv"), "manual_review_required": True,
            "detail_required": sum(_needs_detail(x) for x in items),
            "review_id": token, "per_item_review": triage.required(manifest),
            "complete": not counts["fail"], "delivery_ready": False}


def start(out):
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    atomic(out / ".ecommerce-output", secrets.token_hex(16).encode("ascii"))

def _checked_path(out, record, *, decode=True):
    rel = Path(record["path"])
    path = out / rel
    if (rel.is_absolute() or ".." in rel.parts or out not in path.resolve().parents
            or path.resolve() != path or rel.parts[0] not in {"white", "alpha", "originals"}):
        raise ValueError("成品路径异常。")
    data = secure_bytes(path, record["sha256"])
    if not decode:
        return path  # Exact bytes of a previously decoded, sealed image.
    im, fmt, _ = opened(data, rel.suffix)
    if im.size != (record["width"], record["height"]) or fmt != record["format"]:
        raise ValueError("成品尺寸或格式变化。")
    return path


def _zip_checked(out, target, records):
    if target.suffix.lower() != ".zip" or target.exists() or target.is_symlink():
        raise ValueError("请使用新的 .zip 文件名。")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".pack-") as td:
        tmp = Path(td) / "pack.zip"
        with zipfile.ZipFile(tmp, "x", compression=zipfile.ZIP_STORED, allowZip64=True) as z:
            for record in records:
                z.writestr(record["path"], secure_bytes(out / record["path"], record["sha256"]))
        with zipfile.ZipFile(tmp) as z:
            if z.namelist() != [record["path"] for record in records]:
                raise ValueError("压缩包清单不匹配。")
            for record in records:
                if sha(z.read(record["path"])) != record["sha256"]:
                    raise ValueError("压缩包回读与导出文件不一致。")
        os.link(tmp, target)


def load(out, work):
    """Check against a private source snapshot, not the number of files found on disk."""
    out = out.expanduser().resolve()
    token = (out / ".ecommerce-output").read_text("ascii")
    if not re.fullmatch(r"[a-f0-9]{32}", token):
        raise ValueError("当前目录没有有效的处理记录。")
    anchor = json.loads((work / "deliveries" / (token + ".json")).read_bytes())
    manifest = json.loads((out / "manifest.json").read_bytes())
    if (anchor["target"] != str(out) or token != manifest["id"] or digest(manifest) != anchor["manifest_sha256"]
            or manifest["total"] != len(manifest["items"]) or not anchor["sources"]
            or len(anchor["sources"]) != manifest["total"]
            or any(i["id"] != n or i["source_sha256"] != src["sha256"]
                   for n, (i, src) in enumerate(zip(manifest["items"], anchor["sources"]), 1))):
        raise ValueError("目录、原始清单或交付清单发生变化。")
    return anchor, manifest


def _checks(out, work, anchor, manifest, marks=False, *, decode=True):
    """Return the full technical findings. Truncate only after checking visual decisions."""
    token = manifest["id"]
    files, issues, missing_details, unchecked = [], [], [], []
    proofs = manifest.get("proofs", {})
    if manifest.get("comparison_sha256"):
        proofs = {"compare-0001.png": manifest["comparison_sha256"]}
    for name, expected_hash in proofs.items():
        page = out / "review" / name
        try:
            if page.resolve().parent != out / "review":
                raise ValueError("复核位置异常。")
            secure_bytes(page, expected_hash)
        except (OSError, ValueError):
            issues.append({"path": "review/" + name, "reason": "原片与白底复核页缺失或发生变化。"})
    declared = [record["path"] for item in manifest["items"] for record in item["files"]]
    expected = set(declared)
    if len(declared) != len(expected):
        issues.append({"reason": "清单中有重复的成品路径。"})
    details, bad_details, detailed_items = {}, {}, set()
    if anchor.get("scope"):
        from argparse import Namespace
        import recognize
        args = Namespace(input=None, desktop=None, desktop_folder=None, **anchor["scope"])
        try:
            live, _, skipped = recognize.gather(args, work)
            if skipped or list(map(str, live)) != [s["path"] for s in anchor["sources"]]:
                raise ValueError("原图目录清单已变化。")
        except (OSError, ValueError):
            issues.append({"reason": "原图目录增减、不可读或出现未纳入项，请重新核对。"})
    for source, item in zip(anchor["sources"], manifest["items"]):
        identity = {"id": item["id"], "name": item["source"]}
        if item["verdict"] == "fail" or not item["files"]:
            issues.append({**identity, "reason": "存在失败或未导出项目。"})
        try:
            validate_source(source)
        except (OSError, ValueError):
            issues.append({**identity, "reason": "原片或参考图缺失或校验值不符。"})
        key = _detail_key(item)
        if key not in details:
            bad_details[key] = []
            try:
                details[key] = _regions(out, work, item, problems=bad_details[key])
            except (OSError, ValueError):
                details[key] = []
                bad_details[key].append({"reason": "细节对照索引缺失、损坏或校验值不符。"})
        issues.extend({**identity, **error} for error in bad_details[key])
        missing_zones = review_regions.outstanding(item, details[key])
        if missing_zones:
            unchecked.append({**identity, "zones": missing_zones})
            missing_details.append(item["id"])
        elif details[key] and not bad_details[key]:
            detailed_items.add(item["id"])
        elif _needs_detail(item):
            missing_details.append(item["id"])
        for record in item["files"]:
            try:
                _checked_path(out, record, decode=decode)
                files.append(record)
            except (OSError, ValueError) as exc:
                issues.append({**identity, "path": record["path"],
                               "reason": str(exc) if isinstance(exc, ValueError) else "文件未找到或无法校验"})
    if not any(bad_details.values()):
        known = {r["name"] for regions in details.values() for r in regions}
        for path in (out / "review").glob("detail-*.png"):
            if path.name not in known:
                issues.append({"path": "review/" + path.name, "reason": "细节对照缺少私有索引。"})
    extras = []
    for name in ("white", "alpha", "originals"):
        folder = out / name
        if folder.is_symlink():
            extras.append(name)
            continue
        if folder.is_dir():
            for item in folder.rglob("*"):
                if item.is_symlink() or (item.is_file() and item.relative_to(out).as_posix() not in expected):
                    extras.append(item.relative_to(out).as_posix())
    complete = not issues and not extras and len(files) == len(expected)
    hint_path = work / "deliveries" / (token + "-marks.json")
    hints = None
    if complete and marks:
        import recognize
        targets = []
        for item in manifest["items"]:
            rec = white_record(item["files"], max(manifest["sizes"]))
            targets.append(dict(rec, path=str(out / rec["path"]), index=item["id"]))
        hints = recognize.mark_hints(targets, work)
        if hints["scanned"]:
            found = json.loads(Path(hints["report"]).read_bytes())["matches"]
            prior = set(json.loads(hint_path.read_bytes())) if hint_path.is_file() else set()
            save_json(hint_path, sorted(prior.union(hit["id"] for hit in found)), replace=True)
    if hint_path.is_file():
        for index in json.loads(hint_path.read_bytes()):
            item = manifest["items"][index - 1]
            if item["standard"] == "clean" and index not in missing_details and index not in detailed_items:
                missing_details.append(index)
    result = {"detail_needed": missing_details, "detail_needed_total": len(missing_details),
              "verified_detail_regions": sum(map(len, details.values())),
              "unchecked_zones": unchecked, "unchecked_zone_count": sum(len(i["zones"]) for i in unchecked),
              "total": len(anchor["sources"]), "verified_files": len(files), "complete": complete,
              "issues": issues, "issues_total": len(issues), "unexpected": extras, "unexpected_total": len(extras),
              "network": False, "new_cost_cny": "0.00"}
    if hints is not None:
        result["marks"] = hints
    return result, files


def review(out, work, decisions=None):
    """Register individual visual checks without billing, packaging or certifying the whole order."""
    out = out.expanduser().resolve()
    anchor, manifest = load(out, work)
    with _detail_lock(work, manifest["id"]):
        checks, _ = _checks(out, work, anchor, manifest, decode=False)
        rows = triage.checked(work, manifest, checks, decisions=decisions, start=True)
        return triage.summary(out, work, anchor, manifest, rows, checks)


def review_status(out, work, manifest):
    """Return only decisions still valid for this selection and these exact bytes."""
    out = out.expanduser().resolve()
    anchor, current = load(out, work)
    if current != manifest:
        raise ValueError("本批复核清单已变化。")
    with _detail_lock(work, manifest["id"]):
        rows = triage.read(work, manifest)
        if rows is None:
            return None
        if any(r["status"] == "pass" for r in rows.values()):
            checks, _ = _checks(out, work, anchor, manifest, decode=False)
            rows = triage.checked(work, manifest, checks)
        return {index: row["status"] for index, row in rows.items()}


def audit(out, work, reviewed=False, pack=None, include_originals=False, marks=False):
    out = out.expanduser().resolve()
    anchor, manifest = load(out, work)
    if include_originals and (not manifest["originals"] or not pack):
        raise ValueError("原片打包需要 --pack 及已导出的完整原图副本。")
    with _detail_lock(work, manifest["id"]):
        return _audit_locked(out, work, anchor, manifest, reviewed, pack, include_originals, marks)


def _audit_locked(out, work, anchor, manifest, reviewed, pack, include_originals, marks):
    token = manifest["id"]
    result, files = _checks(out, work, anchor, manifest, marks)
    rows = triage.checked(work, manifest, result)
    if rows is not None:
        result.update(triage.groups(rows))
    outstanding = rows is not None and bool(result["pending_ids"] or result["rejected_ids"])
    complete = result["complete"]
    ready = complete and reviewed and not result["detail_needed"] and not outstanding
    result.update(sizes=manifest["sizes"], white_format=white_format(manifest),
                  status="reviewed" if ready else ("ready_for_review" if complete else "partial"),
                  delivery_ready=ready)
    for field in ("detail_needed", "issues", "unexpected", "unchecked_zones"):
        result[field] = result[field][:50]
    if not ready:
        if outstanding:
            result["next"] = ("用 review --out 查看待查和退回项，按编号完成目检。已通过项保留，"
                              "只处理具体问题项，不得整批重跑或打包。")
        else:
            result["next"] = (review_next(result["detail_needed"]) if complete else
                              "先核实缺失、变化或预筛失败的文件，未生成压缩包。")
    if ready:
        # Expose only the files that can go straight to a listing. Keep review
        # sheets, receipts, original photos and alpha masters out of this set.
        folders = [f"{kind}/{size}" for kind in ("white", "alpha") for size in manifest["sizes"]]
        prefixes = tuple(folder + "/" for folder in folders)
        deliverable = [f for f in files if f["path"].startswith(prefixes)]
        present = {"/".join(f["path"].split("/", 2)[:2]) for f in deliverable}
        result["delivery_dirs"] = [str(out / folder) for folder in folders if folder in present]
        result["delivery_count"] = len(deliverable)
        if pack:
            dest = pack.expanduser()
            if dest.is_symlink() or out in dest.resolve().parents or work in dest.resolve().parents:
                raise ValueError("请把压缩包放到结果目录及私有目录之外。")
            selected = list(deliverable)
            if include_originals:
                selected.extend(f for f in files if f["path"].startswith("originals/"))
            _zip_checked(out, dest.resolve(), selected)
            result["packed_files"] = len(selected)
            result["includes_originals"] = include_originals
            result["zip"] = str(dest.resolve())
            result["zip_checked"] = True
        if manifest["total"] == 1:
            result["files"] = [str(out / r["path"]) for r in sorted(
                deliverable, key=lambda f: (f["path"].startswith("alpha/"), -f["width"]))]
        result["reviewed_rows"] = len(anchor["sources"])
        save_json(work / "deliveries" / (token + "-review.json"),
                  {**result, "manifest_sha256": anchor["manifest_sha256"],
                   "reviewed": [{"id": i["id"], "standard": i["standard"], "decision": "accepted"}
                                for i in manifest["items"]]}, replace=True)
    return result


def _region(raw, im, zoom):
    try:
        x, y, width, height = map(int, raw.split(","))
    except (ValueError, TypeError):
        raise ValueError("请按像素填写 x,y,宽,高。") from None
    if (min(x, y) < 0 or not 1 <= min(width, height) or max(width, height) > 512
            or x + width > im.width or y + height > im.height):
        raise ValueError("区域超出图像或过大。请选择不超过 512×512 的细节。")
    box = im.crop((x, y, x + width, y + height))
    return on_white(box).resize((width * zoom, height * zoom), Image.Resampling.NEAREST)


def _white_hashes(item):
    return sorted(f["sha256"] for f in item["files"] if f["path"].startswith("white/"))


def _detail_key(item):
    return digest([item["source_sha256"], item["standard"], _white_hashes(item)])


def _detail_index(out, work, key):
    token = (out / ".ecommerce-output").read_text("ascii")
    folder = work / "deliveries" / token
    if not re.fullmatch(r"[a-f0-9]{32}", token) or folder.is_symlink():
        raise ValueError("细节对照索引目录异常。")
    return folder / (key + ".json")


@contextmanager
def _detail_lock(work, token):
    """Serialize detail writes, incremental decisions and the final audit."""
    anchor = work / "deliveries" / (token + ".json")
    # Windows byte locks also prohibit ordinary reads from the same area.
    # Keep reads of the immutable source anchor independent of an active audit.
    lock = anchor.with_suffix(".lock") if os.name == "nt" else anchor
    if lock.is_symlink():
        raise ValueError("复核锁不能使用符号链接。")
    with lock.open("a+b" if os.name == "nt" else "r+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _detail_name(key, source_box, box, zoom, size):
    return "detail-" + digest([key, source_box, box, zoom, size])[:24] + ".png"


def _regions(out, work, item, *, problems=None):
    """Empty means not registered. Missing or corrupt registered evidence is an error."""
    key = _detail_key(item)
    index = _detail_index(out, work, key)
    registered = index.with_suffix(".registered")
    if not index.exists() and not index.is_symlink():
        if registered.exists() or registered.is_symlink():
            raise ValueError("已登记的细节对照索引丢失。")
        return []
    try:
        data = json.loads(secure_bytes(index))
        if data["key"] != key:
            raise ValueError
        regions = data.get("regions")
        if regions is None and "name" in data:  # earlier single-region record
            regions = [data]
        elif (not isinstance(regions, list) or not regions or data["regions_sha256"] != digest(regions)):
            raise ValueError
        seen, verified = set(), []
        for r in regions:
            name = _detail_name(key, r["source_box"], r["box"], r["zoom"], r["size"])
            path = out / "review" / name
            if (r["key"] != key or r["name"] != name or name in seen or r["zoom"] not in (6, 7, 8)
                    or not re.fullmatch(r"[a-f0-9]{64}", r["sha256"])
                    or not white_record(item["files"], r["size"])
                    or path.resolve().parent != out / "review"):
                raise ValueError
            seen.add(name)
            try:
                secure_bytes(path, r["sha256"])
                verified.append(r)
            except (OSError, ValueError):
                if problems is None:
                    raise
                problems.append({"path": "review/" + name, "reason": "细节对照缺失或校验值不符。"})
        return verified
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise ValueError("已登记的细节对照或索引缺失、损坏或校验值不符。") from None


def _save_regions(out, work, key, regions):
    index = _detail_index(out, work, key)
    save_json(index,
              {"key": key, "regions": regions, "regions_sha256": digest(regions)}, replace=True)
    # An optional comparison cannot silently become "never requested" if both
    # its PNG and its list disappear. The marker is write-once, even on append.
    registered = index.with_suffix(".registered")
    if not registered.exists():
        atomic(registered, key.encode("ascii"))


def has_detail(out, work, item):
    try:
        return bool(_regions(out, work, item))
    except (OSError, ValueError):
        return False


def detail(args, work):
    """A pixel zoom for real inspection, with independent source and destination boxes."""
    out = args.out.expanduser().resolve()
    anchor, manifest = load(out, work)
    if not 1 <= args.id <= manifest["total"] or args.zoom not in (6, 7, 8):
        raise ValueError("请核实清单编号及 6–8 倍的倍率。")
    source, item = anchor["sources"][args.id - 1], manifest["items"][args.id - 1]
    validate_source(source)
    size = args.size or max(manifest["sizes"])
    record = white_record(item["files"], size)
    if item["verdict"] == "fail" or not record or (out / "review").resolve() != out / "review":
        raise ValueError("无对应规格合格候选或复核目录异常。")
    white = _checked_path(out, record)
    raw, _, _ = opened(secure_bytes(source["path"], source["sha256"]))
    result, _, _ = opened(secure_bytes(white, record["sha256"]))
    before = _region(args.source_box, raw, args.zoom)
    after = _region(args.box, result, args.zoom)
    page = Image.new("RGB", (before.width + 16 + after.width, max(before.height, after.height)), "#e4e8eb")
    page.paste(before, (0, 0))
    page.paste(after, (before.width + 16, 0))
    data = image_bytes(page)
    key = _detail_key(item)
    source_box, box = (",".join(str(int(v)) for v in coords.split(",")) for coords in (args.source_box, args.box))
    name = _detail_name(key, source_box, box, args.zoom, size)
    path = out / "review" / name
    info = {"key": key, "name": name, "sha256": sha(data), "zoom": args.zoom, "size": size,
            "id": item["id"], "source_box": source_box, "box": box}
    with _detail_lock(work, manifest["id"]):
        regions = _regions(out, work, item)
        if path.exists():
            secure_bytes(path, info["sha256"])
        else:
            atomic(path, data)
        if all(entry["name"] != name for entry in regions):
            regions.append(info)
            _save_regions(out, work, key, regions)
    return {"status": "ready_for_review", "comparison": str(path), "zoom": args.zoom,
            "registered_regions": len(regions), "unchecked_zones": review_regions.outstanding(item, regions),
            "order": ["source", "white"], "delivery_ready": False,
            "network": False, "new_cost_cny": "0.00",
            "next": "左原图，右成品。按规范核对修补边缘。clean 图要整块移除无字布标、洗标、金属铭牌、"
                    "吊牌和专用挂绳，保留原流苏、功能件和非品牌装饰。"}


def combined(out, rows, work, selections, sizes, jpg, originals, source_scope, *, jpg_only=False):
    """Copy verified bytes only. Never regenerate an already approved asset."""
    # Old manifests lack a master hash. Compare their full set of white files.
    _check_candidates((item["source_sha256"], item.get("master_sha256") or digest(_white_hashes(item)))
                      for _, _, item in selections.values())
    original_names = _labels(rows, originals=True) if originals else []
    # Carry a decision only after checking its exact source position and sealed file set.
    approvals, parts = [], {}
    for i, row in enumerate(rows, 1):
        base, source, item = selections[row["path"]]
        if base not in parts:
            anchor, m = load(base, work)
            parts[base] = anchor, m, review_status(base, work, m)
        anchor, m, statuses = parts[base]
        if m["sizes"] != list(sizes) or white_format(m) != ("jpg" if jpg_only else "both" if jpg else "png"):
            raise ValueError("各组白底格式或规格不一致，请按相同规格本地导出。")
        pos = item["id"] - 1
        if (not 0 <= pos < m["total"] or anchor["sources"][pos] != source or m["items"][pos] != item
                or item["verdict"] == "fail"):
            raise ValueError("候选与原批次记录不符，未合并。")
        if statuses is not None:
            if statuses[item["id"]] != "pass":
                raise ValueError("请先核对待查或退回项，不能作为合格候选合并。")
            approvals.append(i)
    # A shared original can occur in several source folders. Merge all regions
    # by the original and final bytes, never by the local row number.
    evidence, visited = {}, set()
    for i, row in enumerate(rows, 1):
        base, source, item = selections[row["path"]]
        if (source["path"] != row["path"] or source["sha256"] != row["sha256"]
                or source["sha256"] != item["source_sha256"]):
            raise ValueError("原片与所选候选图不对应，请核对来源。")
        key = _detail_key(item)
        if (base, key) in visited:
            continue
        visited.add((base, key))
        for region in _regions(base, work, item):
            group = evidence.setdefault(key, {})
            name = region["name"]
            if name in group and group[name][1]["sha256"] != region["sha256"]:
                raise ValueError("合并时同一区域的细节对照不一致。")
            group.setdefault(name, (base / "review" / name, dict(region, id=i)))
    items, private_rows = [], []
    for i, (row, label) in enumerate(zip(rows, labels(rows)), 1):
        base, source, item = selections[row["path"]]
        validate_source(source)
        entry = dict(item, id=i, source=row["name"], files=[])
        private_rows.append(source)
        for record in item["files"]:
            prefix, side, *_ = Path(record["path"]).parts
            if prefix == "originals":
                continue
            src = _checked_path(base, record)
            target = out / prefix / side / Path(str(label) + src.suffix)
            _copy_once(src, target)
            secure_bytes(target, record["sha256"])
            entry["files"].append(dict(record, path=target.relative_to(out).as_posix()))
        if originals:
            origin = Path(row["path"])
            target = out / "originals" / original_names[i - 1]
            _copy_once(origin, target)
            secure_bytes(target, row["sha256"])
            entry["files"].append(_file_record(target, out, None, False))
        items.append(entry)
    for key, group in evidence.items():
        for src, region in group.values():
            dest = out / "review" / region["name"]
            atomic(dest, secure_bytes(src, region["sha256"]))
            secure_bytes(dest, region["sha256"])
        _save_regions(out, work, key, [r for _, r in group.values()])
    summary = seal(out, work, items, private_rows, sizes, jpg, originals, source_scope, jpg_only)
    if approvals:
        _, manifest = load(out, work)
        with _detail_lock(work, manifest["id"]):
            decisions = triage.empty(manifest)
            for index in approvals:
                decisions[index]["status"] = "pass"
            triage.save(work, manifest, decisions)
            summary.update(triage.groups(decisions), per_item_review=True)
    return summary
