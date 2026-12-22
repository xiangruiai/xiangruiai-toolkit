#!/usr/bin/env python3
"""Local white-background export and file-by-file pre-screen. Never calls a service.

Pass/warn are candidates for manual review. Exit 2 on failed pre-screen,
incomplete batch, invalid input or output error. Originals are read-only.
"""

import argparse
from collections import Counter
from fnmatch import fnmatchcase
import io
import json
import os
from pathlib import Path
import sys

import numpy as np
from PIL import Image, ImageOps
from scipy import ndimage

if __package__:
    from . import pictures
else:
    import pictures

SMALL_BATCH = 8
MAX_ISSUES = 50
DEFAULT_SIZES = (1088, 1600)
LOCAL = {"new_cost_cny": "0.00", "network": False, "images_sent": 0, "cutout_applied": False}
REVIEW = {"manual_review_required": True, "delivery_ready": False}


def _on_white(rgba):
    return np.asarray(pictures.on_white(rgba))


def _read(path):
    im, _, _ = pictures.opened(pictures.secure_bytes(path), Path(path).suffix)
    if im.mode == "RGBA" and im.getchannel("A").getextrema()[0] < 255:
        return _on_white(im), im
    return np.asarray(im.convert("RGB")), None


def load_rgb(path):
    return _read(path)[0]


def _perimeter(a):
    return np.concatenate((a[0], a[-1], a[1:-1, 0], a[1:-1, -1]))


def _prepare(rgb, rgba=None):
    """Return an RGB candidate and its *uncropped* support for geometry.

    A supplied alpha is authoritative, including completely white parts and
    barely visible edges. For opaque inputs, only a flat near-white frame is
    evidence of a backdrop. Never treat a range of nearby tones as removable.
    """
    if rgba is not None:
        return rgb, np.asarray(rgba.getchannel("A")) > 0
    color = rgb[0, 0]
    if (color.min() >= 246 and color.min() != 255
            and int(color.max()) - int(color.min()) <= 6
            and np.all(_perimeter(rgb) == color)):
        exact = np.all(rgb == color, axis=2)
        seed = np.zeros_like(exact)
        seed[0] = seed[-1] = True
        seed[:, 0] = seed[:, -1] = True
        exterior = ndimage.binary_propagation(seed, mask=exact)
        # Preserve white products bordering a gray field. Enclosed highlights
        # and white holes, on the other hand, never touch the exterior.
        white = rgb.min(axis=2) == 255
        if not white.any() or not np.any(white & ndimage.binary_dilation(exterior)):
            out = rgb.copy()
            out[exterior] = 255
            return out, ~exterior
    return rgb, rgb.min(axis=2) != 255


def _faint_edge_shade(lo, pale, tones, drift, window, base):
    """Allow a narrow, gradually fading exterior shadow, never a light panel."""
    # A studio shadow is darker than the border and small relative to actual
    # dark material. Reject isolated light pieces, bright patches and stripes.
    strong = lo < 225
    if (drift.sum() > min(lo.size * .02, strong.sum() * .05)
            or np.any(tones[drift] > base) or np.any(tones[drift] < base - 5)):
        return False
    near = ndimage.maximum_filter(strong, size=4 * window + 1)
    if not near[drift].all():
        return False
    # Check touching half-window means in both directions. A sharp step to
    # another almost-white surface can be a fabric edge. Leave it untouched.
    half = window // 2
    zone = ndimage.maximum_filter(drift, size=2 * window + 1)
    valid = zone & ndimage.minimum_filter(pale, size=half)
    local = ndimage.uniform_filter(lo.astype(np.float32), size=half)
    for values, mask in ((local, valid), (local.T, valid.T)):
        pairs = mask[half:] & mask[:-half]
        if not pairs.any() or np.any(np.abs(values[half:] - values[:-half])[pairs] >= 3):
            return False
    return True


