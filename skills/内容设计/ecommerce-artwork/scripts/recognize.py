#!/usr/bin/env python3
"""Local zero-credit product preflight: contact sheets + optional macOS Vision label hints.

Recognition is advisory. Confirm the product, main subjects, detached parts,
foreign accessories, occlusion and background visibly before writing generation
prompts. No image is uploaded or modified by this script.
"""

import argparse
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

FORMATS = {".jpg", ".jpeg", ".png", ".webp"}
OTHER_IMAGES = {".heic", ".heif", ".bmp", ".tif", ".tiff", ".svg", ".avif", ".gif", ".jfif", ".psd", ".raw"}
OUTPUT_SUFFIXES = ("-生成结果", "-美化结果", "-抠图结果")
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
        return Path(os.environ["ECOMMERCE_ARTWORK_HOME"]).expanduser().resolve()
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


def desktop():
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
    key = name.casefold()
    exact = [p for p in pool if p.name.casefold() == key]
    candidates = exact or [p for p in pool if not want_dir and p.stem.casefold() == key]
    if len(candidates) == 1:
        return candidates[0]
    suggestions = candidates or [p for p in pool if key in p.name.casefold()]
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
        inputs = []
        for directory, subdirs, names in os.walk(scope, followlinks=False):
            d = Path(directory)
            if d != scope and (d.name.endswith(OUTPUT_SUFFIXES) or d.resolve() in {home().resolve(), work}):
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
    return [p.resolve() for p in inputs], scope, skipped


def vision_binary(work):
    if sys.platform != "darwin" or not shutil.which("swift"):
        return None
    root = work / "vision-cache" / "bin"
    ensure_dir(root)
    digest = hashlib.sha256(SCRIPT.read_bytes()).hexdigest()[:16]
    target = root / ("classify-vision-" + digest)
    if target.exists():
        return target
    compiler = shutil.which("swiftc")
    if not compiler:
        return Path(shutil.which("swift"))
    fd, name = tempfile.mkstemp(dir=root, prefix="compile-")
    os.close(fd)
    temp = Path(name)
    try:
        run = subprocess.run([compiler, "-O", str(SCRIPT), "-o", str(temp)], capture_output=True, timeout=120)
        if run.returncode:
            return Path(shutil.which("swift"))
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    return target


def classify(image, work, binary):
    if binary is None:
        return {"available": False, "labels": []}
    cache = work / "vision-cache" / "vision"
    ensure_dir(cache)
    digest = hashlib.sha256((str(SCRIPT).encode() + str(SCRIPT.stat().st_mtime_ns).encode() + image.read_bytes())).hexdigest()
    receipt = cache / (digest + ".json")
    if receipt.exists():
        try:
            return json.loads(receipt.read_text("utf8"))
        except (OSError, ValueError):
            pass
    command = [str(binary)] if binary.name.startswith("classify-vision-") else [str(binary), str(SCRIPT)]
    try:
        run = subprocess.run(command + ["classify", str(image)], capture_output=True, timeout=45)
    except (subprocess.SubprocessError, OSError):
        return {"available": False, "labels": []}
    if run.returncode or not run.stdout.strip():
        return {"available": False, "labels": []}
    try:
        data = json.loads(run.stdout)
    except ValueError:
        return {"available": False, "labels": []}
    try:
        receipt.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
    except OSError:
        pass
    return data


