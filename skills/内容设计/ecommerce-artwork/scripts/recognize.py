#!/usr/bin/env python3
"""Local zero-cost product preflight: contact sheets + optional macOS Vision label hints.

Recognition is advisory. Confirm the product, main subjects, detached parts,
foreign accessories, occlusion and background visibly before writing generation
prompts. No image is uploaded or modified by this script.
"""

import argparse
import hashlib
import json
import math
import unicodedata
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

import regions

FORMATS = {".jpg", ".jpeg", ".png", ".webp"}
OTHER_IMAGES = {".heic", ".heif", ".bmp", ".tif", ".tiff", ".svg", ".avif", ".gif", ".jfif", ".psd", ".raw"}
OUTPUT_SUFFIXES = ("-生成结果", "-美化结果", "-抠图结果", "-美工结果")
SCRIPT = Path(__file__).with_name("classify.swift")

ELEMENT_CUES = {
    "eyeglasses": "检测到眼镜：确认是商品本体、配套装饰还是画面异物",
    "sunglasses": "检测到墨镜：确认是商品本体、配套装饰还是画面异物",
    "optical_equipment": "检测到光学器材标签：复核眼镜类干扰物",
    "people": "检测到人物：确认是否遮挡商品、是否需要移除手或背景人物",
    "adult": "检测到人物：复核手部、模特或背景人物",
    "luggage": "检测到箱包标签：确认是否与主体分离或重叠",
    "purse": "检测到包袋标签：确认是主体、配件还是背景物",
    "headgear": "检测到帽饰标签：确认是否为独立配件",
}


def home():
    if os.environ.get("ECOMMERCE_ARTWORK_HOME"):
        base = Path(os.environ["ECOMMERCE_ARTWORK_HOME"]).expanduser()
        if not base.is_absolute():
            raise ValueError("ECOMMERCE_ARTWORK_HOME 必须指向私有目录的绝对路径。")
        return base.resolve()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "ecommerce-artwork"
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "ecommerce-artwork"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "ecommerce-artwork"


def home_ok():
    return home() / "workspace"


def ensure_dir(path):
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    except (FileExistsError, PermissionError):
        if not path.is_dir():
            raise


def process_env():
    env = os.environ.copy()
    for key in ("ARK_API_KEY", "ECOMMERCE_ARK_KEY_FILE", "GH_TOKEN", "GITHUB_TOKEN"):
        env.pop(key, None)
    return env


def desktop():
    override = os.environ.get("ECOMMERCE_ARTWORK_DESKTOP")
    if override:
        path = Path(override).expanduser()
        if not path.is_absolute() or not path.is_dir() or path.resolve() in {Path(path.anchor), Path.home().resolve()}:
            raise ValueError("ECOMMERCE_ARTWORK_DESKTOP 需要可访问的桌面目录绝对路径。")
        return path.resolve()
    if os.name == "nt":
        import ctypes
        path = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 16, None, 0, path) == 0 and path.value:
            return Path(path.value)
    elif sys.platform.startswith("linux") and shutil.which("xdg-user-dir"):
        lookup = subprocess.run(["xdg-user-dir", "DESKTOP"], env=process_env(),
                                capture_output=True, text=True, timeout=10)
        path = Path(lookup.stdout.strip())
        if not lookup.returncode and path.is_absolute() and path.resolve() != Path.home().resolve():
            return path
    for key in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        value = os.environ.get(key)
        if value and Path(value).is_dir():
            candidate = Path(value) / "Desktop"
            if candidate.is_dir():
                return candidate
    return Path.home() / "Desktop"


def is_link(path):
    return path.is_symlink() or (os.name == "nt" and bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400))


