#!/usr/bin/env python3
"""Local scarf/towel subject isolation and sewn-label text cleanup.

Vision classification/OCR uses macOS Vision. Pixel work uses optional Pillow,
NumPy and SciPy. No network or paid API is used by this module.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

SCRIPT = Path(__file__).with_name("scarf_vision.swift")
SCARF_VERSION = 14


def ensure(path):
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    except (FileExistsError, PermissionError):
        if not path.is_dir():
            raise


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dependency_report(missing, vision_ready):
    packages = [{"PIL": "Pillow", "numpy": "NumPy", "scipy": "SciPy"}.get(name, name) for name in missing]
    command = "python3 -m pip install Pillow NumPy SciPy" if missing else None
    if missing:
        next_step = (
            "围巾/毛巾模式缺少 Python 依赖：" + "、".join(packages)
            + "。经用户同意后运行 install_command，再执行 setup 复检；普通抠图不受影响。"
        )
    elif not vision_ready:
        next_step = "围巾/毛巾模式需要 macOS 及可用的 Swift/Vision，请检查系统和命令行开发者工具；普通抠图不受影响。"
    else:
        next_step = "围巾/毛巾模式的本地依赖与 Swift/Vision 均已就绪。"
    return {
        "ready": not missing and vision_ready,
        "pixel_ready": not missing,
        "missing": list(missing),
        "missing_packages": packages,
        "vision_ready": vision_ready,
        "install_command": command,
        "next": next_step,
    }


def dependencies():
    missing = []
    for name in ("PIL", "numpy", "scipy"):
        try:
            __import__(name)
        except ImportError:
            missing.append(name)
    return dependency_report(missing, sys.platform == "darwin" and bool(shutil.which("swift")))


def vision_binary(work):
    if sys.platform != "darwin" or not shutil.which("swift"):
        return None
    root = work / "scarf-cache" / "bin"
    ensure(root)
    digest = hashlib.sha256(SCRIPT.read_bytes()).hexdigest()[:16]
    target = root / ("scarf-vision-" + digest)
    if target.exists():
        return target
    compiler = shutil.which("swiftc")
    if not compiler:
        return Path(shutil.which("swift"))
    fd, name = tempfile.mkstemp(dir=root, prefix="compile-")
    os.close(fd)
    temp = Path(name)
    try:
        run = subprocess.run(
            [compiler, "-O", str(SCRIPT), "-o", str(temp)],
            capture_output=True,
            timeout=120,
        )
        if run.returncode:
            return Path(shutil.which("swift"))
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    return target


def vision(mode, image, work):
    image = Path(image).resolve()
    cache = work / "scarf-cache" / "vision"
    ensure(cache)
    key = hashlib.sha256((mode + ":" + sha(SCRIPT) + ":" + sha(image)).encode()).hexdigest()
    receipt = cache / (key + ".json")
    if receipt.exists():
        return json.loads(receipt.read_bytes())
    binary = vision_binary(work)
    if binary is None:
        return {"available": False, "lines": [], "labels": []}
    command = [str(binary)] if binary.name.startswith("scarf-vision-") else [str(binary), str(SCRIPT)]
    run = subprocess.run(command + [mode, str(image)], capture_output=True, timeout=120)
    if run.returncode or not run.stdout.strip():
        return {"available": False, "lines": [], "labels": []}
    data = json.loads(run.stdout)
    receipt.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
    return data


def classify(image, work):
    data = vision("classify", image, work)
    labels = {
        row["identifier"]: float(row["confidence"])
        for row in data.get("labels", [])
        if isinstance(row, dict) and "identifier" in row
    }
    scarf = labels.get("scarf", 0)
    textile = max(labels.get("textile", 0), labels.get("clothing", 0))
    # Conservative auto-routing: low scores stay in the ordinary workflow.
    matched = scarf >= 0.045 and textile >= 0.04
    return {
        "matched": matched,
        "scarf_confidence": round(scarf, 5),
        "textile_confidence": round(textile, 5),
        "eyeglasses_confidence": round(labels.get("eyeglasses", 0), 5),
        "available": data.get("available", True) and bool(labels),
    }


def _boxes_for_rotation(lines, rotation, tile_width, tile_height, scale, offset):
    points = []
    mapped = []
    for row in lines:
        bx, by = float(row["x"]), float(row["y"])
        bw, bh = float(row["width"]), float(row["height"])
        if rotation == 0:
            rw, rh = tile_width * scale, tile_height * scale
        else:
            rw, rh = tile_height * scale, tile_width * scale
        x0, x1 = bx * rw, (bx + bw) * rw
        y0, y1 = (1 - by - bh) * rh, (1 - by) * rh
        if rotation == 0:
            box = (x0 / scale, y0 / scale, x1 / scale, y1 / scale)
        elif rotation == 90:
            box = (
                (tile_width * scale - y1) / scale,
                x0 / scale,
                (tile_width * scale - y0) / scale,
                x1 / scale,
            )
        elif rotation == 180:
            box = (
                (tile_width * scale - x1) / scale,
                (tile_height * scale - y1) / scale,
                (tile_width * scale - x0) / scale,
                (tile_height * scale - y0) / scale,
            )
        else:
            box = (
                y0 / scale,
                (tile_height * scale - x1) / scale,
                y1 / scale,
                (tile_height * scale - x0) / scale,
            )
        ox, oy = offset
        box = (box[0] + ox, box[1] + oy, box[2] + ox, box[3] + oy)
        mapped.append({"box": box, "text": row.get("text", "")})
        x0, y0, x1, y1 = box
        points.extend([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
    return points, mapped


def _inpaint(rgb, mask):
    import numpy as np
    from scipy import sparse
    from scipy.sparse.linalg import factorized

    h, w = mask.shape
    ys, xs = np.where(mask)
    count = len(xs)
    if not count:
        return rgb
    if count > 35000:
        raise ValueError("Text mask is too large for safe automatic cleanup.")
    index = -np.ones((h, w), dtype=np.int32)
    index[ys, xs] = np.arange(count)
    rows, cols, data = [], [], []
    rhs = np.zeros((count, 3))
    neighbours = [(-1, 0), (1, 0), (0, -1), (0, 1)]
    for k, (y, x) in enumerate(zip(ys, xs)):
        rows.append(k)
        cols.append(k)
        data.append(4)
        for dy, dx in neighbours:
            yy, xx = y + dy, x + dx
            if 0 <= yy < h and 0 <= xx < w and mask[yy, xx]:
                rows.append(k)
                cols.append(int(index[yy, xx]))
                data.append(-1)
            elif 0 <= yy < h and 0 <= xx < w:
                rhs[k] += rgb[yy, xx]
    matrix = sparse.csr_matrix((data, (rows, cols)), shape=(count, count))
    solve = factorized(matrix.tocsc())
    out = rgb.copy()
    for channel in range(3):
        out[ys, xs, channel] = solve(rhs[:, channel])
    return out


def remove_label_text(rgb, alpha, image_path, work):
    import numpy as np
    from PIL import Image, ImageDraw
    from scipy import ndimage as ndi
    from scipy.spatial import ConvexHull

    h, w = alpha.shape
    mask_alpha = alpha > 24
    if not mask_alpha.any():
        return rgb, {"text_regions": 0, "ocr_lines": 0, "ocr_sheets": 0, "text_pixels": 0}
    ys, xs = np.where(mask_alpha)
    left, right = max(0, int(xs.min()) - 20), min(w, int(xs.max()) + 21)
    top, bottom = max(0, int(ys.min()) - 20), min(h, int(ys.max()) + 21)
    visible = Image.fromarray(
        np.dstack([np.clip(rgb, 0, 255).astype("uint8"), alpha.astype("uint8")]), "RGBA"
    )
    white = Image.new("RGBA", visible.size, "white")
    white.alpha_composite(visible)
    source = white.convert("RGB")
    region_image = Image.new("L", (w, h), 0)
    all_lines = []
    # One enlarged tile per Vision request is intentional: grouped sheets were
    # downscaled by the recognizer and missed tiny sewn-label text. Content and
    # script caches prevent repeat calls for unchanged work. The cleaned alpha
    # is part of the cache identity, so a reviewed accessory mask cannot reuse
    # OCR from pixels that have since been removed.
    tile_size, stride, scale = 320, 280, 4
    positions = set()
    for y in range(top, max(top + 1, bottom), stride):
        for x in range(left, max(left + 1, right), stride):
            x0 = max(0, min(x, w - tile_size))
            y0 = max(0, min(y, h - tile_size))
            positions.add((x0, y0))
    positions = sorted(positions, key=lambda p: (p[1], p[0]))
    tiles = []
    for x0, y0 in positions:
        tile = Image.new("RGB", (tile_size, tile_size), "white")
        crop = source.crop((x0, y0, min(w, x0 + tile_size), min(h, y0 + tile_size)))
        tile.paste(crop, (0, 0))
        tiles.append(tile)
    temp = work / "scarf-cache" / "ocr-images"
    ensure(temp)
    gutter = 32
    cell = tile_size * scale + gutter * 2
    sheet_size = cell
    groups = [[index] for index in range(len(tiles))]
    grouped = {index: [] for index in range(len(tiles))}
    source_key = sha(image_path)
    alpha_key = hashlib.sha256(alpha.tobytes()).hexdigest()
    ocr_sheets = 0
    for group in groups:
        for rotation in (0, 90, 180, 270):
            sheet = Image.new("RGB", (sheet_size, sheet_size), "white")
            for slot, index in enumerate(group):
                rotated = tiles[index].rotate(rotation, expand=True).resize(
                    (tile_size * scale, tile_size * scale), Image.Resampling.LANCZOS
                )
                px = (slot % 2) * cell + gutter
                py = (slot // 2) * cell + gutter
                sheet.paste(rotated, (px, py))
            layout = {
                "version": SCARF_VERSION,
                "source": source_key,
                "alpha": alpha_key,
                "positions": [positions[index] for index in group],
                "tile_size": tile_size,
                "scale": scale,
                "gutter": gutter,
                "rotation": rotation,
            }
            key = hashlib.sha256(
                json.dumps(layout, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            sheet_path = temp / (key + ".png")
            if not sheet_path.exists():
                sheet.save(sheet_path)
            result = vision("ocr", sheet_path, work)
            ocr_sheets += 1
            if result.get("available") is False:
                raise ValueError("系统文字识别不可用，已停止围巾模式，未输出未清理标签的图片。")
            sw, sh = sheet.size
            for row in result.get("lines", []):
                gx0 = float(row["x"]) * sw
                gx1 = (float(row["x"]) + float(row["width"])) * sw
                gy0 = (1 - float(row["y"]) - float(row["height"])) * sh
                gy1 = (1 - float(row["y"])) * sh
                col = min(1, max(0, int((gx0 + gx1) / 2 // cell)))
                line_row = min(1, max(0, int((gy0 + gy1) / 2 // cell)))
                slot = line_row * 2 + col
                if slot >= len(group):
                    continue
                index = group[slot]
                lx0 = gx0 - col * cell - gutter
                lx1 = gx1 - col * cell - gutter
                ly0 = gy0 - line_row * cell - gutter
                ly1 = gy1 - line_row * cell - gutter
                side = tile_size * scale
                if lx1 < 0 or ly1 < 0 or lx0 > side or ly0 > side:
                    continue
                local = {
                    "x": lx0 / side,
                    "y": 1 - ly1 / side,
                    "width": (lx1 - lx0) / side,
                    "height": (ly1 - ly0) / side,
                    "text": row.get("text", ""),
                }
                points, mapped = _boxes_for_rotation(
                    [local], rotation, tile_size, tile_size, scale, positions[index]
                )
                grouped[index].extend(points)
                all_lines.extend(mapped)
    for points in grouped.values():
        if len(points) < 3:
            continue
        hull = ConvexHull(np.array(points))
        polygon = [points[i] for i in hull.vertices]
        tile_region = Image.new("L", (w, h), 0)
        ImageDraw.Draw(tile_region).polygon(polygon, fill=255)
        region_image = Image.fromarray(
            np.maximum(np.array(region_image), np.array(tile_region)), "L"
        )
    region = np.array(region_image) > 0
    region = ndi.binary_dilation(region, structure=np.ones((3, 3)), iterations=3)
    region &= mask_alpha
    if not region.any():
        return rgb, {
            "text_regions": 0,
            "ocr_lines": len(all_lines),
            "ocr_sheets": ocr_sheets,
            "text_pixels": 0,
        }
    # Use the OCR interior (not its expanded surroundings) to estimate the
    # label colour. Only matching connected pixels may participate in inpaint.
    candidate = ndi.binary_dilation(region, structure=np.ones((3, 3)), iterations=2)
    median_colour = np.median(rgb[region], axis=0)
    colour_distance = np.linalg.norm(rgb - median_colour, axis=2)
    surface = candidate & (colour_distance < 50)
    surface_labels, _ = ndi.label(surface, structure=np.ones((3, 3)))
    keep = np.unique(surface_labels[region & (surface_labels > 0)])
    if len(keep):
        surface = np.isin(surface_labels, keep)
        surface = ndi.binary_closing(surface, structure=np.ones((3, 3)), iterations=2)
        surface = ndi.binary_fill_holes(surface)
        region &= surface
    luma = rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114
    mask = np.zeros((h, w), dtype=bool)
    labels, count = ndi.label(region, structure=np.ones((3, 3)))
    for index in range(1, count + 1):
        item = labels == index
        if item.sum() < 12:
            continue
        median = float(np.median(luma[item]))
        deviation = np.abs(luma - median)
        threshold = 30 if median < 130 else 45
        mask |= item & (deviation > threshold)
    mask = ndi.binary_dilation(mask, structure=np.ones((3, 3)), iterations=1) & region
    if os.environ.get("ECOMMERCE_SCARF_DEBUG"):
        debug = np.array(source).copy()
        debug[region] = debug[region] * 0.45 + np.array([255, 0, 0]) * 0.55
        debug[mask] = debug[mask] * 0.25 + np.array([0, 0, 255]) * 0.75
        debug_path = work / "scarf-cache" / ("debug-" + sha(image_path) + ".png")
        Image.fromarray(debug.astype("uint8"), "RGB").save(debug_path)
    cleaned = _inpaint(rgb, mask)
    return cleaned, {
        "text_regions": int(count),
        "ocr_lines": len(all_lines),
        "ocr_sheets": ocr_sheets,
        "text_pixels": int(mask.sum()),
        "text_samples": sorted({row["text"] for row in all_lines if row["text"]})[:12],
    }


def select_subject(rgba):
    import numpy as np
    from scipy import ndimage as ndi

    h, w = rgba.shape[:2]
    alpha = rgba[:, :, 3].astype(np.float32)
    border = np.concatenate([alpha[0], alpha[-1], alpha[:, 0], alpha[:, -1]])
    transparent_master = alpha.min() < 128 and float(np.median(border)) < 16
    if not transparent_master:
        distance = np.max(255 - rgba[:, :, :3].astype(np.float32), axis=2)
        white_alpha = np.clip((distance - 8) * 255 / 32, 0, 255)
        alpha = np.minimum(alpha, white_alpha)
    foreground = alpha > 24
    labels, count = ndi.label(foreground, structure=np.ones((3, 3)))
    areas = np.bincount(labels.ravel())
    areas[0] = 0
    if not len(areas) or areas.max() < 100:
        raise ValueError("No clear scarf subject was found.")
    main = int(areas.argmax())
    main_area = int(areas[main])
    other_large = [i for i in range(1, count + 1) if i != main and areas[i] >= 120]
    ambiguous = any(areas[i] > main_area * 0.65 for i in other_large)
    opened = ndi.binary_opening(foreground, structure=np.ones((3, 3)), iterations=2)
    open_labels, open_count = ndi.label(opened, structure=np.ones((3, 3)))
    open_areas = np.bincount(open_labels.ravel())
    open_areas[0] = 0
    touching = False
    if open_count:
        open_main = int(open_areas.argmax())
        for i in range(1, open_count + 1):
            if i == open_main or open_areas[i] < max(500, main_area * 0.006):
                continue
            # Multiple substantial islands inside one original component may be
            # a tag touching the scarf. Never guess which fabric pixels to cut.
            overlap = np.unique(labels[open_labels == i])
            if main in overlap:
                touching = True
    cleaned = alpha.copy()
    # Low-alpha JPEG / white-background noise outside the selected foreground
    # must not survive as a faint outline of a removed tag or accessory.
    cleaned[labels == 0] = 0
    removed = []
    distance = ndi.distance_transform_edt(labels != main)
    for i in range(1, count + 1):
        if i == main:
            continue
        component = labels == i
        area = int(areas[i])
        keep_fringe = area < 120 and float(distance[component].min()) <= 6
        if not keep_fringe:
            cleaned[component] = 0
            if area >= 120:
                ys, xs = np.where(component)
                removed.append(
                    {
                        "area": area,
                        "bbox": [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1],
                    }
                )
    needs_review = ambiguous or touching
    report = {
        "subject_area": main_area,
        "removed_components": removed,
        "ambiguous_multiple_subjects": ambiguous,
        "touching_accessory_needs_review": touching,
        "needs_review": needs_review,
    }
    rgba[:, :, 3] = np.clip(cleaned, 0, 255).astype("uint8")
    return rgba, report


def process(image, output, report_path, work, accessory_mask=None):
    from PIL import Image
    import numpy as np

    image = Path(image).resolve()
    output = Path(output).resolve()
    report_path = Path(report_path).resolve()
    ensure(work)
    rgba = np.array(Image.open(image).convert("RGBA"))
    reviewed_pixels = 0
    if accessory_mask:
        matte = Image.open(accessory_mask).convert("L")
        if matte.size != (rgba.shape[1], rgba.shape[0]):
            raise ValueError("Accessory mask must have the same image dimensions.")
        selected = np.array(matte) > 0
        reviewed_pixels = int(selected.sum())
        if not reviewed_pixels or reviewed_pixels * 2 > selected.size:
            raise ValueError("Accessory mask is empty or covers too much of the image.")
        rgba[selected, 3] = 0
    semantics = classify(image, work)
    rgba, subject = select_subject(rgba)
    if (
        not accessory_mask
        and semantics.get("eyeglasses_confidence", 0) >= 0.2
        and not subject["removed_components"]
    ):
        subject["needs_review"] = True
        subject["unresolved_eyeglasses"] = True
    report = {
        "scarf_version": SCARF_VERSION,
        "input": str(image),
        "classification": semantics,
        "subject": subject,
        "reviewed_accessory_pixels": reviewed_pixels,
        "network": False,
        "new_credits": "0",
    }
    if not subject["needs_review"]:
        rgb, text = remove_label_text(rgba[:, :, :3].astype(np.float32), rgba[:, :, 3], image, work)
        rgba[:, :, :3] = np.clip(rgb, 0, 255).astype("uint8")
        report["label_text"] = text
        ensure(output.parent)
        Image.fromarray(rgba, "RGBA").save(output)
        report["output"] = str(output)
        report["status"] = "ready_for_review"
    else:
        report["status"] = "needs_review"
    ensure(report_path.parent)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--accessory-mask", type=Path)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--classify", action="store_true")
    parser.add_argument("--doctor", action="store_true")
    args = parser.parse_args()
    if args.doctor:
        result = dependencies()
    elif args.classify:
        result = classify(args.input, args.work)
    else:
        if not args.input or not args.output or not args.report:
            parser.error("--input, --output and --report are required for processing")
        result = process(args.input, args.output, args.report, args.work, args.accessory_mask)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result.get("status") == "needs_review" else 0


if __name__ == "__main__":
    sys.exit(main())
