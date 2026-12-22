"""Local image intake shared by preflight, cutout, rendering and final audit."""

import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unicodedata

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_BYTES = 64 * 1024 * 1024
MAX_PIXELS = 36_000_000
FORMATS = {".jpeg": "JPEG", ".jpg": "JPEG", ".jfif": "JPEG", ".png": "PNG",
           ".webp": "WEBP", ".bmp": "BMP", ".tiff": "TIFF", ".tif": "TIFF",
           ".gif": "GIF", ".heic": "HEIF", ".heif": "HEIF", ".avif": "AVIF"}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(obj):
    return sha(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def canon(value):
    return unicodedata.normalize("NFC", str(value)).casefold()


def secure_bytes(path, expected=None):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_BYTES:
        raise ValueError("文件为空、超过 64 MiB 或不是普通图片。")
    with path.open("rb") as fp:
        data = fp.read(MAX_BYTES + 1)
    if not data or len(data) > MAX_BYTES or (expected and sha(data) != expected):
        raise ValueError("文件已变化或不完整，请重新核对。")
    return data


def atomic(path, data, *, replace=False):
    """Publish a whole file only. The default never replaces an existing name."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".art-")
    try:
        with os.fdopen(fd, "wb") as fp:
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
        if replace:
            os.replace(name, path)
        else:
            os.link(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def save_json(path, obj, replace=False):
    atomic(path, (json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode(),
           replace=replace)


def white_record(files, size=None):
    """Use the actual customer asset. Prefer PNG only for explicit dual exports."""
    return max((f for f in files if f["path"].startswith("white/") and f["format"] in ("PNG", "JPEG")
                and (size is None or f["width"] == f["height"] == size)),
               key=lambda f: (f["width"], f["format"] == "PNG"), default=None)


def image_bytes(im, fmt="PNG", **kwargs):
    buf = io.BytesIO()
    im.save(buf, format=fmt, **kwargs)
    return buf.getvalue()


def opened(data, suffix=None):
    """Fully decompress and honor EXIF rotation before comparing dimensions."""
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.width * im.height > MAX_PIXELS:
                raise ValueError("超过 3600 万像素，请先另存清晰工作副本。")
            if getattr(im, "is_animated", False) or getattr(im, "n_frames", 1) != 1:
                raise ValueError("多帧图或多页文件需要先指定其中一张。")
            if suffix and FORMATS.get(suffix.lower()) != im.format:
                raise ValueError("格式与扩展名不符或文件格式不支持。")
            fmt = im.format
            orientation = im.getexif().get(274, 1)
            sensitive = any(key in im.info for key in ("exif", "xmp", "XML:com.adobe.xmp", "comment"))
            sensitive = sensitive or bool(getattr(im, "text", {})) or bool(im.getexif())
            im.load()
            normalized = ImageOps.exif_transpose(im)
            mode = "RGBA" if "A" in normalized.getbands() or "transparency" in normalized.info else "RGB"
            normalized = normalized.convert(mode)
            normalized.info.clear()
            rewrite = (orientation != 1 or sensitive or im.mode == "CMYK"
                       or fmt not in ("PNG", "JPEG", "WEBP"))
            return normalized, fmt, rewrite
    except (Image.DecompressionBombError, UnidentifiedImageError, SyntaxError, OSError,
            TypeError, IndexError, OverflowError, RuntimeError) as exc:
        raise ValueError("图片损坏、过大或当前解码器不支持。") from exc


def on_white(im):
    if im.mode != "RGBA":
        return im.convert("RGB")
    white = Image.new("RGB", im.size, "white")
    white.paste(im, mask=im.getchannel("A"))
    return white


def describe(path, data=None):
    path = Path(path)
    if data is None:
        data = secure_bytes(path)
    im, fmt, rewrite = opened(data, path.suffix)
    alpha = im.getchannel("A") if im.mode == "RGBA" else None
    low, high = alpha.getextrema() if alpha else (255, 255)
    corners = [(0, 0), (im.width - 1, 0), (0, im.height - 1), (im.width - 1, im.height - 1)]
    clear = bool(alpha and low == 0 and high > 0 and all(alpha.getpixel(p) == 0 for p in corners))
    visible = on_white(im)
    extrema = visible.getextrema()
    uniform = all(lo == hi for lo, hi in extrema) and high == low
    # Only an explicitly requested white-only result may reuse a flat white canvas.
    border = max(1, min(im.size) // 50)
    sides = [(0, 0, im.width, border), (0, 0, border, im.height),
             (0, im.height - border, im.width, im.height), (im.width - border, 0, im.width, im.height)]
    white_edges = all(all(lo == 255 for lo, _ in visible.crop(box).getextrema()) for box in sides)
    # A pasted background can only be normalized where the entire frame has
    # one identical near-white tint. This is never a local segmentation mask.
    color = visible.getpixel((0, 0))
    border_boxes = ((0, 0, im.width, 1), (0, 0, 1, im.height),
                    (0, im.height - 1, im.width, im.height), (im.width - 1, 0, im.width, im.height))
    flat_frame = (min(color) >= 246 and max(color) - min(color) <= 6
                  and all(tuple(visible.crop(b).getextrema()) == tuple((v, v) for v in color)
                          for b in border_boxes))
    return {
        "flat_frame": flat_frame, "path": str(path.resolve()), "sha256": sha(data), "bytes": len(data),
        "width": im.width, "height": im.height, "format": fmt, "normalize": rewrite,
        "alpha": low < 255, "clear_corners": clear, "empty_alpha": high == 0,
        "white_border": white_edges, "uniform": uniform,
    }


def scan(files, scope):
    """Keep one row per chosen file, including identical content at other locations."""
    rows, errors = [], []
    seen = {}
    for idx, path in enumerate(files, 1):
        label = path.relative_to(scope).as_posix() if scope else path.name
        try:
            blob = secure_bytes(path)
            key = (sha(blob), path.suffix.lower())
            if key not in seen:
                seen[key] = describe(path, blob)
            row = dict(seen[key], path=str(path.resolve()), name=label, index=idx)
            if row["empty_alpha"]:
                raise ValueError("图片完全透明。")
            rows.append(row)
        except (ValueError, OSError) as exc:
            errors.append({"name": label, "reason": str(exc) if isinstance(exc, ValueError) else "读取失败"})
    return rows, errors