def pick(name, want_dir=False):
    name = name.strip()
    if not name or name.startswith(".") or any(c in name for c in "/\\:*?[]\0"):
        raise ValueError("请给出桌面上某一个文件或文件夹的名称。子目录用完整路径。")
    root = desktop()
    if not root.is_dir():
        raise ValueError("当前读不到桌面。请提供附件或可访问的文件路径。")
    pool = []
    for p in root.iterdir():
        if p.name.startswith(".") or is_link(p):
            continue
        if p.is_dir() if want_dir else p.is_file() and p.suffix.lower() in FORMATS | OTHER_IMAGES:
            pool.append(p)
    def fold(text):
        return unicodedata.normalize("NFC", text).casefold()

    key = fold(name)
    exact = [p for p in pool if fold(p.name) == key]
    candidates = exact or [p for p in pool if not want_dir and fold(p.stem) == key]
    if len(candidates) == 1:
        return candidates[0]
    suggestions = candidates or [p for p in pool if key in fold(p.name)]
    raise ValueError("未找到明确匹配。请指定准确的文件名或文件夹名。" + " 候选：" + "、".join(sorted(p.name for p in suggestions)[:12]))


def gather(args, work):
    scope, skipped = None, []
    if args.input:
        inputs = [Path(x).expanduser() for x in args.input]
    elif args.desktop:
        inputs = [pick(args.desktop)]
    elif args.folder or args.desktop_folder:
        root = pick(args.desktop_folder, True) if args.desktop_folder else Path(args.folder).expanduser()
        if not root.is_dir() or is_link(root):
            raise ValueError("请选择存在的普通文件夹。")
        scope = root.resolve()
        if scope in {Path.home().resolve(), desktop().resolve(), Path(scope.anchor), home().resolve()}:
            raise ValueError("请只选择要处理的图片或指定的商品子文件夹。")
        if work == scope or (scope / ".ecommerce-output").is_file():
            raise ValueError("请选择独立的原图目录。已有成品可通过 --input 指定。")
        inputs = []

        def unreadable(_):
            raise ValueError("部分图片子目录无法读取，清单不完整。")
        for directory, subdirs, names in os.walk(scope, followlinks=False, onerror=unreadable):
            d = Path(directory)
            if d != scope and (d.name.endswith(OUTPUT_SUFFIXES) or (d / ".ecommerce-output").is_file() or d.resolve() in {home().resolve(), work}):
                subdirs[:] = []
                continue
            subdirs[:] = sorted(n for n in subdirs if args.recursive and not n.startswith(".") and not is_link(d / n))
            for name in sorted(names):
                p = d / name
                if name.startswith(".") or p.suffix.lower() not in FORMATS | OTHER_IMAGES:
                    continue
                if is_link(p) or not p.is_file():
                    skipped.append({"name": str(p.relative_to(scope)), "reason": "跳过链接或特殊文件"})
                else:
                    inputs.append(p)
    else:
        raise ValueError("请指定一张图片、附件，或桌面的文件名/文件夹名。")
    if not inputs:
        raise ValueError("没有找到可处理的图片。文件夹默认只读第一层。")
    for p in inputs:
        if not p.is_file() or is_link(p):
            raise ValueError("原图未找到或是链接。请给出可读取的实际文件路径。")
    resolved = [p.resolve() for p in inputs]
    if len(resolved) != len(set(resolved)):
        raise ValueError("原片路径重复。一次只列同一文件一个位置，多版本对比用 --compare。")
    return resolved, scope, skipped


def vision_binary(work):
    if sys.platform != "darwin" or not shutil.which("swift"):
        return None
    root = work / "vision-cache" / "bin"
    ensure_dir(root)
    digest = hashlib.sha256(SCRIPT.read_bytes()).hexdigest()[:16]
    target = root / ("classify-vision-" + digest)
    if target.is_file() and not target.is_symlink() and os.access(target, os.X_OK):
        return target
    compiler = shutil.which("swiftc")
    if not compiler:
        return Path(shutil.which("swift"))
    fd, name = tempfile.mkstemp(dir=root, prefix="compile-")
    os.close(fd)
    temp = Path(name)
    try:
        run = subprocess.run([compiler, "-O", str(SCRIPT), "-o", str(temp)], capture_output=True, timeout=120, env=process_env())
        if run.returncode:
            return Path(shutil.which("swift"))
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    return target