def sheet_bundle(files, scope, work):
    try:
        from PIL import Image, ImageDraw, ImageFont, ImageOps
    except ImportError:
        return {"available": False, "reason": "Pillow 未安装，直接目检原图缩略图即可"}
    entries = []
    for p in files:
        st = p.stat()
        entries.append([str(p.relative_to(scope) if scope else p.name), st.st_size, st.st_mtime_ns])
    signature = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:8]
    key = hashlib.sha256(json.dumps(entries, ensure_ascii=False).encode()).hexdigest()[:16] + "-" + signature
    out = work / "recognition" / key
    mapping = out / "map.json"
    if mapping.is_file():
        try:
            prior = json.loads(mapping.read_text("utf8"))
            if len(prior.get("items", [])) == len(files) and all(
                Path(row["path"]).is_file() for row in prior["items"][:1]
            ):
                return {
                    "available": True, "directory": str(out), "pages": prior["pages"],
                    "index": str(mapping), "reused": True,
                }
        except (OSError, ValueError):
            pass
    ensure_dir(out)
    font = ImageFont.load_default()
    for candidate in (
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/STHeiti Light.ttc",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    ):
        if Path(candidate).is_file():
            try:
                font = ImageFont.truetype(candidate, 14)
                break
            except OSError:
                pass
    cols, rows, tw, th, label_h = 5, 5, 220, 240, 36
    per_page = cols * rows
    items = []
    pages = math.ceil(len(files) / per_page)
    for page in range(pages):
        chunk = files[page * per_page:(page + 1) * per_page]
        row_count = max(1, math.ceil(len(chunk) / cols))
        sheet = Image.new("RGB", (cols * tw, row_count * th), (238, 238, 238))
        draw = ImageDraw.Draw(sheet)
        for slot, p in enumerate(chunk):
            idx = page * per_page + slot + 1
            rel = str(p.relative_to(scope)) if scope else p.name
            items.append({"index": idx, "path": str(p), "name": rel})
            try:
                with Image.open(p) as raw:
                    im = ImageOps.exif_transpose(raw).convert("RGB")
                    im.thumbnail((tw - 12, th - label_h - 8))
                    x = (slot % cols) * tw + (tw - im.width) // 2
                    y = (slot // cols) * th + 4 + (th - label_h - 8 - im.height) // 2
                    sheet.paste(im, (x, y))
            except Exception:
                pass
            caption = f"{idx} {p.name}"
            if len(caption) > 34:
                caption = caption[:31] + "..."
            draw.text(
                ((slot % cols) * tw + 4, (slot // cols) * th + th - label_h + 4),
                caption, fill=(0, 0, 0), font=font,
            )
        sheet.save(out / f"sheet-{page + 1:03d}.jpg", quality=88)
    mapping.write_text(json.dumps({"pages": pages, "items": items}, ensure_ascii=False, indent=2), encoding="utf8")
    return {"available": True, "directory": str(out), "pages": pages, "index": str(mapping), "reused": False}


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
            next_step = "本机 Vision 分类不可用；查看联系表目检品类、主体、配件和遮挡后写提示词。"
        elif unavailable:
            state = "partial"
            next_step = "部分图片未取得分类提示；以联系表目检结果为准。"
        else:
            next_step = "标签仅用于提示品类与画面杂物；必须结合联系表确认主体数量和边界，不能据此自动处理。"
    else:
        next_step = "未启用 Vision 分类；请查看联系表目检品类、主体、配件与文字/挂牌位置，再写生成提示词。"
    result = {
        "status": state,
        "images": total,
        "analyzed": total,
        "network": False,
        "new_credits": "0",
        "vision": bool(args.vision),
        "top_label_hints": [{"label": name, "images": count} for name, count in label_counts.most_common(20)],
        "element_cues": list(cues.values())[:12],
        "next": next_step,
    }
    if args.full:
        result["items"] = items
    return result


def main():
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
    parser.add_argument("--no-sheets", action="store_true")
    parser.add_argument("--work", type=Path)
    args = parser.parse_args()
    work = (args.work or home_ok()).expanduser().resolve()
    ensure_dir(work)
    try:
        files, scope, excluded = gather(args, work)
    except ValueError as exc:
        print(json.dumps({"error": str(exc), "network": False}, ensure_ascii=False, indent=2))
        return 2
    result = recognize(args, work, files, scope)
    if args.no_sheets:
        result["sheets"] = {"available": False, "reason": "已指定 --no-sheets"}
    else:
        try:
            result["sheets"] = sheet_bundle(files, scope, work)
        except OSError as exc:
            result["sheets"] = {"available": False, "reason": "联系表生成失败：" + type(exc).__name__}
    result["skipped"] = len(excluded)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] != "unavailable" else 3


if __name__ == "__main__":
    sys.exit(main())