def _generated_canvas(rgb):
    """Normalize only a measured, already white studio field. Never infer alpha.

    Use just the tinted noise of a white generated canvas as evidence. If the
    outer strip, foreground contrast or pale panels are ambiguous, preserve
    the original candidate for review instead of recropping a dark accent.
    """
    lo = rgb.min(axis=2)
    spread = rgb.max(axis=2) - lo
    frame = _perimeter(lo)
    if np.all(_perimeter(rgb) == rgb[0, 0]):
        prepared = _prepare(rgb)
        reason = "unverified_studio_background" if _perimeter(prepared[1]).any() else None
        return prepared, reason
    base = float(np.median(frame))
    if (base < 250 or frame.min() < 244 or _perimeter(spread).max() > 8
            or min(lo.shape) < 64):
        return _prepare(rgb), "unverified_studio_background"
    floor = max(244, min(248, int(np.percentile(frame, 1)) - 6))
    pale = (lo >= floor) & (spread <= 8)
    if not _perimeter(pale).all() or np.count_nonzero(lo < 225) < lo.size * .035:
        return _prepare(rgb), "ambiguous_pale_foreground"
    # Solid pale panels are unsafe even when a central logo/stripe is dark.
    n = max(9, min(lo.shape) // 14)
    uniform = (ndimage.minimum_filter(lo, size=n) == ndimage.maximum_filter(lo, size=n))
    flat_patches = uniform & pale
    # A handful of uniform windows can occur in the quiet margin of a PNG.
    # Guard solid product faces, including very pale parts beside dark print.
    if np.count_nonzero(flat_patches) > max(4, int(lo.size * .0001)):
        return _prepare(rgb), "ambiguous_pale_foreground"
    # A lightly textured pale product can be connected to a lighter wall.
    # Detect broad changes in its local mean before removing that entire region.
    window = max(9, min(lo.shape) // 40)
    continuous = ndimage.minimum_filter(pale, size=window)
    tones = ndimage.uniform_filter(lo.astype(np.float32), size=window)
    drift = continuous & (np.abs(tones - base) > 2.75)
    # Include open holes or fringe gaps only where they resemble the border.
    labels, n = ndimage.label(pale)
    if np.count_nonzero(drift) > max(4, lo.size * .0001):
        if (not np.all(labels[drift] == labels[0, 0])
                or not _faint_edge_shade(lo, pale, tones, drift, window, base)):
            return _prepare(rgb), "ambiguous_pale_foreground"
    weights = np.bincount(labels.ravel())
    sums = np.bincount(labels.ravel(), weights=lo.ravel())
    means = sums / np.maximum(weights, 1)
    background = (weights >= 5) & (np.abs(means - base) <= 2.5)
    background[0] = False
    white_field = background[labels]
    if not _perimeter(white_field).all():
        return _prepare(rgb), "unverified_studio_background"
    out = rgb.copy()
    out[white_field] = 255
    return (out, out.min(axis=2) < 255), "studio_white_normalized"


def normalize_background(arr):
    return _prepare(arr)[0]


def ink_mask(arr):
    """Measurement only. This noise filter must never drive cropping or erasure."""
    minimum = arr.min(axis=2)
    visible = minimum < 255
    strong = minimum < 245
    # Reject faint ringing smaller than a JPEG block when measuring a mixed
    # scene. Purely pale subjects have no dark anchor and keep their support.
    if np.count_nonzero(strong) != np.count_nonzero(visible):
        strong |= ndimage.grey_opening(visible & ~strong, size=8 if strong.any() else 3, mode="constant")
    return strong


def bbox(mask):
    xs = np.flatnonzero(mask.any(axis=0))
    if not xs.size:
        return None
    ys = np.flatnonzero(mask.any(axis=1))
    return [int(xs[0]), int(ys[0]), int(xs[-1]) + 1, int(ys[-1]) + 1]


def moments(mask):
    counts = mask.sum(axis=0)
    area = int(counts.sum())
    if not area:
        return None, None, 0
    x = np.arange(mask.shape[1]) @ counts
    y = np.arange(mask.shape[0]) @ mask.sum(axis=1)
    return float(x / area), float(y / area), area


def _compare(mask, ref_mask, scale):
    """Both inputs are on the exact same final pixel grid."""
    cx, cy, area = moments(mask)
    rx, ry, ref_area = moments(ref_mask)
    inter = int(np.count_nonzero(mask & ref_mask))
    union = area + ref_area - inter
    drift = ((cx - rx)**2 + (cy - ry)**2)**0.5 if area and ref_area else None
    return {
        "iou": round(inter / union, 6) if union else 0.0,
        "centroid_drift_px": round(drift, 3) if drift is not None else None,
        "area_ratio": round(area / ref_area, 6) if ref_area else None,
        "scale": round(scale, 6),
        "reference_bbox": bbox(ref_mask),
        "generated_bbox_aligned": bbox(mask),
        "reference_size": list(ref_mask.shape[::-1]),
    }


def _layout(box, canvas, target=None, long_ratio=.9, anchor=None):
    """One uniform transform, anchored to the reference or centered on white."""
    w, h = canvas
    x0, y0, x1, y1 = box
    gw, gh = x1 - x0, y1 - y0
    fx = fy = .5
    if target is not None:
        rx0, ry0, rx1, ry1 = target
        # Use like-for-like silhouette measurements to align JPEGs. Preserve
        # all pixels outside the measured anchor, including tiny accessories.
        ax0, ay0, ax1, ay1 = anchor or box
        fx, fy = ((ax0 + ax1) / 2 - x0) / gw, ((ay0 + ay1) / 2 - y0) / gh
        scale = (((rx1 - rx0) * (ry1 - ry0)) / ((ax1 - ax0) * (ay1 - ay0))) ** .5
        cx, cy = (rx0 + rx1) / 2, (ry0 + ry1) / 2
    else:
        scale = long_ratio * min(w / gw, h / gh)
        cx, cy = w / 2, h / 2
    # Keep every part in frame even when the reference has a different shape.
    scale = min(scale, w / gw, h / gh)
    nw, nh = max(1, round(gw * scale)), max(1, round(gh * scale))
    left = max(0, min(w - nw, round(cx - nw * fx)))
    top = max(0, min(h - nh, round(cy - nh * fy)))
    return (nw, nh), (left, top), scale


def _render(rgb, support, canvas, target=None, long_ratio=.9, rgba=None):
    box = bbox(support)
    out = Image.new("RGBA", canvas) if rgba is not None else Image.new("RGB", canvas, "white")
    expected = Image.new("L", canvas, 0)
    if box is None:
        return out, np.asarray(expected) > 0, 0.0
    anchor = bbox(ink_mask(rgb)) if target is not None and rgba is None else box
    dims, offset, scale = _layout(box, canvas, target, long_ratio, anchor)
    x0, y0, x1, y1 = box
    crop = rgba.crop(box) if rgba is not None else Image.fromarray(rgb[y0:y1, x0:x1])
    out.paste(crop.resize(dims, Image.Resampling.BICUBIC), offset)
    shape = Image.fromarray(support[y0:y1, x0:x1]).convert("L")
    expected.paste(shape.resize(dims, Image.Resampling.BILINEAR), offset)
    return out, np.asarray(expected) >= 128, scale


def _reference_frame(ref, canvas):
    if ref.shape == canvas[::-1]:
        return ref
    # Scale the complete reference frame. Never refit its subject to 90%.
    frame = ImageOps.pad(Image.fromarray(ref).convert("L"), canvas,
                         method=Image.Resampling.BILINEAR, color=0)
    return np.asarray(frame) >= 128


def align_to_reference(gen, ref):
    rgb, support = _prepare(gen)
    reference = ink_mask(normalize_background(ref))
    out, _, scale = _render(rgb, support, ref.shape[:2][::-1], bbox(reference))
    return np.asarray(out), _compare(ink_mask(np.asarray(out)), reference, scale)


def fit_canvas(arr, size, long_ratio=.9):
    return np.asarray(_render(*_prepare(arr), (size, size), long_ratio=long_ratio)[0])


def _islands(mask, limit):
    labels, n = ndimage.label(mask)
    if n <= 1:
        return {"count": 0, "items": [], "main_area": int(np.count_nonzero(mask))}
    areas = np.bincount(labels.ravel())
    # Suppress only tiny speckles in the report. All pixels remain in the file.
    ids = np.flatnonzero(areas[1:] >= max(4, min(32, mask.size // 20000))) + 1
    if len(ids) < 2:
        return {"count": 0, "items": [], "main_area": int(areas[1:].max())}
    order = ids[np.argsort(-areas[ids])]
    items = []
    # No unbounded list of boxes on a noisy high-resolution input.
    selected = order[1:limit + 1]
    lookup = np.zeros(n + 1, dtype=labels.dtype)
    lookup[selected] = np.arange(1, len(selected) + 1)
    for i, (ys, xs) in zip(selected, ndimage.find_objects(lookup[labels])):
        items.append({"area": int(areas[i]), "bbox": [xs.start, ys.start, xs.stop, ys.stop]})
    return {"count": len(ids) - 1, "main_area": int(areas[order[0]]), "items": items}


def isolated_islands(arr, limit=5):
    return _islands(ink_mask(arr), limit)


def white_summary(arr):
    corners = [arr[:8, :8], arr[:8, -8:], arr[-8:, :8], arr[-8:, -8:]]
    edge_nonwhite = int(np.count_nonzero(_perimeter(arr).min(axis=1) != 255))
    pixels = arr.shape[0] * arr.shape[1]
    nonwhite = int(np.count_nonzero(arr.min(axis=2) != 255))
    return {
        "corner_means": [round(float(c.mean()), 2) for c in corners],
        "pure_white_ratio": round(1 - nonwhite / pixels, 6),
        "nonwhite_pixels": nonwhite,
        "edge_nonwhite_pixels": edge_nonwhite,
        "background_ffffff": edge_nonwhite == 0 and all(bool(np.all(c == 255)) for c in corners),
        "scope": "perimeter_and_corners",
    }


def _result(fails, warns):
    return ("fail" if fails else "warn" if warns else "pass"), fails + warns


def _screen_content(rgb, support, main_area):
    """Check before any crop/upscale as well as after decoding each output."""
    box = bbox(support)
    if box is None:
        return "fail", ["empty_subject"]
    count = int(np.count_nonzero(support))
    x0, y0, x1, y1 = box
    if (count < max(9, support.size * .001) or min(x1 - x0, y1 - y0) < 3
            or main_area < max(4, support.size * .0001)):
        return "fail", ["near_empty_subject"]
    if count == support.size and all(a == b for a, b in Image.fromarray(rgb).getextrema()):
        return "fail", ["uniform_image"]
    warns = []
    if count < .005 * support.size:
        warns.append("small_subject")
    if np.count_nonzero(rgb.min(axis=2) < 245) < .2 * count:
        warns.append("low_contrast")
    if _perimeter(support).any():
        warns.append("subject_or_background_at_frame")
    return _result([], warns)


def auto_verdict(metrics, white, islands):
    """Rule-based pre-screen aligned with references/quality.md thresholds.

    Pre-screen only. Compare the original with the output before delivery.
    Use a separate zoom check for selected regions or unresolved concerns.
    """
    fails, warns = [], []
    if not white.get("background_ffffff"):
        fails.append("background_not_ffffff")
    if white.get("nonwhite_pixels") == 0:
        fails.append("empty_subject")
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
    return _result(fails, warns)


def _aggregate(checks):
    severity = {"pass": 0, "warn": 1, "fail": 2}
    verdict = max((v for v, _ in checks), key=severity.get)
    reasons = list(dict.fromkeys(reason for _, rs in checks for reason in rs))
    return {"auto_verdict": verdict, "auto_reasons": reasons}


def _check_file(path, fmt, expected, reference, scale, source, rendered, encoded_sha):
    """Reopen the exact bytes saved, including JPEG compression and each size."""
    cutout = fmt == "transparent"
    alpha_summary = None
    data = pictures.secure_bytes(path)
    with Image.open(io.BytesIO(data)) as saved:
        saved.load()
        if (saved.format != ("JPEG" if fmt == "jpg" else "PNG")
                or saved.mode != ("RGBA" if cutout else "RGB") or saved.size != expected.shape[::-1]):
            raise ValueError(f"成品格式、色彩模式或尺寸异常 {path}")
        if cutout:
            alpha = np.asarray(saved.getchannel("A"))
            if not np.array_equal(alpha, np.asarray(rendered.getchannel("A"))):
                raise ValueError(f"透明度与底稿不符 {path}")
            alpha_summary = {"min": int(alpha.min()), "max": int(alpha.max()),
                             "partial_pixels": int(np.count_nonzero((alpha > 0) & (alpha < 255)))}
            rgb = _on_white(saved)
            mask = alpha > 0
        else:
            rgb = np.asarray(saved)
            mask = ink_mask(rgb)
    white, islands = white_summary(rgb), _islands(mask, 5)
    metrics = _compare(mask, reference, scale) if reference is not None else None
    decisions = [(source["auto_verdict"], source["auto_reasons"]),
                 _screen_content(rgb, mask, islands["main_area"]), auto_verdict(metrics, white, islands)]
    observed_sha = pictures.sha(data)
    if observed_sha != encoded_sha:
        decisions.append(("fail", ["export_checksum_mismatch"]))
    if islands["count"] < source["isolated_islands"]["count"]:
        decisions.append(("warn", ["possible_missing_detached_parts"]))
    if fmt != "jpg":
        white_render = _on_white(rendered) if rendered.mode == "RGBA" else np.asarray(rendered)
        if not np.array_equal(rgb, white_render):
            decisions.append(("fail", ["lossless_export_mismatch"]))
    # The target silhouette is projected from the original support, not from a
    # thresholded final file. Missing a pale body but retaining a mark must fail.
    area = int(np.count_nonzero(expected))
    coverage = np.count_nonzero(mask & expected) / area if area else 0
    if coverage < .8:
        decisions.append(("fail", ["subject_loss"]))
    elif coverage < .95:
        decisions.append(("warn", ["possible_subject_loss"]))
    return {
        "dimensions": list(rgb.shape[:2][::-1]),
        "sha256": observed_sha, "bytes": len(data),
        "white": white, "isolated_islands": islands,
        "reference_metrics": metrics,
        "subject_coverage": round(coverage, 6),
        **({"alpha": alpha_summary, "white_composited": True} if cutout else {}),
        **_aggregate(decisions),
    }


def _key(path):
    return pictures.canon(path.resolve())


def _inode(path):
    info = path.stat()
    return info.st_dev, info.st_ino


def _preflight(paths, protected, overwrite):
    """Check aliases and *all* destinations before the first write."""
    source_paths = {_key(p) for p in protected}
    source_ids = {_inode(p) for p in protected}
    seen = set()
    for path in paths:
        key = _key(path)
        if key in source_paths or (path.exists() and _inode(path) in source_ids):
            raise ValueError(f"禁止覆盖输入图或参考图 {path}")
        if key in seen:
            raise ValueError(f"输出路径冲突 {path}")
        seen.add(key)
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f"输出必须为普通文件 {path}")
        if path.exists() and not overwrite:
            raise FileExistsError(f"输出已存在 {path}，如需覆盖请加 --overwrite")
        if any(p.exists() and not p.is_dir() for p in path.parents):
            raise ValueError(f"输出目录不可用 {path.parent}")


def save_image(arr, out_dir, name, jpg, overwrite, transparent_image=None, hashes=None, *, jpg_only=False):
    paths = {} if jpg_only else {"png": out_dir / f"{name}.png"}
    if jpg:
        paths["jpg"] = out_dir / f"{name}.jpg"
    if transparent_image is not None:
        paths["transparent"] = (out_dir / f"{name}_transparent.png").absolute()
    _preflight(paths.values(), [], overwrite)

    def write(fmt, data):
        if hashes is not None:
            hashes[fmt] = pictures.sha(data)
        pictures.atomic(paths[fmt], data, replace=overwrite)

    im = Image.fromarray(arr)
    if not jpg_only:
        write("png", pictures.image_bytes(im))
    if jpg:
        write("jpg", pictures.image_bytes(im, "JPEG", quality=95, subsampling=0))
    if transparent_image is not None:
        write("transparent", pictures.image_bytes(transparent_image))
    return {fmt: str(path) for fmt, path in paths.items()}


def output_paths(out_dir, stem, sizes, jpg, transparent=False, *, jpg_only=False):
    if not stem or stem in (".", "..") or "/" in stem or "\\" in stem:
        raise ValueError("输出文件前缀应是单个文件名")
    if jpg_only and not jpg:
        raise ValueError("仅交付 JPG 时必须启用 JPG 输出。")
    suffixes = ([] if jpg_only else [".png"]) + ([".jpg"] if jpg else []) + (["_transparent.png"] if transparent else [])
    return [out_dir / f"{stem}_{size}{suffix}" for size in sizes for suffix in suffixes]


def _quantity_hint(mask, requested):
    # Touching items may share a region. Count foreground only AFTER removing
    # verified backdrop noise. Never erase pixels or infer SKU identity here.
    labels, count = ndimage.label(mask)
    areas = np.bincount(labels.ravel())[1:] if count else np.array([])
    regions = int(np.count_nonzero(areas > max(4, mask.sum() * min(.09, .4 / requested))))
    if regions != requested:
        return f"check_quantity:expected={requested},regions={regions}"
    return None


def run_one(gen_path, out_dir, stem, sizes_req, jpg, overwrite, ref_path=None, *, transparent=False,
            generated=False, expected_count=None, jpg_only=False):
    gen_path, out_dir = Path(gen_path), Path(out_dir)
    protected = [gen_path]
    ref = ref_size = None
    if ref_path is not None:
        protected.append(Path(ref_path))
        ref_rgb, ref_rgba = _read(ref_path)
        normalized, ref_support = _prepare(ref_rgb, ref_rgba)
        ref = ref_support if ref_rgba is not None else ink_mask(normalized)
        ref_size = list(ref.shape[::-1])
    sizes = list(sizes_req or ([max(ref_size)] if ref_size else DEFAULT_SIZES))
    _preflight(output_paths(out_dir, stem, sizes, jpg, transparent, jpg_only=jpg_only), protected, overwrite)
    rgb, rgba = _read(gen_path)
    if transparent and rgba is None:
        raise ValueError("导出透明稿需要带实际透明度的底稿，不能从白底图推测透明通道")
    reason = None
    if generated and rgba is None:
        (rgb, support), reason = _generated_canvas(rgb)
    else:
        rgb, support = _prepare(rgb, rgba)
    source_islands = _islands(support, 5)
    source = {
        "dimensions": list(rgb.shape[:2][::-1]), "bbox": bbox(support),
        "has_transparency": rgba is not None, "isolated_islands": source_islands,
        **_aggregate([_screen_content(rgb, support, source_islands["main_area"])]),
    }
    if expected_count:
        measured = np.asarray(rgba.getchannel("A")) >= 96 if rgba is not None else ink_mask(rgb)
        quantity = _quantity_hint(measured, expected_count)
        if quantity:
            source.update(_aggregate([(source["auto_verdict"], source["auto_reasons"]), ("warn", [quantity])]))
    if reason:
        severity = "warn" if reason == "studio_white_normalized" else "fail"
        source.update(_aggregate([(source["auto_verdict"], source["auto_reasons"]), (severity, [reason])]))
    outputs = []
    for size in sizes:
        canvas = tuple(ref_size) if ref_size and not sizes_req else (size, size)
        reference = _reference_frame(ref, canvas) if ref is not None else None
        target = bbox(reference) if reference is not None else None
        rendered, expected, scale = _render(rgb, support, canvas, target, rgba=rgba)
        out = _on_white(rendered) if rgba is not None else np.asarray(rendered)
        hashes = {}
        paths = save_image(out, out_dir, f"{stem}_{size}", jpg, overwrite,
                           rendered if transparent else None, hashes, jpg_only=jpg_only)
        checks = {fmt: _check_file(path, fmt, expected, reference, scale, source, rendered, hashes[fmt])
                  for fmt, path in paths.items()}
        primary = checks["jpg" if jpg_only else "png"]
        status = _aggregate([(c["auto_verdict"], c["auto_reasons"]) for c in checks.values()])
        outputs.append({"size": size, **paths, "checks": checks, **primary, **status})
    # Metrics refer to the primary exported file. No other size/format
    # can silently inherit its verdict or be ignored by the aggregate.
    status = _aggregate([(r["auto_verdict"], r["auto_reasons"]) for r in outputs])
    first = outputs[0]
    isolated = source_islands["count"] or any(
        c["isolated_islands"]["count"] for o in outputs for c in o["checks"].values())
    return {
        "source": source,
        "outputs": outputs,
        "reference_size": ref_size,
        "reference_metrics": first["reference_metrics"],
        "white": first["white"],
        "isolated_islands": first["isolated_islands"],
        "review_note": "对照原图核对分离小件和残片，逐个确认后再交付。" if isolated else None,
        **status, **REVIEW,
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
    inputs = dict.fromkeys(p.expanduser() for p in args.input or [])
    if args.input_dir:
        root = args.input_dir
        if not root.is_dir():
            raise ValueError(f"找不到输入目录 {root}")
        pats = [p.strip().casefold() for p in args.pattern.split(",") if p.strip()]
        # A leading **/ also matches zero directories, as in Path.glob.
        pats += [p[3:] for p in pats if p.startswith("**/")]
        dest = args.out_dir.resolve()
        if dest == root.resolve():
            raise ValueError("批量输出目录应与输入目录分开，避免重复处理成品")
        def walk_error(exc):
            raise exc
        for base, subdirs, names in os.walk(root, onerror=walk_error):
            base = Path(base)
            subdirs[:] = sorted(d for d in subdirs if (base / d).resolve() != dest) if args.recursive else []
            for name in sorted(names):
                file = base / name
                rel = file.relative_to(root).as_posix().casefold()
                if any(fnmatchcase(rel if "/" in p else name.casefold(), p) for p in pats):
                    if file.is_symlink() and root.resolve() not in file.resolve().parents:
                        raise ValueError(f"输入链接指向目录之外 {file}")
                    inputs[file] = None
    for p in inputs:
        if not p.is_file():
            raise ValueError(f"找不到输入图 {p}")
    return list(inputs)


def _batch_paths(args, inputs):
    rows = []
    for inp in inputs:
        rel = inp.relative_to(args.input_dir) if args.input_dir and args.input_dir in inp.parents else Path(inp.name)
        folder = args.out_dir / rel.parent
        if args.out_dir.resolve() not in (folder.resolve(), *folder.resolve().parents):
            raise ValueError(f"输出子目录指向目标之外 {folder}")
        stem = derive_stem(inp, args.strip_suffix)
        rows.append((inp, rel, folder, stem))
    counts = Counter(_key(folder / stem) for _, _, folder, stem in rows)
    seen = set()
    for inp, rel, folder, stem in rows:
        if counts[_key(folder / stem)] > 1:
            stem += "__" + inp.suffix.lstrip(".").lower()
        unique = stem
        index = 1
        while _key(folder / unique) in seen:
            index += 1
            unique = f"{stem}__{index}"
        seen.add(_key(folder / unique))
        yield inp, rel, folder, unique


def _report(path, result, overwrite):
    if path:
        pictures.save_json(path, result, replace=overwrite)


def run_batch(args, inputs, sizes_req):
    plans = list(_batch_paths(args, inputs))
    paths = [p for _, _, folder, stem in plans
             for p in output_paths(folder, stem, sizes_req or DEFAULT_SIZES, args.jpg, args.transparent)]
    if args.report:
        paths.append(args.report)
    _preflight(paths, inputs, args.overwrite)

    items, compact, issues, errors = [], [], [], []
    counts = {"pass": 0, "warn": 0, "fail": 0}
    for inp, rel, folder, stem in plans:
        source = {"input": str(inp), "relative_input": rel.as_posix(), "stem": stem}
        try:
            res = run_one(inp, folder, stem, sizes_req, args.jpg, args.overwrite, transparent=args.transparent, generated=args.generated)
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            error = {**source, "error": str(exc), **REVIEW}
            errors.append(error)
            issues.append(error)
            continue
        v = res["auto_verdict"]
        counts[v] += 1
        files = [c for o in res["outputs"] for c in o["checks"].values()]
        row = {
            **source, "auto_verdict": v, "auto_reasons": res["auto_reasons"],
            "outputs": [r["png"] for r in res["outputs"]],
            "outputs_jpg": [r["jpg"] for r in res["outputs"] if r.get("jpg")],
            "outputs_transparent": [r["transparent"] for r in res["outputs"] if r.get("transparent")],
            "white_ok": all(f["white"]["background_ffffff"] for f in files),
            "isolated_islands": max(f["isolated_islands"]["count"] for f in files),
            "review_note": res["review_note"], **REVIEW,
        }
        compact.append(row)
        items.append({**source, **res})
        if v != "pass":
            issues.append(row)
    bad = len(errors) + counts["fail"]
    result = {
        "status": "failed" if bad == len(inputs) else "partial" if bad else "ok",
        "mode": "batch", "total": len(inputs), **counts,
        "errors": len(errors), "issues_total": len(issues),
        "issues": issues[:MAX_ISSUES], "error_items": errors[:MAX_ISSUES],
        "auto_verdict_note": "仅为数值预筛，所有候选均需对照原图放大 6–8x 目检。",
        **LOCAL, **REVIEW,
    }
    if args.report:
        result["report"] = str(args.report)
        _report(args.report, {**result, "errors": errors, "items": items}, args.overwrite)
    if len(inputs) <= SMALL_BATCH:
        result["items"] = compact
    else:
        result["sample"] = compact[:3]
    return result, 2 if bad else 0


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--input", nargs="+", type=Path, help="候选白底图或透明底稿，可用多张")
    parser.add_argument("--input-dir", type=Path, help="按相对目录处理候选图片")
    parser.add_argument("--pattern", default="*.png,*.jpg,*.jpeg,*.webp", help="文件模式，逗号分隔，不区分大小写")
    parser.add_argument("--recursive", action=argparse.BooleanOptionalAction, default=True, help="默认递归，--no-recursive 仅顶层")
    parser.add_argument("--strip-suffix", help="输出名去掉指定后缀，如 _gen")
    parser.add_argument("--out-dir", required=True, type=Path, help="候选输出目录，交付前须复核")
    parser.add_argument("--reference", type=Path, help="单图模式下的同批参考成品，按其完整画幅对齐")
    parser.add_argument("--sizes", help="逗号分隔的方图尺寸，省略时沿用参考图原始画幅或默认 1088,1600")
    parser.add_argument("--stem", help="单图模式下的输出文件名前缀")
    parser.add_argument("--jpg", action="store_true", help="同时输出质量 95 的白底 JPG")
    parser.add_argument("--transparent", action="store_true", help="从透明底稿同步输出同画幅透明 PNG")
    parser.add_argument("--generated", action="store_true", help="仅为已生成白底的候选图校正白场噪点")
    parser.add_argument("--overwrite", action="store_true", help="允许覆盖已有输出，原图和参考图除外")
    parser.add_argument("--report", type=Path, help="完整逐文件预筛报告 JSON")
    args = parser.parse_args()
    try:
        for field in ("input_dir", "out_dir", "reference", "report"):
            if getattr(args, field):
                setattr(args, field, getattr(args, field).expanduser())
        sizes_req = parse_sizes(args.sizes)
        inputs = collect_inputs(args)
        if not inputs:
            raise ValueError("没有可处理的输入图片，请给 --input 或 --input-dir")
        if args.report and args.report.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
            raise ValueError("报告路径不能是图片文件")
        if args.input_dir or len(inputs) > 1:
            if args.reference or args.stem:
                raise ValueError("批量模式不支持 --reference 或 --stem")
            result, code = run_batch(args, inputs, sizes_req)
        else:
            inp = inputs[0]
            if args.reference and not args.reference.is_file():
                raise ValueError(f"找不到参考图 {args.reference}")
            if args.report:
                _preflight([args.report], inputs + ([args.reference] if args.reference else []), args.overwrite)
            stem = args.stem or derive_stem(inp, args.strip_suffix)
            res = run_one(inp, args.out_dir, stem, sizes_req, args.jpg, args.overwrite,
                          ref_path=args.reference, transparent=args.transparent, generated=args.generated)
            code = 2 if res["auto_verdict"] == "fail" else 0
            result = {"status": "failed" if code else "ok", **res, **LOCAL}
            _report(args.report, result, args.overwrite)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        result = {"status": "error", "error": str(exc), **LOCAL, **REVIEW}
        code = 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