def classify(image, work, binary, mode="classify"):
    if binary is None:
        return {"available": False, "labels": []}
    cache = work / "vision-cache" / "vision"
    ensure_dir(cache)
    digest = hashlib.sha256(SCRIPT.read_bytes() + mode.encode() + image.read_bytes()).hexdigest()
    receipt = cache / (digest + ".json")
    if receipt.is_file() and not receipt.is_symlink():
        try:
            value = json.loads(receipt.read_text("utf8"))
            if isinstance(value, dict) and value.get("available"):
                return value
        except (OSError, ValueError):
            pass
    command = [str(binary)] if binary.name.startswith("classify-vision-") else [str(binary), str(SCRIPT)]
    try:
        if mode == "marks":
            from pictures import image_bytes, opened, on_white, secure_bytes
            with tempfile.TemporaryDirectory(dir=cache, prefix=".vision-") as tmp:
                path = Path(tmp) / "source.png"
                source, _, _ = opened(secure_bytes(image), image.suffix)
                path.write_bytes(image_bytes(on_white(source)))
                run = subprocess.run(command + [mode, str(path)], capture_output=True, timeout=45, env=process_env())
        else:
            run = subprocess.run(command + [mode, str(image)], capture_output=True, timeout=45, env=process_env())
    except (subprocess.SubprocessError, OSError):
        return {"available": False, "labels": []}
    if run.returncode or not run.stdout.strip():
        return {"available": False, "labels": []}
    try:
        data = json.loads(run.stdout)
    except ValueError:
        return {"available": False, "labels": []}
    try:
        from pictures import save_json
        save_json(receipt, data, replace=True)
    except OSError:
        pass
    return data


def mark_hints(rows, work):
    """Flag positions to examine. OCR cannot decide what constitutes branding."""
    from pictures import digest, save_json, secure_bytes
    try:
        binary = vision_binary(work)
    except (OSError, subprocess.SubprocessError):
        binary = None
    matches, missed, scanned = [], [], 0
    seen = {}
    for row in rows:
        key = row["sha256"]
        if binary and key not in seen:
            p = Path(row["path"])
            secure_bytes(p, key)
            seen[key] = classify(p, work, binary, "marks")
            secure_bytes(p, key)
        data = seen.get(key, {})
        if data.get("available") is not True or not isinstance(data.get("regions"), list):
            missed.append(row["index"])
            continue
        scanned += 1
        if data["regions"]:
            matches.append({"id": row["index"], "sha256": key, "regions": data["regions"]})
    report = {"matches": matches, "unavailable": missed,
              "roster": [{"id": r["index"], "sha256": r["sha256"]} for r in rows]}
    path = work / "vision-cache" / "reports" / (digest(report) + ".json")
    save_json(path, report, replace=True)
    return {"status": "ok" if not missed else ("partial" if scanned else "unavailable"),
            "scanned": scanned, "unavailable": len(missed), "possible_marks": len(matches),
            "sample": matches[:5], "report": str(path), "manual_review_required": True,
            "next": "逐处看原图，核实无字缝标、金属铭牌、文字、条码、无字品牌图标、促销贴片和成叠吊牌。检测空白或不可用时仍须目检。"}


