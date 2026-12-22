#!/usr/bin/env python3
"""Zero-credit local finalize for generated product images.

No network, no paid API, no cutout/matting. It only works on an opaque
white-background generation result:
  1. background normalization: border-connected near-white pixels -> #FFFFFF;
  2. optional alignment to a reference (same batch delivered image): scale and
     translate the generated subject to the reference subject box, then report
     silhouette IoU / centroid drift / area ratio;
  3. export square sizes (subject long edge ~90%, centered) as PNG and JPG;
  4. auto pre-verdict (pass/warn/fail) from the thresholds in
     references/quality.md — a pre-screen only, 6–8x visual review is still required.

Supports a single image (--input one file) or a batch (--input a b c, or
--input-dir DIR with --strip-suffix _gen). Batch prints a compact summary;
use --report to write the full per-item JSON for records.

Exit codes: 0 ok, 2 input/output error (batch with any per-item error returns 2).
JSON is printed to stdout.
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps
from scipy import ndimage

NEAR_WHITE = 232
NEAR_WHITE_TOL = 18
INK_CUT = 244
INK_CHROMA = 14
SMALL_BATCH = 8
MAX_ISSUES = 50


def load_rgb(path):
    with Image.open(path) as raw:
        return np.asarray(ImageOps.exif_transpose(raw).convert("RGB")).astype(np.uint8)


def normalize_background(arr):
    """Set border-connected near-white background pixels to pure white."""
    a = arr.copy()
    mx = a.max(axis=2).astype(np.int16)
    mn = a.min(axis=2).astype(np.int16)
    near = (mn >= NEAR_WHITE) & ((mx - mn) <= NEAR_WHITE_TOL)
    labels, count = ndimage.label(near)
    if count:
        border = set(labels[0, :]) | set(labels[-1, :]) | set(labels[:, 0]) | set(labels[:, -1])
        border.discard(0)
        if border:
            bg = np.isin(labels, np.fromiter(border, dtype=labels.dtype))
            a[bg] = 255
    return a


def ink_mask(arr):
    mx = arr.max(axis=2).astype(np.int16)
    mn = arr.min(axis=2).astype(np.int16)
    mask = (mn < INK_CUT) | ((mx - mn) > INK_CHROMA)
    labels, count = ndimage.label(mask)
    if count:
        sizes = ndimage.sum(mask, labels, index=np.arange(1, count + 1))
        min_area = max(4, (mask.shape[0] * mask.shape[1]) // 20000)
        keep = np.zeros(count + 1, dtype=bool)
        keep[1:] = sizes >= min_area
        mask = keep[labels]
    return mask


def bbox(mask):
    ys, xs = np.where(mask)
    if not len(xs):
        h, w = mask.shape
        return 0, 0, w, h
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def moments(mask):
    ys, xs = np.where(mask)
    if not len(xs):
        return 0.0, 0.0, 0.0
    return float(xs.mean()), float(ys.mean()), float(mask.sum())


def align_to_reference(gen, ref):
    gn = normalize_background(gen)
    rn = normalize_background(ref)
    gmask = ink_mask(gn)
    rmask = ink_mask(rn)
    gx0, gy0, gx1, gy1 = bbox(gmask)
    rx0, ry0, rx1, ry1 = bbox(rmask)
    gw, gh = max(1, gx1 - gx0), max(1, gy1 - gy0)
    rw, rh = max(1, rx1 - rx0), max(1, ry1 - ry0)
    scale = float(np.clip(((rw * rh) / float(gw * gh)) ** 0.5, 0.5, 2.0))
    crop = Image.fromarray(gn[gy0:gy1, gx0:gx1])
    nw, nh = max(1, int(round(gw * scale))), max(1, int(round(gh * scale)))
    resized = np.asarray(crop.resize((nw, nh), Image.Resampling.LANCZOS)).astype(np.uint8)
    canvas = np.full(rn.shape, 255, dtype=np.uint8)
    cx, cy = (rx0 + rx1) // 2, (ry0 + ry1) // 2
    ox, oy = cx - nw // 2, cy - nh // 2
    h, w = canvas.shape[:2]
    sx0, sy0 = max(0, -ox), max(0, -oy)
    dx0, dy0 = max(0, ox), max(0, oy)
    cw = min(nw - sx0, w - dx0)
    ch = min(nh - sy0, h - dy0)
    if cw > 0 and ch > 0:
        canvas[dy0:dy0 + ch, dx0:dx0 + cw] = resized[sy0:sy0 + ch, sx0:sx0 + cw]
    aligned = normalize_background(canvas)
    amask = ink_mask(aligned)
    inter = int((amask & rmask).sum())
    union = int((amask | rmask).sum())
    iou = inter / union if union else 0.0
    acx, acy, aarea = moments(amask)
    rcx, rcy, rarea = moments(rmask)
    drift = float(((acx - rcx) ** 2 + (acy - rcy) ** 2) ** 0.5)
    return aligned, {
        "iou": round(iou, 4),
        "centroid_drift_px": round(drift, 2),
        "area_ratio": round(aarea / rarea, 4) if rarea else None,
        "scale": round(scale, 4),
        "reference_bbox": [rx0, ry0, rx1, ry1],
        "generated_bbox_aligned": [int(v) for v in bbox(amask)],
        "reference_size": [int(rn.shape[1]), int(rn.shape[0])],
    }


def fit_canvas(arr, size, long_ratio=0.9):
    a = normalize_background(arr)
    mask = ink_mask(a)
    x0, y0, x1, y1 = bbox(mask)
    pad = 2
    x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
    x1, y1 = min(a.shape[1], x1 + pad), min(a.shape[0], y1 + pad)
    crop = Image.fromarray(a[y0:y1, x0:x1])
    target_long = max(1, int(round(size * long_ratio)))
    s = target_long / float(max(crop.width, crop.height))
    nw, nh = max(1, int(round(crop.width * s))), max(1, int(round(crop.height * s)))
    if nw > size or nh > size:
        s *= min(size / nw, size / nh)
        nw, nh = max(1, int(round(crop.width * s))), max(1, int(round(crop.height * s)))
    resized = crop.resize((nw, nh), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (size, size), (255, 255, 255))
    canvas.paste(resized, ((size - nw) // 2, (size - nh) // 2))
    out = normalize_background(np.asarray(canvas).astype(np.uint8))
    return out


def isolated_islands(arr, limit=5):
    """Report ink components that are NOT connected to the main subject.

    They are kept (never auto-deleted) because a product can legitimately have
    detached parts (charms, lids, straps); the list lets a reviewer spot stray
    fragments left by generation, e.g. around transparent-background outputs.
    """
    mask = ink_mask(arr)
    labels, count = ndimage.label(mask)
    if count <= 1:
        return {"count": 0, "items": []}
    sizes = ndimage.sum(mask, labels, index=np.arange(1, count + 1))
    main = int(np.argmax(sizes)) + 1
    items = []
    for idx in range(1, count + 1):
        if idx == main:
            continue
        comp = labels == idx
        ys, xs = np.where(comp)
        items.append({
            "area": int(sizes[idx - 1]),
            "bbox": [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1],
        })
    items.sort(key=lambda row: -row["area"])
    return {"count": len(items), "main_area": int(sizes[main - 1]), "items": items[:limit]}


def white_summary(arr):
    corners = [
        arr[:8, :8].reshape(-1, 3), arr[:8, -8:].reshape(-1, 3),
        arr[-8:, :8].reshape(-1, 3), arr[-8:, -8:].reshape(-1, 3),
    ]
    corner_means = [round(float(c.mean()), 2) for c in corners]
    pure = int((arr == 255).all(axis=2).sum())
    return {
        "corner_means": corner_means,
        "pure_white_ratio": round(pure / float(arr.shape[0] * arr.shape[1]), 4),
        "background_ffffff": all(m == 255.0 for m in corner_means),
    }


def save_image(arr, out_dir, name, jpg, overwrite):
    png = out_dir / f"{name}.png"
    if png.exists() and not overwrite:
        raise FileExistsError(f"输出已存在：{png}。如需覆盖请加 --overwrite。")
    Image.fromarray(arr).save(png)
    row = {"png": str(png)}
    if jpg:
        j = out_dir / f"{name}.jpg"
        Image.fromarray(arr).save(j, quality=95, subsampling=0)
        row["jpg"] = str(j)
    return row


def save_outputs(arr, out_dir, stem, sizes, jpg, overwrite):
    outputs = []
    for size in sizes:
        out = fit_canvas(arr, size)
        row = {"size": size}
        row.update(save_image(out, out_dir, f"{stem}_{size}", jpg, overwrite))
        outputs.append(row)
    return outputs


def auto_verdict(metrics, white, islands):
    """Rule-based pre-screen aligned with references/quality.md thresholds.

    Returns (verdict, reasons). Pre-screen only: 6–8x visual review (labels,
    hanging tags, fringe/texture) is always required before delivery.
    """
    fails, warns = [], []
    if not white.get("background_ffffff"):
        fails.append("background_not_ffffff")
    if metrics:
        iou = metrics.get("iou")
        if iou is not None:
            if iou < 0.95:
                fails.append(f"iou<0.95:{iou}")
            elif iou < 0.98:
                warns.append(f"iou<0.98:{iou}")
        ar = metrics.get("area_ratio")
        if ar is not None:
            if ar < 0.88 or ar > 1.15:
                fails.append(f"area_ratio_out_of_range:{ar}")
            elif ar < 0.95 or ar > 1.05:
                warns.append(f"area_ratio_off_1:{ar}")
        drift = metrics.get("centroid_drift_px")
        if drift is not None and drift > 3:
            warns.append(f"centroid_drift_px>3:{drift}")
    if (islands or {}).get("count", 0) > 0:
        warns.append(f"isolated_islands:{islands['count']}")
    verdict = "fail" if fails else ("warn" if warns else "pass")
    return verdict, fails + warns


def output_paths(out_dir, stem, sizes, jpg):
    paths = []
    for size in sizes:
        paths.append(out_dir / f"{stem}_{size}.png")
        if jpg:
            paths.append(out_dir / f"{stem}_{size}.jpg")
    return paths


def check_conflicts(out_dir, stem, sizes, jpg, overwrite):
    conflicts = [p for p in output_paths(out_dir, stem, sizes, jpg) if p.exists()]
    if conflicts and not overwrite:
        raise FileExistsError("输出已存在（加 --overwrite 才覆盖）：" + ", ".join(str(p) for p in conflicts[:3]))


def run_one(gen_path, out_dir, stem, sizes_req, jpg, overwrite, ref_path=None):
    out_dir.mkdir(parents=True, exist_ok=True)
    gen = load_rgb(gen_path)
    if ref_path is not None:
        ref = load_rgb(ref_path)
        base, metrics = align_to_reference(gen, ref)
        ref_size = [int(ref.shape[1]), int(ref.shape[0])]
        default_sizes = [max(ref.shape[0], ref.shape[1])]
    else:
        base = normalize_background(gen)
        metrics = None
        ref_size = None
        default_sizes = [1088, 1600]
    if ref_path is not None and not sizes_req:
        out_size = max(base.shape[0], base.shape[1])
        check_conflicts(out_dir, stem, [out_size], jpg, overwrite)
        row = {"size": out_size}
        row.update(save_image(base, out_dir, f"{stem}_{out_size}", jpg, overwrite))
        outputs = [row]
    else:
        sizes = list(sizes_req) if sizes_req else default_sizes
        check_conflicts(out_dir, stem, sizes, jpg, overwrite)
        outputs = save_outputs(base, out_dir, stem, sizes, jpg, overwrite)
    islands = isolated_islands(base)
    white = white_summary(base)
    verdict, reasons = auto_verdict(metrics, white, islands)
    return {
        "outputs": outputs,
        "reference_size": ref_size,
        "reference_metrics": metrics,
        "white": white,
        "isolated_islands": islands,
        "review_note": (
            "检测到未与主体连通的独立块：对照原图确认是独立小件（保留）还是生成残片（返工/剔除），确认前不要交付。"
            if islands["count"] else None
        ),
        "auto_verdict": verdict,
        "auto_reasons": reasons,
    }


def parse_sizes(raw):
    if not raw:
        return None
    sizes = [int(x.strip()) for x in raw.split(",") if x.strip()]
    if not sizes or any(s < 256 or s > 4096 for s in sizes):
        raise ValueError("--sizes 需为 256–4096 的整数，逗号分隔。")
    return list(dict.fromkeys(sizes))


def derive_stem(path, strip_suffix):
    stem = path.stem
    if strip_suffix and stem.endswith(strip_suffix):
        stem = stem[:-len(strip_suffix)]
    return stem or path.stem


def collect_inputs(args):
    inputs = list(args.input or [])
    if args.input_dir:
        d = args.input_dir.expanduser()
        if not d.is_dir():
            raise ValueError(f"找不到输入目录：{d}")
        pats = [p.strip() for p in (args.pattern or "*.png,*.jpg,*.jpeg").split(",") if p.strip()]
        picked = []
        for pat in pats:
            picked.extend(sorted(d.glob(pat)))
        for f in picked:
            if f.is_file() and f not in inputs:
                inputs.append(f)
    for p in inputs:
        if not p.is_file():
            raise ValueError(f"找不到输入图：{p}")
    return inputs


def run_batch(args, inputs, sizes_req):
    stems, seen = [], {}
    for inp in inputs:
        stem = derive_stem(inp, args.strip_suffix)
        if stem in seen:
            raise ValueError(f"输出文件名冲突：{seen[stem]} 与 {inp} 都生成 {stem}_*（可改名或用 --strip-suffix）。")
        seen[stem] = inp
        stems.append((inp, stem))
    out_sizes = sizes_req or [1088, 1600]
    conflicts = []
    for _, stem in stems:
        conflicts.extend(p for p in output_paths(args.out_dir, stem, out_sizes, args.jpg) if p.exists())
    if conflicts and not args.overwrite:
        raise FileExistsError("输出已存在（加 --overwrite 才覆盖）：" + ", ".join(str(p) for p in conflicts[:3]))

    items, compact, issues, errors = [], [], [], []
    counts = {"pass": 0, "warn": 0, "fail": 0}
    for inp, stem in stems:
        try:
            res = run_one(inp, args.out_dir, stem, sizes_req, args.jpg, args.overwrite, ref_path=None)
        except (OSError, ValueError, FileExistsError) as exc:
            errors.append({"input": str(inp), "error": str(exc)})
            continue
        v = res["auto_verdict"]
        counts[v] += 1
        row = {
            "input": str(inp), "stem": stem,
            "auto_verdict": v, "auto_reasons": res["auto_reasons"],
            "outputs": [r["png"] for r in res["outputs"]],
            "outputs_jpg": [r["jpg"] for r in res["outputs"] if r.get("jpg")],
            "white_ok": res["white"]["background_ffffff"],
            "isolated_islands": res["isolated_islands"]["count"],
            "review_note": res["review_note"],
        }
        compact.append(row)
        items.append({"input": str(inp), "stem": stem, **res})
        if v != "pass":
            issues.append(row)

    report = None
    if args.report:
        rp = args.report.expanduser()
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps({
            "total": len(inputs), "pass": counts["pass"], "warn": counts["warn"],
            "fail": counts["fail"], "errors": errors, "items": items,
        }, ensure_ascii=False, indent=2), "utf8")
        report = str(rp)

    result = {
        "status": "ok" if not errors else "partial",
        "mode": "batch",
        "total": len(inputs),
        "pass": counts["pass"], "warn": counts["warn"], "fail": counts["fail"],
        "errors": len(errors),
        "issues_total": len(issues),
        "issues": issues[:MAX_ISSUES],
        "error_items": errors[:MAX_ISSUES],
        "report": report,
        "auto_verdict_note": "auto_verdict 仅为自动预筛；标签/挂牌文字与流苏/纹理仍需 6–8x 目检（references/quality.md）。",
        "new_credits": "0", "network": False, "images_sent": 0, "cutout_applied": False,
    }
    if len(inputs) <= SMALL_BATCH:
        result["items"] = compact
    else:
        result["sample"] = compact[:3]
    result = {k: v for k, v in result.items() if v is not None}
    return result, (0 if not errors else 2)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--input", nargs="+", type=Path, help="生成结果图（白底）；给多张即走批量模式")
    parser.add_argument("--input-dir", type=Path, help="批量：处理该目录下匹配 --pattern 的图片")
    parser.add_argument("--pattern", default="*.png,*.jpg,*.jpeg", help="--input-dir 的文件模式，逗号分隔（默认 *.png,*.jpg,*.jpeg）")
    parser.add_argument("--strip-suffix", help="从输入文件名去掉该后缀作为输出名（如 _gen）")
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--reference", type=Path, help="同批参考成品（仅单图模式；用于对齐并输出 IoU/漂移指标）")
    parser.add_argument("--sizes", help="逗号分隔输出尺寸；单图给了 reference 又省略时按参考图尺寸输出，否则默认 1088,1600")
    parser.add_argument("--stem", help="输出文件名前缀，默认用输入文件名（仅单图模式）")
    parser.add_argument("--jpg", action="store_true", help="同时输出质量 95 的白底 JPG")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--report", type=Path, help="批量：把完整逐图结果写入该 JSON 文件（留痕用）")
    args = parser.parse_args()
    try:
        sizes_req = parse_sizes(args.sizes)
        inputs = collect_inputs(args)
        if not inputs:
            raise ValueError("没有可处理的输入图片（给 --input 或 --input-dir）。")
        batch = bool(args.input_dir) or len(inputs) > 1
        if batch:
            if args.reference:
                raise ValueError("批量模式不支持 --reference（仅单图对齐参考）；批量按 --sizes 统一规格输出。")
            if args.stem:
                raise ValueError("批量模式不支持 --stem（输出名由输入文件名派生）。")
            result, code = run_batch(args, inputs, sizes_req)
        else:
            inp = inputs[0]
            if args.reference and not args.reference.is_file():
                raise ValueError(f"找不到参考图：{args.reference}")
            stem = args.stem or inp.stem
            res = run_one(inp, args.out_dir, stem, sizes_req, args.jpg, args.overwrite, ref_path=args.reference)
            result = {"status": "ok", **res, "new_credits": "0", "network": False,
                      "images_sent": 0, "cutout_applied": False, "manual_review_required": True}
            code = 0
    except (OSError, ValueError, FileExistsError) as exc:
        result = {"status": "error", "error": str(exc), "new_credits": "0", "network": False}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