def sheet_bundle(files, scope, work, rows=None, zones=()):
    """Hash the ordered absolute source paths, full content and every rendered page."""
    from PIL import Image, ImageDraw, ImageFont
    from pictures import atomic, digest, image_bytes, on_white, opened, save_json, scan, secure_bytes, sha

    if rows is None:
        rows, errors = scan(files, scope)
        if errors:
            return {"available": False, "errors": errors}
    if not rows:
        return {"available": False, "reason": "没有可解码原图"}
    entries = [{k: row[k] for k in ("index", "path", "name", "sha256")} for row in rows]
    key = digest(["zones-v1", entries, zones] if zones else ["contact-v2", entries])
    out = work / "recognition" / key
    mapping = out / "map.json"
    cols, per_page, tw, th, label_h = 5, 25, 220, 240, 36
    if zones:
        cols, per_page, tw, th, label_h = 1, 6, 210 * (1 + len(zones)), 236, 26
    pages = math.ceil(len(entries) / per_page)
    paths = [out / f"sheet-{number:03d}.jpg" for number in range(1, pages + 1)]
    result = {"available": True, "directory": str(out), "pages": pages, "index": str(mapping)}
    if zones:
        result["columns"] = ["original", *zones]
    if mapping.is_file() and not mapping.is_symlink():
        try:
            prior = json.loads(mapping.read_text("utf8"))
            if (isinstance(prior, dict) and prior.get("items") == entries
                    and prior.get("pages") == pages
                    and prior.get("files") == [sha(secure_bytes(p)) for p in paths]):
                return {**result, "reused": True}
        except (OSError, ValueError):
            pass
    ensure_dir(out)
    font = ImageFont.load_default()
    for candidate in ("/System/Library/Fonts/PingFang.ttc", "/System/Library/Fonts/STHeiti Light.ttc",
                      "C:/Windows/Fonts/msyh.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"):
        if Path(candidate).is_file():
            try:
                font = ImageFont.truetype(candidate, 14)
                break
            except OSError:
                continue
    hashes = []
    for page, dest in enumerate(paths):
        chunk = entries[page * per_page:(page + 1) * per_page]
        sheet = Image.new("RGB", (cols * tw, math.ceil(len(chunk) / cols) * th), (238, 238, 238))
        draw = ImageDraw.Draw(sheet)
        for slot, row in enumerate(chunk):
            path = Path(row["path"])
            data = secure_bytes(path, row["sha256"])
            source, _, _ = opened(data, path.suffix)
            im = on_white(source)
            if zones:
                # Keep one complete view and contextual crops. Overlap the grid
                # slightly to show cords, corners, shadows and adjacent material.
                for j, name in enumerate(result["columns"]):
                    if j:
                        gy, gx = divmod(regions.POSITIONS.index(name), 3)
                        cx, cy = (gx + .5) / 3, (gy + .5) / 3
                        bounds = (max(0, round(im.width * (cx - .21))), max(0, round(im.height * (cy - .21))),
                                  min(im.width, max(1, round(im.width * (cx + .21)))),
                                  min(im.height, max(1, round(im.height * (cy + .21)))))
                        part = im.crop(bounds)
                    else:
                        part = im
                    scale = 202 / max(part.size)
                    tile = part.resize(tuple(max(1, round(v * scale)) for v in part.size), Image.Resampling.LANCZOS)
                    sheet.paste(tile, (j * 210 + (210 - tile.width) // 2, slot * th + (210 - tile.height) // 2))
                    draw.text((j * 210 + 6, slot * th + 211), f"{row['index']}  {name}", fill="black", font=font)
                continue
            im.thumbnail((tw - 12, th - label_h - 8))
            x = (slot % cols) * tw + (tw - im.width) // 2
            y = (slot // cols) * th + (th - label_h - im.height) // 2
            sheet.paste(im, (x, y))
            caption = f"{row['index']}  {row['name']}"
            if len(caption) > 27:
                caption = caption[:15] + "..." + caption[-9:]
            pos = ((slot % cols) * tw + 4, (slot // cols) * th + th - label_h + 4)
            try:
                draw.text(pos, caption, fill="black", font=font)
            except UnicodeEncodeError:
                draw.text(pos, str(row["index"]), fill="black", font=font)
        raw = image_bytes(sheet, "JPEG", quality=90)
        atomic(dest, raw, replace=True)
        hashes.append(sha(raw))
    save_json(mapping, {"pages": pages, "items": entries, "files": hashes}, replace=True)
    return {**result, "reused": False}


def recognize(args, work, files, scope):
    items, label_counts, cues = [], Counter(), {}
    unavailable = 0
    if args.vision:
        binary = vision_binary(work)
        for p in files:
            rel = str(p.relative_to(scope)) if scope else p.name
            data = classify(p, work, binary)
            if not data.get("available", bool(data.get("labels"))):
                unavailable += 1
                rows = []
            else:
                rows = sorted(
                    (
                        {"label": row["identifier"], "confidence": round(float(row["confidence"]), 4)}
                        for row in data.get("labels", [])
                        if isinstance(row, dict) and "identifier" in row and "confidence" in row
                    ),
                    key=lambda row: row["confidence"], reverse=True,
                )[:8]
            seen = set()
            for row in rows:
                name = row["label"]
                if name not in seen:
                    label_counts[name] += 1
                    seen.add(name)
                cue = ELEMENT_CUES.get(name)
                if cue and cue not in cues:
                    cues[cue] = {"cue": cue, "examples": []}
                if cue and len(cues[cue]["examples"]) < 5:
                    cues[cue]["examples"].append(rel)
            items.append({"name": rel, "top_labels": rows})
    total = len(files)
    state = "ok"
    if args.vision:
        if not total or unavailable == total:
            state = "unavailable"
            next_step = "本机 Vision 分类不可用。查看联系表目检品类、主体、配件和遮挡后写提示词。"
        elif unavailable:
            state = "partial"
            next_step = "部分图片未取得分类提示。以联系表目检结果为准。"
        else:
            next_step = "标签仅用于提示品类与画面杂物。必须结合联系表确认主体数量和边界，不能据此自动处理。"
    else:
        next_step = "查看联系表及原图细节，核实主体件数、配件、品牌标识、文字、挂牌和遮挡，再选路线。"
    result = {
        "status": state,
        "images": total,
        "analyzed": total,
        "network": False,
        "new_cost_cny": "0.00",
        "vision": bool(args.vision),
        "top_label_hints": [{"label": name, "images": count} for name, count in label_counts.most_common(20)],
        "element_cues": list(cues.values())[:12],
        "next": next_step,
    }
    if args.full:
        result["items"] = items
    return result


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--input", nargs="+", metavar="FILE")
    src.add_argument("--desktop", metavar="NAME")
    src.add_argument("--folder", metavar="DIR")
    src.add_argument("--desktop-folder", metavar="NAME")
    parser.add_argument("--recursive", action="store_true")
    parser.add_argument("--vision", action="store_true", help="可选：本机 macOS Vision 品类/杂物提示（较慢，逐张运行）")
    parser.add_argument("--full", action="store_true", help="输出逐图标签（仅小批疑点）")
    parser.add_argument("--marks", action="store_true", help="macOS 本机提示疑似文字和条码位置，不保存识别内容")
    parser.add_argument("--no-sheets", action="store_true")
    parser.add_argument("--zones", help="额外生成局部联系表。" + regions.HELP)
    parser.add_argument("--work", type=Path)
    args = parser.parse_args(argv)
    try:
        from pictures import digest, save_json, scan
        work = (args.work or home_ok()).expanduser().resolve()
        zones = regions.parse(args.zones)
        if zones and args.no_sheets:
            raise ValueError("局部联系表需要移除 --no-sheets。")
        files, scope, excluded = gather(args, work)
        rows, errors = scan(files, scope)
        errors += excluded
        ensure_dir(work)
        inventory = work / "rosters" / (digest([rows, errors]) + ".json")
        save_json(inventory, {"items": rows, "errors": errors}, replace=True)
        result = recognize(args, work, [Path(row["path"]) for row in rows], scope)
        unique = len({x["sha256"] for x in rows})
        result.update(inventory=str(inventory), images=len(rows) + len(errors), analyzed=len(rows),
                      skipped=len(errors), errors=errors[:50], unique_images=unique, duplicates=len(rows) - unique,
                      images_sent=0)
        if errors:
            result["status"] = "partial" if rows else "error"
            result["next"] = "清单含不可用项，请先核查。未上传，不能将此批标为齐套。"
        elif unique > 1:
            import briefs
            result.update(briefs.template(work, rows))
            result["next"] = result["brief_help"]
        elif unique == 1:
            result["next"] = ("只含一种原片，先核对画面和用户意图。指定处理时，单张用 quick，同图多份用 cutout，"
                              "明确主体、外物和标签。已生成图先 review 或 recover。")
        if args.marks:
            result["marks"] = mark_hints(rows, work)
        if args.no_sheets:
            result["sheets"] = {"available": False, "reason": "已指定 --no-sheets"}
        else:
            result["sheets"] = sheet_bundle(files, scope, work, rows)
            if zones:
                result["zone_sheets"] = sheet_bundle(files, scope, work, rows, zones)
        if args.full and not args.vision:
            result["items"] = rows
    except (OSError, ValueError, ImportError, subprocess.SubprocessError) as exc:
        error = str(exc) if isinstance(exc, ValueError) else "请检查图片、目录权限及 Pillow 依赖。"
        result = {"status": "error", "error": error, "network": False, "images_sent": 0}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return {"ok": 0, "unavailable": 3}.get(result["status"], 2)


if __name__ == "__main__":
    sys.exit(main())
