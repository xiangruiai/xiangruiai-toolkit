#!/usr/bin/env python3
"""电商美工 · 火山方舟 Seedream 可选生成式精修。

  python3 -B scripts/arkgen.py models
  python3 -B scripts/arkgen.py estimate --size 1600x1600 --batches 100
  python3 -B scripts/arkgen.py generate --input orig.jpg --out gen.png --subject "a pair of slippers" --dry-run
  python3 -B scripts/arkgen.py generate --plan plan.jsonl --meta gen/meta.jsonl --skip-existing --dry-run

明确要求处理用 --direct，仅处理指定原片，按去重后的本次计划执行。可传预算上限。
明确询价用 --dry-run。接受报价后用 --confirmed --expect <本次码> --max-cost-cny <已确认上限>。
超时或回执异常先用 pending 查账，禁止盲目重发。
"""

import argparse
import base64
import csv
import hashlib
import io
import json
import math
import os
import re
import secrets
import sqlite3
import stat
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import regions
from ark_ledger import ArkError, QUOTE_TTL, digest, fingerprint, open_ledger, private_dir


SEEDREAM_55 = "doubao-seedream-5-5-261028"
FLASH_MODEL = "doubao-seedream-5-0-flash-260915"
DEFAULT_MODEL = FLASH_MODEL
COMPARISON_MODELS = (SEEDREAM_55, FLASH_MODEL)
ENDPOINT = "https://ark.cn-beijing.volces.com/api/v3/images/generations"
DEFAULT_SIZE = "1600x1600"
DEFAULT_CONCURRENCY = 4
PREVIEW_ROWS = 5
MAX_ERROR_ROWS = 50
MAX_INPUT_BYTES = 30 * 1024 * 1024
MAX_RESULT_BYTES = 80 * 1024 * 1024
MAX_INPUT_ASPECT = 16
PRESETS = {"1K": 1024, "1.5K": 1536, "2K": 2048}

# https://docs.volcengine.com/docs/ark/model-pricing?lang=zh
# https://docs.volcengine.com/docs/ark/image-generation-api?lang=zh
# 官方基础价（元，2026-12-22 核对；实际扣费以火山方舟账单为准）。
# output_tiers: [(像素上限, 元/张, 档位说明)]；上限 None 表示不分档按张计费。
MODELS = {
    FLASH_MODEL: {
        "label": "Seedream 5.0 Flash",
        "input_image_cny": 0.0,
        "first_input_free": True,
        "output_tiers": [(None, 0.12, "按张（输入免费）")],
        "max_ref_images": 10,
        "transparent": "仅可用一张确含透明或半透明像素的参考图生成透明 PNG。",
        "notes": "默认用于商品美化、白底和精修。按输出张数计费。",
    },
    SEEDREAM_55: {
        "label": "Seedream 5.5",
        "input_image_cny": 0.05,
        "first_input_free": False,
        "output_tiers": [
            (2610000, 0.13, "<=261万像素（1K/1.5K/1600方图）"),
            (4630000, 0.23, "261万-463万像素（2K 方图 2048x2048）"),
            (8300000, 0.52, "463万-830万像素（2880x2880 上限）"),
        ],
        "max_ref_images": 10,
        "transparent": "支持文生/图生 RGBA，须 output_format=png",
        "notes": "显式选择，支持普通照片生成原生透明底。",
    },
}


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数无效。请看 --help。\n")


def key_candidates():
    override = os.environ.get("ECOMMERCE_ARK_KEY_FILE", "").strip()
    if override:
        return [Path(override).expanduser()]
    return [Path.home() / ".workbuddy" / "credentials" / "ark.json",
            Path.home() / ".config" / "ecommerce-artwork" / "ark.json"]


def _valid_key(value):
    if isinstance(value, str):
        value = value.strip()
        if (re.fullmatch(r"[!-~]+", value) and value.lower() not in ("null", "false", "true", "none")
                and not value.startswith(("{", "[", '"', "'", "#"))):
            return value
    return None


def _read_key_file(path):
    try:
        if not path.is_file() or path.stat().st_size > 65536:
            return None
        text = path.read_text("utf-8-sig").strip()
    except (OSError, UnicodeError):
        return None
    if text.startswith(("{", "[", '"')):
        try:
            doc = json.loads(text)
        except ValueError:
            return None
        if isinstance(doc, dict):
            return _valid_key(doc.get("api_key")) or _valid_key(doc.get("ARK_API_KEY"))
        return None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("ARK_API_KEY="):
            line = line.split("=", 1)[1].strip().strip("\"'")
        elif "=" in line.rstrip("="):
            return None
        return _valid_key(line)
    return None


def resolve_key():
    value = _valid_key(os.environ.get("ARK_API_KEY"))
    if value:
        return value, "env:ARK_API_KEY"
    for path in key_candidates():
        value = _read_key_file(path)
        if value:
            return value, "file:" + str(path)
    return None, None


def norm_model(model_id):
    value = (model_id or "").strip().lower()
    if value in MODELS:
        return value
    name = re.sub(r"[\s_-]+", "-", value).removeprefix("seedream-")
    if name in {"5.5", "5-5"}:
        return SEEDREAM_55
    if name in {"flash", "5.0-flash", "5-0-flash", "5.0flash"}:
        return FLASH_MODEL
    return value


def dimensions(size):
    s = str(size or "").strip().upper().replace("×", "X")
    if s in PRESETS:
        return PRESETS[s], PRESETS[s]
    match = re.fullmatch(r"([0-9]{1,6})\s*[X*]\s*([0-9]{1,6})", s)
    return tuple(map(int, match.groups())) if match else None


def size_to_pixels(size):
    dims = dimensions(size)
    return dims[0] * dims[1] if dims and min(dims) > 0 else None


def checked_size(model, size):
    model = norm_model(model)
    if model not in MODELS:
        raise ArkError("仅支持 Seedream 5.5 和 Seedream 5.0 Flash，其他模型不能报价或提交。")
    dims = dimensions(size)
    if not dims or min(dims) <= 0 or max(dims) > MAX_INPUT_ASPECT * min(dims):
        raise ArkError("尺寸无效。请给受支持的分辨率或宽x高，宽高比需在 1:16 到 16:1 之间。")
    preset = str(size).strip().upper()
    limit = 8294400 if model == SEEDREAM_55 else 4624220
    if not 921600 <= dims[0] * dims[1] <= limit:
        raise ArkError(f"输出尺寸超范围，本模型允许 921600 至 {limit} 像素。")
    return preset if preset in PRESETS else f"{dims[0]}x{dims[1]}"


def tier_price(model_id, pixels):
    spec = MODELS.get(norm_model(model_id))
    if spec and pixels and pixels > 0:
        for limit, price, name in spec["output_tiers"]:
            if limit is None or pixels <= limit:
                return price, name
    return None, None


def estimate_cost(model_id, n_inputs, n_outputs=1, size=None):
    model_id = norm_model(model_id)
    spec = MODELS.get(model_id)
    try:
        size = checked_size(model_id, size)
        if not 1 <= n_inputs <= spec["max_ref_images"] or n_outputs < 1:
            raise ArkError(f'每次需要 1 至 {spec["max_ref_images"]} 张参考图，输出张数须为正整数。')
        pixels = size_to_pixels(size)
        unit, tier_name = tier_price(model_id, pixels)
        if unit is None:
            raise ArkError("无法核对该档位价格，禁止提交。")
    except ArkError as exc:
        return {"known_model": spec is not None, "model": model_id, "total_cny": None, "note": str(exc)}
    billed_inputs = max(0, n_inputs - 1) if spec["first_input_free"] else n_inputs
    inputs_cny = round(billed_inputs * spec["input_image_cny"], 2)
    outputs_cny = round(n_outputs * unit, 2)
    return {
        "known_model": True, "model": model_id, "label": spec["label"],
        "size": size, "output_pixels": pixels, "output_tier": tier_name, "output_unit_cny": unit,
        "input_images": n_inputs, "billed_input_images": billed_inputs, "inputs_cny": inputs_cny,
        "output_images": n_outputs, "outputs_cny": outputs_cny,
        "total_cny": round(inputs_cny + outputs_cny, 2),
        "note": "按官方基础价估算，不含折扣。最终费用以方舟账单为准。",
    }


def _cap(value):
    if value is None:
        return None
    text = str(value).strip()
    if not re.fullmatch(r"(?:[0-9]{1,14}(?:\.[0-9]{0,8})?|\.[0-9]{1,8})", text) or Decimal(text) <= 0:
        raise ArkError("--max-cost-cny 必须是明确、有限、正数的人民币上限，0 不能关闭预算。")
    return Decimal(text)


# The same finish standard applies to all product categories.
LABEL_LINES = {
    "clean": (
        "Label rules override conflicting keep notes. Remove sewn labels, woven tags, care labels, "
        "size tabs and metal nameplates in full, even blank or unreadable. Include any blank beige "
        "fabric tab protruding from a seam and any gold brand plaque. Remove label-only borders and "
        "stitching, backings, fasteners and shadows. Leave no blank patch, plate or stub. Rejoin the "
        "product edge. Restore background outside it. Inside, continue the same material, color, "
        "texture, folds and any plaid lines from adjacent areas without blur or smears. "
        "Remove all text including Chinese characters, brand lettering, printed text, prices, "
        "barcodes, pseudo-characters and partial strokes. Leave no letters, no numbers or new writing."
    ),
    "preserve": (
        "Unless specifically listed for editing below, preserve all original text, logos, trademarks, "
        "printed marks and sewn labels exactly. Do not alter, erase or invent characters."
    ),
}
TAG_LINES = {
    "clean": (
        "Remove external hangtags, price cards and every layer of stacked paper tags, backing cards, "
        "plastic fasteners, pins, tag shadows and any loops, strings or beads used solely to attach "
        "those tags. Remove all brand logos, text-free emblems, graphic trademarks, monograms, "
        "brand stickers, brand-only patches and engraved or embossed brand marks. Keep functional hardware "
        "such as the product's own clasps, buckles and zippers with only branding erased. "
        "Remove entire promo overlays, even textless corner badges, flame and sparkle effects, banners, "
        "stickers, borders, icons, their backing, glow and shadow. Remove disposable packing bands, "
        "paper sleeves and ties. Keep the product's own straps, laces, cords and decorative beads. Restore covered "
        "details and do not erase real motifs."
    ),
    "preserve": "Keep hanging tags, cards and their attachments intact unless explicitly listed for removal.",
}
BG_LINES = {
    "opaque": "Use a uniform pure white #FFFFFF background with no shadows, gray cast or halos.",
    "transparent": "Use a fully transparent background (RGBA, alpha zero outside the product). "
                   "Preserve natural soft edges. Do not paint a solid backdrop or a checkerboard.",
    "auto": "Isolate the product against a clean background appropriate to the requested output.",
}


def build_prompt(subject, remove=None, keep=None, label=None, fringe=None, extra=None,
                 background="opaque", standard="clean", view="original", zones=None):
    subject = (subject or "").strip()
    if not subject:
        raise ArkError("需要 --subject 或 --prompt / --prompt-file。")
    if standard not in LABEL_LINES or background not in BG_LINES:
        raise ArkError("标准或背景选项无效。")
    if view not in ("original", "flat-lay"):
        raise ArkError("只支持 original 原摆法或 flat-lay 同款参考展开。")
    framing = (
        "Preserve the exact product count, positions, camera angle, proportions, material, texture, "
        "folds and original colors. Preserve the original pose and keep a folded item folded. "
        "Do not move, rotate, zoom, crop, mirror or recompose the products."
        if view == "original" else
        "The user requests a flat lay. Use the verified view of the same product in image 2 to unfold "
        "the garment. Match that reference for the full outline, seams and visible construction. "
        "Keep the exact product count, identity, color, print scale, pattern alignment, material and "
        "hardware of image 1. Do not combine variants or create a second product."
    )
    lines = [
        f"Edit image 1 into a professional e-commerce product photo showing ONLY the {subject}.",
        framing,
        "Keep non-text graphics, patterns and appliqués that are ordinary decoration, every separate or "
        "detachable component and genuine accessories. Keep complete outlines. Do not invent details.",
    ]
    if standard == "preserve":
        lines.append(TAG_LINES[standard])
    else:
        lines.append("Remove unrelated people, hands, feet and props including edge fragments and their reflections.")
        # Cover the common scarf scene, including the two default subjects
        # used when the host did not name the product. Never target a bag or
        # a watch just because it was a prop in a different photograph.
        if (subject.casefold().startswith(("original product(s)", "exact product(s) shown in the source photo"))
                or re.search(r"\b(?:scarfs?|scarves|shawls?|pashminas?|mufflers?)\b|围巾|圍巾|围脖|披肩|丝巾|絲巾",
                             subject, re.I)):
            lines.append("If only a scarf or shawl is for sale, remove any props present: black handbag "
                         "on the left (including its gold clasp), wristwatch, white coat, chair, seat "
                         "and sofa. Keep the original strands and woven edges.")
    if zones:
        scope = ("Check the entire image for labels and props. " if standard == "clean"
                 else "Apply the editing rules only to the specified non-product elements. ")
        lines.append("Check these regions of image 1 individually: " + ", ".join(zones)
                     + ". " + scope + "Do not clear whole regions, cut off corners or crop the product.")
    if standard == "preserve":
        lines.append(LABEL_LINES[standard])
    label = (label or "").strip()
    if label.lower() not in ("", "none", "auto"):
        lines.append(label.replace("{subject}", subject))
    if remove and remove.strip():
        lines.append("Remove completely: " + remove.strip())
    if keep and keep.strip():
        lines.append("Specifically retain: " + keep.strip())
    if fringe and fringe.strip().lower() != "none":
        lines.append(f"Keep the {fringe.strip()} complete and natural, with separate fine strands "
                     "and soft tapered tips. Do not shorten or fuse them.")
    lines.append(BG_LINES[background])
    if extra and extra.strip():
        lines.append(extra.strip())
    if standard == "clean":
        # Apply the same finish after inline, file and per-row custom notes.
        lines.extend((LABEL_LINES[standard], TAG_LINES[standard]))
    return "\n".join(lines)


def _prompt(opts, base, protected):
    if opts.prompt and opts.prompt_file:
        raise ArkError("--prompt 与 --prompt-file 只能给一个。")
    if opts.prompt or opts.prompt_file:
        source = "inline"
        text = opts.prompt
        if opts.prompt_file:
            path = _at(base, opts.prompt_file)
            if not path.is_file():
                raise ArkError(f"找不到提示词文件：{path}")
            if any(path.resolve() == p.resolve() or (p.is_file() and p.samefile(path))
                   for p in key_candidates()):
                raise ArkError("凭据文件不能用作提示词。")
            protected.add(path.resolve())
            text = path.read_text("utf-8-sig")
            source = "file:" + str(path)
        if not text.strip():
            raise ArkError("提示词为空。")
        # Even a custom plan row must carry the selected finish standard.
        contract = build_prompt(opts.subject or "original product(s)", opts.remove, opts.keep,
                                opts.label, opts.fringe, opts.extra, opts.background, opts.standard, opts.view, opts.zones)
        return text.strip() + "\n" + contract, source
    return build_prompt(opts.subject, opts.remove, opts.keep, opts.label, opts.fringe,
                        opts.extra, opts.background, opts.standard, opts.view, opts.zones), "template"


# ------------------------------- Images and transport

class Rejected(ArkError):
    """A provider response explicitly refusing the request."""


def _rate_limited(exc):
    try:
        doc = json.loads(exc.read(16384))
        code = doc["error"]["code"]
        return isinstance(code, str) and code.split(".")[0] in {
            "RateLimit", "RateLimitExceeded", "TooManyRequests", "RequestLimitExceeded",
            "AccountImagePerMinuteLimitExceeded", "ModelImagePerMinuteLimitExceeded",
        } and not doc.get("data") and not doc.get("usage")
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return False


def _remember_request_id(receipt, response, key):
    headers = getattr(response, "headers", None) or {}
    rid = headers.get("X-Request-Id") or headers.get("X-Tt-Logid")
    if (receipt is not None and isinstance(rid, str) and key not in rid
            and re.fullmatch(r"[A-Za-z0-9._-]{4,128}", rid)):
        receipt["provider_request_id"] = rid


def post_generate(payload, api_key, timeout, retries, on_retry=None, receipt=None):
    """Only an explicit rate-limit rejection can trigger a second POST."""
    if payload.get("model") not in MODELS:
        raise ArkError("生成请求必须使用已核价的规范模型 ID。")
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    for attempt in range(retries + 1):
        req = urllib.request.Request(ENDPOINT, data=body, method="POST",
                                     headers={"Content-Type": "application/json", "Accept": "application/json"})
        req.add_unredirected_header("Authorization", "Bearer " + api_key)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                _remember_request_id(receipt, response, api_key)
                raw = response.read(2 * MAX_RESULT_BYTES + 1)
            doc = json.loads(raw)
            if not isinstance(doc, dict) or doc.get("error"):
                raise ArkError("接口回执异常，请核对方舟记录。")
            return doc
        except urllib.error.HTTPError as exc:
            with exc:
                _remember_request_id(receipt, exc, api_key)
                limited = exc.code == 429 and _rate_limited(exc)
            if limited and attempt < retries:
                time.sleep(2.0 * (attempt + 1))
                if on_retry:
                    on_retry()
                continue
            if exc.code in (400, 401, 403, 404, 413, 415, 422) or limited:
                hint = "请核对 ARK_API_KEY 和模型权限。" if exc.code in (401, 403) else ""
                raise Rejected(f"HTTP {exc.code}，方舟拒绝受理。{hint}") from None
            raise ArkError(f"HTTP {exc.code}，是否受理未知，禁止自动重发。") from None
        except (ValueError, OSError, urllib.error.URLError):
            raise ArkError("请求超时、连接或回执异常，是否受理未知，禁止自动重发。") from None


def fetch_image_bytes(item, timeout):
    if item.get("b64_json"):
        try:
            return base64.b64decode(item["b64_json"], validate=True)
        except (ValueError, TypeError):
            raise ArkError("无法解码返回的图片数据。") from None
    url = item.get("url")
    parts = urllib.parse.urlsplit(url or "")
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ArkError("响应没有可用的 HTTPS 图片地址。")
    try:
        with urllib.request.urlopen(urllib.request.Request(url), timeout=timeout) as response:
            return response.read(MAX_RESULT_BYTES + 1)
    except (ValueError, OSError, urllib.error.URLError):
        raise ArkError("下载结果图失败，请核对方舟回执。") from None


def _decode(blob, *, reference=False):
    try:
        from PIL import Image
    except ImportError:
        raise ArkError("校验实际图片需要 Pillow，请使用已安装依赖的 Python。") from None
    if not blob or len(blob) > (MAX_INPUT_BYTES if reference else MAX_RESULT_BYTES):
        raise ArkError("图片为空或超过大小上限，参考图每张不得超过 30MB。")
    try:
        with Image.open(io.BytesIO(blob)) as im:
            w, h = im.size
            fmt = im.format.lower()
            if max(w, h) > MAX_INPUT_ASPECT * min(w, h) or min(w, h) <= 14 or w * h > 36000000:
                raise ArkError("图片每边必须超过 14 像素，总像素不超过 36M，宽高比在 1:16 到 16:1 之间。")
            if fmt not in ("jpeg", "png") and (not reference or fmt not in ("webp", "bmp", "tiff", "gif", "heic", "heif")):
                raise ArkError("不支持此图片格式，返回图须为 PNG/JPEG。")
            im.verify()
        # verify() does not decompress the pixels, notably for JPEG and PNG.
        if reference:
            from pictures import opened
            im, _, normalize = opened(blob)
            with im:
                alpha = "A" in im.getbands()
                lo, hi = im.getchannel("A").getextrema() if alpha else (255, 255)
                if hi == 0:
                    raise ArkError("整张图片完全透明，没有可用图像。")
                upload = _normalized_png(im) if normalize else blob
                return {"width": im.width, "height": im.height, "format": fmt, "has_alpha": alpha,
                        "background": "transparent" if lo < 255 else "opaque",
                        "normalized": normalize, "upload_format": "png" if normalize else fmt,
                        "upload_sha256": digest(upload)}
        with Image.open(io.BytesIO(blob)) as im:
            if getattr(im, "n_frames", 1) != 1:
                raise ArkError("请选择单帧图片。")
            im.load()
            has_alpha = "A" in im.getbands() or "transparency" in im.info
            lo, hi = im.convert("RGBA").getchannel("A").getextrema() if has_alpha else (255, 255)
            if hi == 0:
                raise ArkError("整张图片完全透明，没有可用图像。")
            return {"width": w, "height": h, "format": fmt, "mode": im.mode,
                    "background": "transparent" if lo < 255 else "opaque", "has_alpha": has_alpha}
    except ArkError:
        raise
    except Exception:
        raise ArkError("图片无法完整解码，请核对原图或 PNG/JPEG 响应。") from None


def _valid_output(blob, job, item=None):
    info = _decode(blob)
    opts = job.opts
    fmt, bg = info["format"], info["background"]
    dims = info["width"], info["height"]
    if fmt != opts.output_format or (opts.background != "auto" and opts.background != bg):
        raise ArkError("结果的真实格式或透明度与请求不符。")
    width, height = dims
    actual = checked_size(opts.model, f"{width}x{height}")
    if opts.size in PRESETS:
        # The provider chooses an aspect ratio for a preset. Require the same
        # resolution band and the quoted output price, not square dimensions.
        nominal = size_to_pixels(opts.size)
        ratio = width * height / nominal
        if not 0.87 <= ratio <= 1.103 or tier_price(opts.model, width * height)[0] != job.estimate["output_unit_cny"]:
            raise ArkError("结果分辨率或计价档位与预演不符。")
    elif actual != opts.size:
        raise ArkError("结果实际尺寸与指定宽高不符。")
    if item is not None:
        if item.get("size") is not None and dimensions(item["size"]) != dims:
            raise ArkError("回执尺寸与解码尺寸不符。")
        if item.get("output_format", fmt) != fmt or item.get("background", bg) != bg:
            raise ArkError("回执格式或透明度与图片不符。")
    return dict(info, bytes=len(blob), sha256=digest(blob))


def _flatten(blob):
    from PIL import Image
    with Image.open(io.BytesIO(blob)) as im:
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, "white")
        bg.paste(rgba, mask=rgba.getchannel("A"))
        out = io.BytesIO()
        bg.save(out, "PNG")
        return out.getvalue()


def flatten_on_white(blob, dest):
    _decode(blob)
    _atomic_write(_target(Path(dest)), _flatten(blob), None)


def _normalized_png(image):
    from pictures import image_bytes
    blob = image_bytes(image)
    if len(blob) > MAX_INPUT_BYTES:
        raise ArkError("参考图校正方向、清除元数据后超过 30MB，未上传。请使用独立工作副本。")
    return blob


def _read_blob(path, limit=MAX_RESULT_BYTES):
    if not path.is_file():
        raise ArkError(f"找不到输入图或结果图：{path}")
    if path.stat().st_size > limit:
        raise ArkError(f"图片超过 {limit // 1048576}MB 上限：{path}")
    with path.open("rb") as fh:
        blob = fh.read(limit + 1)
    if not blob or len(blob) > limit:
        raise ArkError(f"图片为空或超过上限：{path}")
    return blob


def _data_uri(ref):
    blob = _read_blob(ref["path"], MAX_INPUT_BYTES)
    if digest(blob) != ref["sha256"]:
        raise ArkError("参考图在预检后发生变化，已阻止上传。")
    if ref["normalized"]:
        from pictures import opened
        with opened(blob)[0] as im:
            blob = _normalized_png(im)
        if digest(blob) != ref["upload_sha256"]:
            raise ArkError("待上传副本在预检后变化，已阻止上传。")
    return "data:image/" + ref["upload_format"] + ";base64," + base64.b64encode(blob).decode("ascii")


# ------------------------------- Files and plans

def _at(base, raw):
    path = Path(raw).expanduser()
    return path if path.is_absolute() else base / path


def _name(path):
    return unicodedata.normalize("NFC", str(path)).casefold()


def _target(path, *, read_only=False):
    # Resolve parent aliases while retaining the final component for the symlink check.
    if not path.name or path.name in (".", "..") or path.is_symlink():
        raise ArkError(f"目标不能是目录或符号链接：{path}")
    path = path.parent.resolve() / path.name
    if path.exists():
        info = path.stat()
        # A host may hard-link a preview. Existing images can only be
        # reused after matching the private receipt. Writes retain the
        # single-link check, including the final check before replacement.
        if not stat.S_ISREG(info.st_mode) or (info.st_nlink != 1 and not read_only):
            raise ArkError(f"目标必须是独立普通文件：{path}")
    return path


def _snapshot(path, *, read_only=False):
    if _target(path, read_only=read_only) != path:
        raise ArkError("目标路径发生变化。")
    if not path.exists():
        return None
    sha = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1048576), b""):
            sha.update(chunk)
    return sha.hexdigest()


def _atomic_write(dest, blob, expected):
    if _snapshot(dest) != expected:
        raise ArkError("目标文件在预检后发生变化，未覆盖。")
    fd, tmp = tempfile.mkstemp(prefix=".ark-", dir=dest.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(blob)
            stream.flush()
            os.fsync(stream.fileno())
        if expected is None:
            # Hard-link creation provides atomic no-clobber publication.
            os.link(tmp, dest)
        elif _snapshot(dest) == expected:
            os.replace(tmp, dest)
        else:
            raise ArkError("写入期间目标已变化，保留现有文件。")
    finally:
        Path(tmp).unlink(missing_ok=True)


def _read_meta(path):
    if not path:
        return None
    if path.suffix.lower() not in (".jsonl", ".ndjson"):
        raise ArkError("--meta 需使用专用 .jsonl 或 .ndjson 文件。")
    if not path.exists():
        return None
    # Exported metadata is never an authority to read another local file or
    # skip a charge. Legacy rows without an authenticated private receipt stay inert.
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for line in stream:
            sha.update(line)
            try:
                row = json.loads(line)
            except (ValueError, UnicodeError):
                raise ArkError("--meta 含损坏或非回执行，未追加内容。") from None
            if (not isinstance(row, dict) or type(row.get("ok")) is not bool
                    or "row" not in row or "inputs" not in row or not line.endswith(b"\n")):
                raise ArkError("--meta 已有内容不是完整的方舟回执，未追加内容。")
    return sha.hexdigest()


def _append_meta(stream, record):
    if stream is not None:
        stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def load_plan_rows(path, raw=None):
    path = Path(path).expanduser()
    if raw is None:
        raw = path.read_bytes()
    text = raw.decode("utf-8-sig").strip()
    if path.suffix.lower() == ".csv":
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ArkError("计划文件 CSV 表头为空或重复。")
        rows = list(reader)
    elif text.startswith("["):
        rows = json.loads(text)
    else:
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    if not isinstance(rows, list) or not rows:
        raise ArkError("计划文件没有有效行。")
    for no, row in enumerate(rows, 1):
        if not isinstance(row, dict) or None in row:
            raise ArkError(f"计划第 {no} 行不是有效的参数对象。")
    return rows


@dataclass
class Job:
    row: int
    refs: list
    targets: list
    opts: argparse.Namespace
    prompt: str
    prompt_source: str
    estimate: dict
    action: str
    before: list = None
    mode: str = "request"
    cached: dict = None
    duplicate: int = None
    repair_of: str = None

    @property
    def output(self):
        return self.targets[0]

    def request(self):
        return {"model": self.opts.model, "size": self.opts.size, "background": self.opts.background,
                "output_format": self.opts.output_format, "response_format": self.opts.response_format,
                "watermark": False, "endpoint": ENDPOINT}

    def preview(self):
        return dict(self.request(), row=self.row, standard=self.opts.standard,
                    view=self.opts.view, zones=self.opts.zones,
                    prompt_source=self.prompt_source, inputs=[str(r["path"]) for r in self.refs],
                    targets=list(map(str, self.targets)), prompt=self.prompt, mode=self.mode,
                    estimate=self.estimate if self.mode == "request" else {"total_cny": 0.0})

    def binding(self):
        return dict(self.preview(), action=self.action, before=self.before, duplicate=self.duplicate,
                    cached=self.cached["sha256"] if self.cached else None)


def _reference(path, by_path, decoded):
    path = path.resolve()
    if path not in by_path:
        blob = _read_blob(path, MAX_INPUT_BYTES)
        sha = digest(blob)
        if sha not in decoded:
            info = _decode(blob, reference=True)
            # Retain the v3.1 metadata fields for existing reporting tools only.
            decoded[sha] = dict(info, sha256=sha, md5=hashlib.md5(blob, usedforsecurity=False).hexdigest())
        from pictures import FORMATS
        if FORMATS.get(path.suffix.lower()) != decoded[sha]["format"].upper():
            raise ArkError("参考图扩展名与实际格式不符，不能提交。")
        by_path[path] = dict(decoded[sha], path=path)
    return by_path[path]


def _make_job(no, row, args, base, protected, by_path, decoded):
    values = row.get("input")
    values = values if isinstance(values, list) else [values]
    if not values or any(not isinstance(x, str) or not x.strip() for x in values):
        raise ArkError(f"计划第 {no} 行缺少有效 input。")
    opts = argparse.Namespace(**vars(args))
    for name in ("model", "size", "background", "output_format", "response_format", "standard",
                 "subject", "prompt", "prompt_file", "label", "keep", "remove", "fringe", "extra", "view", "zones"):
        if row.get(name) not in (None, ""):
            if not isinstance(row[name], str) or not row[name].strip():
                raise ArkError(f"计划第 {no} 行字段 {name} 无效。")
            setattr(opts, name, row[name].strip())
    try:
        opts.zones = regions.parse(opts.zones)
    except ValueError as exc:
        raise ArkError(str(exc)) from None
    opts.model = norm_model(opts.model)
    if opts.standard not in LABEL_LINES:
        raise ArkError("standard 只能是 clean 或 preserve。")
    opts.size = checked_size(opts.model, opts.size)
    est = estimate_cost(opts.model, len(values), 1, opts.size)
    if est["total_cny"] is None:
        raise ArkError(est["note"])
    if (opts.background not in BG_LINES or opts.output_format not in ("png", "jpeg")
            or opts.response_format not in ("b64_json", "url")):
        raise ArkError("背景、输出或返回格式无效。")
    if opts.background == "transparent" and opts.output_format != "png":
        raise ArkError("background=transparent 时必须 output_format=png。")
    if opts.background == "auto" and opts.model != SEEDREAM_55:
        raise ArkError("Flash 不支持自动背景。如需使用 5.5，请先明确选择。")
    paths = [_at(base, x) for x in values]
    refs = [_reference(p, by_path, decoded) for p in paths]
    if opts.view == "flat-lay":
        if len(refs) < 2 or refs[0]["sha256"] == refs[1]["sha256"] or refs[0]["upload_sha256"] == refs[1]["upload_sha256"]:
            raise ArkError("展开需要独立的同款同色平铺参考图，不能复制原片或只给一张。")
    if opts.background == "transparent" and opts.model == FLASH_MODEL:
        if len(refs) != 1 or refs[0]["background"] != "transparent":
            raise ArkError("Seedream 5.0 Flash 透明输出需要一张确含透明或半透明像素的参考图。"
                           "普通照片可先做白底。如需换用 5.5 做透明底，请先明确选择。")
    prompt, source = _prompt(opts, base, protected)
    ext = ".png" if opts.output_format == "png" else ".jpg"
    if row.get("out"):
        if not isinstance(row["out"], str):
            raise ArkError("out 必须是文件路径。")
        dest = _at(base, row["out"])
    elif args.out_dir:
        dest = Path(args.out_dir).expanduser() / (paths[0].stem + "_gen" + ext)
    else:
        raise ArkError("请指定 --out 或 --out-dir，计划也可逐行提供 out。")
    if not dest.suffix:
        dest = dest.with_name(dest.name + ext)
    if dest.suffix.lower() not in ((".png",) if ext == ".png" else (".jpg", ".jpeg")):
        raise ArkError("输出扩展名与 --output-format 不一致。")
    targets = [_target(dest, read_only=args.skip_existing)]
    if args.flatten_white:
        targets.append(_target(dest.with_name(dest.stem + "_white.png"), read_only=args.skip_existing))
    action = fingerprint([ENDPOINT, opts.model, opts.size, opts.background, opts.output_format, opts.standard,
                          False, prompt, [(r["sha256"], r["upload_sha256"]) for r in refs]])
    return Job(no, refs, targets, opts, prompt, source, est, action)


def _validate_paths(jobs, meta, protected, readonly):
    roots = {_name(p) for p in protected}
    ledger = _name(private_dir())
    targets = {}
    for p in ([meta] if meta else []) + [dest for job in jobs for dest in job.targets]:
        name = _name(p)
        if name in roots or name == ledger or name.startswith(ledger + os.sep):
            raise ArkError(f"禁止覆盖参考原件、计划、提示词、凭据或账本：{p}")
        if name in targets:
            raise ArkError(f"输出、附带白底或 --meta 路径重复：{p}")
        targets[name] = p
    for parent in {p.parent for p in targets.values()}:
        for ancestor in (parent, *parent.parents):
            if _name(ancestor) in targets:
                raise ArkError("不能同时将同一路径用作文件与输出目录。")
        existing = parent
        while not existing.exists():
            existing = existing.parent
        if not existing.is_dir() or (not readonly and not os.access(existing, os.W_OK | os.X_OK)):
            raise ArkError(f"目标上级路径不可写或不是目录：{parent}")
    if meta and meta.exists() and not readonly and not os.access(meta, os.W_OK):
        raise ArkError("--meta 文件不可追加。")


def _cache(job, ledger, local=False, excluded=None):
    # Only private successful receipts are candidates. Validate bytes, format,
    # dimensions, background and (for skip-existing) every requested sidecar.
    for receipt in ledger.candidates(job.action, str(job.output) if local else None):
        try:
            entry = receipt["written"][0]
            src = Path(entry["path"])
            if (not receipt["ok"] or receipt["input_sha256"] != [r["sha256"] for r in job.refs]
                    or receipt["prompt_sha256"] != digest(job.prompt.encode())
                    or not src.is_absolute() or _target(src, read_only=True) != src):
                continue
            if local and (src != job.output or receipt["request"] != job.request()):
                continue
            if not local and excluded and _name(src) in excluded and src != job.output:
                continue
            blob = _read_blob(src)
            if digest(blob) != entry["sha256"]:
                continue
            info = _valid_output(blob, job)
            if any(info[k] != entry[k] for k in ("width", "height", "format", "background")):
                continue
            if local and len(job.targets) > 1:
                side = job.targets[1]
                if entry["flattened_white"] != str(side):
                    continue
                side_blob = _read_blob(side)
                if digest(side_blob) != entry["flattened_sha256"]:
                    continue
                flat = _decode(side_blob)
                if (flat["format"] != "png" or flat["background"] != "opaque" or
                        (flat["width"], flat["height"]) != (info["width"], info["height"])):
                    continue
            return entry
        except (KeyError, TypeError, ValueError, IndexError, OSError, ArkError):
            continue
    return None


def _plan(args, ledger, readonly=False, selection=None, *, checked_refs=None):
    if args.skip_existing and args.overwrite:
        raise ArkError("--skip-existing 与 --overwrite 不能同时使用。")
    if bool(args.plan) == bool(args.input):
        raise ArkError("--plan 与 --input 请且仅选择一个。")
    if (args.plan and (args.bundle or args.out)) or (args.out and args.out_dir):
        raise ArkError("计划不可使用 --bundle 或 --out，且 --out 和 --out-dir 只能选择一个。")
    if not 1 <= args.concurrency <= 50 or not 0 <= args.retries <= 3:
        raise ArkError("--concurrency 允许 1 到 50，--retries 允许 0 到 3。")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        raise ArkError("--timeout 必须为有限正数。")
    checked_size(norm_model(args.model), args.size)
    protected = {p.resolve() for p in key_candidates()}
    base = Path.cwd()
    plan_digest = None
    if args.plan:
        path = Path(args.plan).expanduser()
        if not path.is_file():
            raise ArkError("找不到计划文件。")
        base = path.absolute().parent
        protected.add(path.resolve())
        raw = path.read_bytes()
        plan_digest = digest(raw)
        if selection is not None and plan_digest != selection[0]:
            raise ArkError("任务计划在选图后发生变化，未提交。")
        rows = load_plan_rows(path, raw)
    else:
        if not args.bundle and len(args.input) > 1 and not args.out_dir:
            raise ArkError("多输入分别生成必须给 --out-dir。")
        groups = [args.input] if args.bundle else [[x] for x in args.input]
        rows = [{"input": group, "out": args.out} for group in groups]

    # Resuming a reviewed wave re-hashes every original. Reuse decoded
    # metadata only on an exact digest hit in this private batch.
    jobs, skipped, by_path, decoded = [], [], {}, dict(checked_refs or {})
    for no, row in enumerate(rows, 1):
        skip = str(row.get("skip") or "").strip().lower()
        if skip in {"1", "true", "yes", "y", "on", "是", "跳过", "skip"}:
            if readonly:
                raise ArkError("核验完整交付时不允许计划显式跳过行。")
            raw_inputs = row.get("input") or []
            for raw in (raw_inputs if isinstance(raw_inputs, list) else [raw_inputs]):
                if isinstance(raw, str) and raw:
                    protected.add(_at(base, raw).resolve())
            skipped.append({"row": no, "reason": "plan-skip"})
            continue
        if skip not in {"", "0", "false", "no", "n", "off", "否"}:
            raise ArkError(f"计划第 {no} 行 skip 取值不明。")
        try:
            jobs.append(_make_job(no, row, args, base, protected, by_path, decoded))
        except ArkError as exc:
            raise ArkError(f"第 {no} 项，{exc}") from exc
    if not jobs:
        raise ArkError("计划中没有可执行任务。")
    if selection is not None and [[r["sha256"] for r in j.refs] for j in jobs] != selection[1]:
        raise ArkError("原片或参考图在选图后发生变化，未提交。")
    meta = _target(Path(args.meta).expanduser()) if args.meta else None
    protected.update(by_path)
    _validate_paths(jobs, meta, protected, readonly)
    meta_digest = _read_meta(meta)

    pending = list(ledger.pending())
    blocked = {row["action"]: row["id"] for row in pending}
    occupied = {_name(row["output"]): row["id"] for row in pending}
    billed = ledger.billed()
    writes = set()
    for job in jobs:
        conflict = blocked.get(job.action) or next(
            (occupied[_name(p)] for p in job.targets if _name(p) in occupied), None)
        if conflict:
            raise ArkError(f"第 {job.row} 项有待核提交 {conflict}，请先用 pending 查看并核实账单。")
        job.before = [_snapshot(p, read_only=args.skip_existing) for p in job.targets]
        if any(job.before):
            if args.skip_existing:
                if all(job.before):
                    job.cached = _cache(job, ledger, local=True)
                if not job.cached:
                    raise ArkError(f"第 {job.row} 项已有文件缺失、失效或与原图及账本不符，不能 --skip-existing。")
                job.mode = "skip"
                skipped.append({"row": job.row, "reason": "verified-existing",
                                "inputs": [str(r["path"]) for r in job.refs],
                                "targets": list(map(str, job.targets))})
                continue
            if not args.overwrite:
                raise ArkError("输出或附带白底已存在，请用 --skip-existing 核验，或明确 --overwrite。")
        if readonly:
            raise ArkError(f"第 {job.row} 项没有已完成且可验证的输出。")
        writes.update(map(_name, job.targets))

    previous, found = {}, {}
    for job in jobs:
        if job.mode == "skip":
            continue
        if not args.allow_repeat:
            if job.action not in found:
                found[job.action] = _cache(job, ledger, excluded=writes)
            job.cached = found[job.action]
            if job.cached:
                job.mode = "reuse"
                continue
            if job.action in billed or (args.direct and next(ledger.candidates(job.action), None) is not None):
                hint = ("先核对 pending 和原账单，用 recover 或 review 查找并核实候选。禁止自动重发。"
                        if args.direct or selection is not None else
                        "先恢复原文件并核账。仅在明确要求再次付费后才可使用 --allow-repeat。")
                raise ArkError("此项已有成功或扣费记录，但没有可校验的成品。" + hint)
        if job.action in previous:
            job.mode = "duplicate"
            job.duplicate = previous[job.action]
        else:
            previous[job.action] = job.row
    binding = fingerprint({"version": 2, "jobs": [j.binding() for j in jobs], "skip": skipped,
                           "plan_sha256": plan_digest, "meta_sha256": meta_digest,
                           "options": {k: v for k, v in vars(args).items() if k not in {
                               "dry_run", "confirmed", "expect", "verbose", "max_cost_cny", "direct"}}})
    return jobs, skipped, meta, meta_digest, binding


def verified_outputs(argv):
    """Return ordered, fully verified results. Never issue a quote, post or write."""
    try:
        args = build_parser().parse_args(["generate", *argv])
        if args.direct or args.confirmed or args.expect is not None or args.overwrite or args.allow_repeat:
            raise ArkError("只读核验不接受执行、覆盖或重复生成参数。")
        args.dry_run = args.skip_existing = True
        with open_ledger(readonly=True) as ledger:
            jobs, _, _, _, _ = _plan(args, ledger, readonly=True)
        return [{"inputs": [str(r["path"]) for r in j.refs], "output": str(j.output),
                 "input_sha256": [r["sha256"] for r in j.refs], "standard": j.opts.standard,
                 "view": j.opts.view, "zones": j.opts.zones,
                 "model": j.opts.model, "prompt_sha256": digest(j.prompt.encode()),
                 "size": j.opts.size, "background": j.opts.background,
                 "estimated_cny": j.estimate["total_cny"],
                 "sha256": j.cached["sha256"], "row": j.row} for j in jobs]
    except (SystemExit, OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        raise ArkError("无法只读核对参数、原件、成品或私有账本。") from exc


def _quote(args, jobs, skipped, cap, code, total):
    requests = [j for j in jobs if j.mode == "request"]
    reused = [j for j in jobs if j.mode in ("reuse", "duplicate")]
    within = cap is None or total <= cap
    rates = Counter((j.opts.model, len(j.refs), j.estimate["total_cny"]) for j in requests)
    doc = {
        "ok": True, "dry_run": True, "model": "per-plan" if args.plan else args.model,
        "prompt_source": jobs[0].prompt_source, "planned": len(jobs) + sum(s["reason"] == "plan-skip" for s in skipped),
        "images_to_send": sum(len(j.refs) for j in requests),
        "to_generate": len(requests), "skipped": len(skipped), "reused": len(reused),
        "same_batch_duplicates": sum(j.mode == "duplicate" for j in jobs),
        "price_breakdown": [{"model": model, "input_images_per_request": inputs,
                             "unit_cny": unit, "requests": count, "subtotal_cny": round(unit * count, 2)}
                            for (model, inputs, unit), count in rates.items()],
        "normalized_references": sum(r["normalized"] for j in requests for r in j.refs),
        "estimate": requests[0].estimate if len(requests) == 1 else {
            "count": len(requests), "total_cny": float(total),
            "note": "按去重后实际需要提交的请求估算，明细使用 --verbose 查看。"},
        "max_cost_cny": float(cap) if cap is not None else None,
        "within_budget": within, "sample": [j.preview() for j in requests[:PREVIEW_ROWS]],
        "expect": code, "note": "未发出生成请求，未上传图片。预演码不能代替用户对本次报价的确认。",
    }
    if code:
        doc["expires_in_seconds"] = QUOTE_TTL
    elif not within:
        doc["budget_note"] = "预估费用超过上限，未生成可执行确认码。"
    elif requests:
        doc["key_note"] = "未配置 ARK_API_KEY，仅供估价。配置后请重新预演。"
    if len(jobs) == 1:
        doc["prompt"] = jobs[0].prompt
    if args.verbose:
        doc.update(requests=[j.preview() for j in requests], skipped_list=skipped,
                   reused_list=[j.preview() for j in reused])
    return doc


# ------------------------------- Execution and receipts

def _record(job):
    return {
        "id": secrets.token_hex(12), "row": job.row, "ok": False, "pending": False, "requests": 0,
        **({"repair_of": job.repair_of} if job.repair_of else {}),
        "model": job.opts.model, "standard": job.opts.standard, "prompt_source": job.prompt_source,
        "view": job.opts.view, "zones": job.opts.zones,
        "inputs": [str(r["path"]) for r in job.refs],
        "targets": list(map(str, job.targets)), "input_md5": [r["md5"] for r in job.refs],
        "input_sha256": [r["sha256"] for r in job.refs],
        "upload_sha256": [r["upload_sha256"] for r in job.refs],
        "prompt": job.prompt, "prompt_sha256": digest(job.prompt.encode()),
        "prompt_sha1": hashlib.sha1(job.prompt.encode(), usedforsecurity=False).hexdigest(),
        "request": job.request(), "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cost_estimate_cny": None,
    }


def _payload(job):
    images = [_data_uri(ref) for ref in job.refs]
    payload = job.request()
    del payload["endpoint"]
    payload.update(prompt=job.prompt, stream=False, image=images[0] if len(images) == 1 else images)
    return payload


def _response(job, doc, record):
    if (not isinstance(doc, dict) or doc.get("error") or doc.get("model", job.opts.model) != job.opts.model
            or not isinstance(doc.get("data"), list) or len(doc["data"]) != 1):
        raise ArkError("模型或返回数量不符，未保存图片，请核对账单。")
    usage = doc.get("usage") or {}
    if (not isinstance(usage, dict) or usage.get("input_images", len(job.refs)) != len(job.refs)
            or usage.get("generated_images", 1) != 1):
        raise ArkError("使用量回执与请求不符，请核对账单。")
    record["usage"] = {k: usage[k] for k in ("input_images", "generated_images", "output_tokens", "total_tokens")
                       if type(usage.get(k)) is int}
    item = doc["data"][0]
    if not isinstance(item, dict) or item.get("error") or not item.get(job.opts.response_format):
        raise ArkError("缺少对应格式的单张结果，请核对方舟回执。")
    blob = fetch_image_bytes(item, job.opts.timeout)
    info = _valid_output(blob, job, item)
    actual = estimate_cost(job.opts.model, len(job.refs), 1, f'{info["width"]}x{info["height"]}')
    if actual["total_cny"] != job.estimate["total_cny"]:
        raise ArkError("结果计价与报价不符，请核对账单。")
    info["reported_size"] = item.get("size")
    record["cost_estimate_cny"] = actual
    return blob, info


def _save(job, record, blob, info):
    info = dict(info, path=str(job.output))
    if len(job.targets) > 1:
        side = job.targets[1]
        flat = _flatten(blob)
        info.update(flattened_white=str(side), flattened_sha256=digest(flat))
        _atomic_write(side, flat, job.before[1])
    _atomic_write(job.output, blob, job.before[0])
    record.update(ok=True, pending=False, written=[info])


def _run_batch(args, jobs, key, ledger, meta_stream):
    records = {}
    stopped = threading.Event()
    serial = threading.Lock()

    def work(job):
        started = time.monotonic()
        rec = _record(job)

        def retry():
            ledger.retry(rec["id"])
            rec.pop("provider_request_id", None)
            rec["requests"] += 1

        try:
            if stopped.is_set():
                raise ArkError("前项异常，本项未提交。")
            if any(_snapshot(p) != old for p, old in zip(job.targets, job.before)):
                raise ArkError("目标已变化，未执行此项。")
            if job.mode == "request":
                payload = _payload(job)
                if stopped.is_set():
                    raise ArkError("前项异常，本项未提交。")
                ledger.begin(job.action, job.output, job.estimate["total_cny"], rec)
                rec.update(requests=1, pending=True)
                doc = post_generate(payload, key, args.timeout, args.retries, on_retry=retry, receipt=rec)
                blob, info = _response(job, doc, rec)
            else:
                if any(digest(_read_blob(r["path"], MAX_INPUT_BYTES)) != r["sha256"] for r in job.refs):
                    raise ArkError("参考图在预检后发生变化，未复用。")
                source = job.cached
                if job.duplicate:
                    first = records[job.duplicate]
                    if not first["ok"]:
                        raise ArkError("同批首件未成功，未复用。")
                    source = first["written"][0]
                blob = _read_blob(Path(source["path"]))
                if digest(blob) != source["sha256"]:
                    raise ArkError("复用源在预检后变化，未复制。")
                info = {k: source[k] for k in ("width", "height", "format", "mode", "has_alpha",
                                               "background", "bytes", "sha256")}
                rec.update(reused=True, reuse_from=source["path"],
                           cost_estimate_cny={"inputs_cny": 0.0, "outputs_cny": 0.0, "total_cny": 0.0})
            _save(job, rec, blob, info)
        except Rejected as exc:
            rec.update(pending=False, error=str(exc), cost_estimate_cny={"total_cny": 0.0})
        except Exception as exc:
            # Never pass through provider error bodies, exception reprs, signed
            # download URLs, tokens or image data.
            error = str(exc) if isinstance(exc, ArkError) else "请求或文件处理异常。"
            rec.update(error=error, cost_estimate_cny=None if rec["pending"] else {"total_cny": 0.0})
        rec["elapsed_s"] = round(time.monotonic() - started, 2)
        if not rec["ok"]:
            stopped.set()
        with serial:
            try:
                if rec["requests"] or rec["ok"]:
                    ledger.finish(job.action, job.output, rec)
                _append_meta(meta_stream, rec)
            except (OSError, sqlite3.Error):
                stopped.set()
                rec["receipt_error"] = "回执写入异常，请先核对私有账本和成品，不要盲目重试。"
            records[job.row] = rec

    for job in jobs:
        if job.mode == "reuse":
            work(job)
    requests = [job for job in jobs if job.mode == "request"]
    if args.concurrency > 1 and len(requests) > 1:
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            list(pool.map(work, requests))
    else:
        for job in requests:
            work(job)
    for job in jobs:
        if job.mode == "duplicate":
            work(job)
    return [records[i] for i in sorted(records)]


def _open_meta(path, expected):
    if _snapshot(path) != expected:
        raise ArkError("--meta 已变化，未执行。")
    flags = os.O_APPEND | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    if expected is None:
        flags |= os.O_EXCL | os.O_CREAT
    fd = os.open(path, flags, 0o600)
    return os.fdopen(fd, "a", encoding="utf-8")


def _execute(args, jobs, skipped, meta, meta_digest, ledger, key, key_source, cap, total):
    started = time.monotonic()
    for job in jobs:
        if job.mode != "skip":
            for p, before in zip(job.targets, job.before):
                p.parent.mkdir(parents=True, exist_ok=True)
                if _snapshot(p) != before:
                    raise ArkError("任务开始前文件发生变化，请重新预演。")
    if meta and any(j.mode != "skip" for j in jobs):
        meta.parent.mkdir(parents=True, exist_ok=True)
        with _open_meta(meta, meta_digest) as stream:
            records = _run_batch(args, jobs, key, ledger, stream)
    else:
        records = _run_batch(args, jobs, key, ledger, None)
    success = [r for r in records if r["ok"]]
    errors = [r for r in records if not r["ok"] or r.get("receipt_error")]
    reused = [r for r in success if r.get("reused")]
    pending = [r for r in records if r["pending"]]
    known = round(sum(r["cost_estimate_cny"]["total_cny"] for r in success), 2)
    result = {
        "ok": not errors, "model": "per-plan" if args.plan else args.model,
        "planned": len(records) + len(skipped), "requests": sum(r["requests"] for r in records),
        "images_sent": sum(r["requests"] * len(r["inputs"]) for r in records),
        "succeeded": len(success) - len(reused), "failed": len(records) - len(success),
        "pending": len(pending), "pending_ids": [r["id"] for r in pending],
        "reused": len(reused), "skipped": len(skipped), "images_count": len(success),
        "cost_estimate_cny": None if pending else known, "known_cost_estimate_cny": known,
        "pre_estimate_cny": float(total), "max_cost_cny": float(cap) if cap is not None else None,
        "elapsed_s": round(time.monotonic() - started, 3),
        "key_source": "file" if key_source and key_source.startswith("file:") else key_source,
        "prompt_source": jobs[0].prompt_source, "errors": errors[:MAX_ERROR_ROWS],
        "errors_total": len(errors),
        "next": ("存在待核请求，先用 pending 查记录并核对方舟账单，禁止盲目重发。" if pending else
                 "对照原图核对商品、图案、文字与附件，再执行本地收尾和质量验收。"),
    }
    if args.verbose or result["planned"] <= 3:
        result.update(images=[r["written"][0] for r in success], records=success,
                      usage=[r.get("usage") for r in success if not r.get("reused")],
                      skipped_list=skipped, reused_list=reused)
    else:
        result.update(skipped_sample=skipped[:PREVIEW_ROWS], reused_sample=reused[:PREVIEW_ROWS])
    if meta and records:
        result["meta_written"] = str(meta)
    return result


def _check_history(jobs, ledger, *, repeat=False, repairs=None):
    """An edited prompt, renamed input or changed model must not silently bill again."""
    import recognize
    import triage
    work = recognize.home_ok()
    lookup = {}
    for job in jobs:
        ref = job.refs[0]
        if job.mode != "request":
            if job.cached and triage.rejected(work, ref["sha256"], job.cached["sha256"], job.opts.standard):
                raise ArkError(f"第 {job.row} 项有已退回的复用图。先分拣、处理该项，不可更换样图后继续付费。")
            continue
        job.repair_of = (repairs or {}).get(job.row)
        if not repeat and not job.repair_of and triage.has_candidate(work, ref["sha256"]):
            raise ArkError(f"第 {job.row} 项已有本地候选。先 review 对照分拣，只有明确退回项才可按要求返工。")
        for value in (ref["sha256"], ref["upload_sha256"]):
            lookup.setdefault(value, {})[job.row] = job
    prior = {}
    for source, sent, state, receipt in ledger.prior_sources(set(lookup)):
        matched = {**lookup.get(source, {}), **lookup.get(sent, {})}
        for no, job in matched.items():
            if state == "pending":
                raise ArkError(f"第 {no} 项同一原片有待核请求，请查 pending。换提示词、模型或目录也不能重发。")
            if not receipt.get("reused"):
                prior.setdefault(no, (state, receipt))
    if not repeat:
        for no, (state, record) in prior.items():
            actual = (record.get("written") or [{}])[0].get("sha256")
            if (state != "done" or not actual or actual != (repairs or {}).get(no)
                    or record.get("repair_of") == actual):
                raise ArkError(f"第 {no} 项原片已有生成或计费记录。先用 recover 找回候选、review 逐项核对。"
                               "改提示词不能再次扣费，明确要求返工时仅处理已拒收项。")


def cmd_generate(args, *, selection=None, batch=None, repairs=None):
    cap = _cap(args.max_cost_cny)
    if args.direct and (args.dry_run or args.confirmed or args.expect is not None or
                        args.overwrite or args.retries or args.allow_repeat):
        raise ArkError("直接处理不能混用询价、确认码、重试、重复付费或覆盖参数。")
    if args.dry_run and (args.expect is not None or args.confirmed):
        raise ArkError("--dry-run 不接受执行确认参数。")
    with open_ledger() as ledger:
        jobs, skipped, meta, meta_digest, binding = _plan(args, ledger, selection=selection)
        total = sum((Decimal(str(j.estimate["total_cny"])) for j in jobs if j.mode == "request"),
                    Decimal("0"))
        key, key_source = resolve_key() if total else (None, None)
        if key and len(key) >= 8 and any(key in j.prompt for j in jobs):
            raise ArkError("提示词包含方舟凭据，未显示、保存或提交。")
        if batch is not None or repairs:
            binding = fingerprint([binding, batch, repairs])
        requested = [j for j in jobs if j.mode == "request"]
        # A raw plan has no evidence that a human or a vision host checked
        # the first result. Only an explicitly quoted small manual selection
        # or a same-photo two-model comparison can bypass staged processing.
        compare = (len(jobs) == 2 and {j.opts.model for j in jobs} == set(COMPARISON_MODELS)
                   and jobs[0].refs == jobs[1].refs and jobs[0].prompt == jobs[1].prompt)
        raw_limit = DEFAULT_CONCURRENCY if args.confirmed and selection is None else 1
        staged_only = batch is None and len(requested) > raw_limit and not compare
        bound = fingerprint([binding, key, str(total)]) if key and not args.direct else None
        cap_text = str(cap.normalize()) if cap is not None else None
        if total:
            # Reconcile the source before offering to spend again, including
            # when an old version used a different clean-up prompt.
            _check_history(jobs, ledger, repeat=args.allow_repeat, repairs=repairs)
        if repairs and any(j.row in repairs and (j.cached or {}).get("sha256") == repairs[j.row]
                           for j in jobs):
            raise ArkError("命中已拒收的旧版本。未重新计费，请按实物核对修订要求。")
        if args.dry_run:
            # Unstaged previews remain useful as estimates. No bulk execution
            # ticket may be created for an uninspected directory.
            needs_brief = batch is None and not compare and len(requested) > (
                DEFAULT_CONCURRENCY if selection is None else 1)
            code = ledger.issue(bound, cap_text) if key and not needs_brief and (cap is None or total <= cap) else None
            report = _quote(args, jobs, skipped, cap, code, total)
            if needs_brief:
                report.pop("key_note", None)
                report.update(needs_brief=True, next="仅估价。批量请用 inspect 逐图核实，再用 quote --brief。")
            return report
        if cap is not None and total > cap:
            raise ArkError(f"预估费用 {total:.2f} 元超过上限 --max-cost-cny {cap} 元。")
        if total:
            if staged_only:
                raise ArkError("批量生成不能整批直接提交。请先 inspect 核实主体、外物和标签，"
                               "再用 cutout --brief 分组验样。未上传。")
            if not key:
                if args.direct:
                    return {"ok": False, "status": "needs_key", "network": False, "images_sent": 0,
                            "requests": 0, "new_cost_cny": "0.00",
                            "next": "请通过 setup --prompt-key 在本机隐藏输入框配置火山方舟 API Key。"}
                raise ArkError("未配置火山方舟 ARK_API_KEY，无法提交。")
            if args.direct:
                # The exact in-memory job list has passed the optional budget
                # check above. Never issue/replay a ticket or re-plan it.
                cap = total
            else:
                if not args.confirmed or not args.expect or cap is None:
                    raise ArkError("明确处理用 --direct。接受预演报价用 --confirmed --expect 和 --max-cost-cny。")
                ledger.consume(args.expect, bound, cap_text)
        elif args.expect is not None or args.confirmed:
            raise ArkError("本批无需提交，不能使用旧确认码。请核对最新预演。")
        if batch is not None and total:
            import batches
            return batches.begin(batch, args, jobs, meta, meta_digest, ledger, key, key_source, total, repairs)
        return _execute(args, jobs, skipped, meta, meta_digest, ledger, key, key_source, cap, total)



def cmd_estimate(args):
    out = estimate_cost(norm_model(args.model), args.inputs, args.images, args.size)
    if out.get("total_cny") is None:
        raise ArkError(out["note"])
    if args.batches < 1:
        raise ArkError("--batches 须为正整数。")
    out["per_batch"] = {"requests": args.batches, "total_cny": round(out["total_cny"] * args.batches, 2)}
    out["quote_rule"] = "仅估价，不上传。按清单询价用 generate --dry-run。明确要求处理用 --direct。"
    return out


def cmd_models(_args):
    out = []
    for mid, spec in MODELS.items():
        out.append({
            "model": mid, "label": spec["label"],
            "input_image_cny": spec["input_image_cny"],
            "first_input_free": spec["first_input_free"],
            "output_tiers": [{"max_pixels": lim, "cny": price, "note": note} for lim, price, note in spec["output_tiers"]],
            "max_ref_images": spec["max_ref_images"],
            "transparent": spec["transparent"],
            "notes": spec["notes"],
            "recommended": mid == DEFAULT_MODEL,
        })
    return {
        "default_model": DEFAULT_MODEL, "default_size": DEFAULT_SIZE,
        "default_concurrency": DEFAULT_CONCURRENCY,
        "default_max_cost_cny": None,
        "endpoint": ENDPOINT,
        "examples": {
            "seedream50_flash_edit": {"inputs_cny": 0.0, "outputs_cny": 0.12, "total_cny": 0.12},
            "seedream55_1600_edit": {"inputs_cny": 0.05, "outputs_cny": 0.13, "total_cny": 0.18},
            "seedream55_2k_edit": {"inputs_cny": 0.05, "outputs_cny": 0.23, "total_cny": 0.28},
        },
        "models": out,
    }


def build_parser():
    parser = SafeParser(description=__doc__, allow_abbrev=False,
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("generate", allow_abbrev=False, help="发起生成式重绘（联网、计费；支持 --plan 批量）")
    g.add_argument("--input", "-i", nargs="+", help="原图路径；批量时每张一次请求，--bundle 时作为多参考图同一次请求")
    g.add_argument("--plan", help="批量计划文件（JSONL / JSON 数组 / CSV）：每行一张唯一图的 input、subject/prompt、remove、keep、fringe、extra、out 等；与 --input 二选一")
    g.add_argument("--out", help="输出文件（批量多输入时用 --out-dir）")
    g.add_argument("--out-dir", dest="out_dir", help="输出目录（批量命名 <stem>_gen.png；--plan 行未写 out 时的默认目录）")
    g.add_argument("--prompt", help="自定义画面要求。仍附加所选成品规范，与 --prompt-file 二选一")
    g.add_argument("--prompt-file", dest="prompt_file", help="提示词文件路径")
    g.add_argument("--subject", help="商品名（英文更稳，如 'plaid wool scarf'）；用内置模板时必填")
    g.add_argument("--standard", choices=["clean", "preserve"], default="clean",
                   help="clean 全品类零文字、零品牌标识、零挂牌。preserve 按要求保留原字原标。")
    g.add_argument("--zones", help=regions.HELP)
    g.add_argument("--view", choices=["original", "flat-lay"], default="original",
                   help="默认保留原摆法。仅明确要求展开时使用 flat-lay，原图后必须附同款同色平铺参考图。")
    g.add_argument("--remove", help="要移除的外物清单，如左下火焰章、右上促销框、束带、成叠吊牌和挂绳")
    g.add_argument("--keep", help="要锁定的商品特征（默认 same material, same pattern, same colours, same proportions）")
    g.add_argument("--label", help="补充标签细节。none / auto 不追加，成品标准由 --standard 控制。")
    g.add_argument("--fringe", help="仅在商品确有流苏等细节时显式指定")
    g.add_argument("--extra", help="追加一句话")
    g.add_argument("--model", type=norm_model, default=DEFAULT_MODEL,
                   help="flash（默认）、5.0-flash、5.5 或对应的完整模型 ID")
    g.add_argument("--size", default=DEFAULT_SIZE, help=f"输出尺寸：1K/1.5K/2K 或 WxH（默认 {DEFAULT_SIZE}）")
    g.add_argument("--background", choices=["opaque", "transparent", "auto"], default="opaque")
    g.add_argument("--output-format", dest="output_format", choices=["png", "jpeg"], default="png")
    g.add_argument("--response-format", dest="response_format", choices=["b64_json", "url"], default="b64_json")
    g.add_argument("--bundle", action="store_true", help="把全部 --input 作为同一次请求的多张参考图（融合或多角度）")
    g.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY,
                   help=f"批量并发请求数（默认 {DEFAULT_CONCURRENCY}；官方限流 50 IPM）")
    g.add_argument("--timeout", type=float, default=300.0, help="单次请求超时秒数（默认 300）")
    g.add_argument("--retries", type=int, default=0, help="仅明确 429 限流拒绝时重试，0–3 次，默认不重试")
    g.add_argument("--flatten-white", dest="flatten_white", action="store_true",
                   help="透明底输出时另存 <stem>_white.png（合成纯白底，需要 Pillow）")
    g.add_argument("--skip-existing", dest="skip_existing", action="store_true",
                   help="核验输出、附图、原图和私有回执一致后跳过，与 --overwrite 互斥")
    g.add_argument("--max-cost-cny", help="收费执行的明确人民币上限，必须为正数")
    g.add_argument("--direct", action="store_true", help="按本次明确处理指令直接执行，可能上传并收费，不用于询价")
    g.add_argument("--confirmed", action="store_true", help="用户已确认本次上传内容和报价")
    g.add_argument("--expect", help="本次 --dry-run 生成的一次性确认码")
    g.add_argument("--allow-repeat", action="store_true", help="明确接受重复付费后使用，直接处理禁用，同批去重且待核项不可重发")
    g.add_argument("--meta", help="逐项追加专用 JSONL 回执，不从外部清单直接信任旧结果")
    g.add_argument("--overwrite", action="store_true", help="允许覆盖已存在的输出文件")
    g.add_argument("--verbose", action="store_true", help="打印全部请求与完整 records（大batch 默认只给摘要与抽样）")
    g.add_argument("--dry-run", action="store_true", help="只校验参数并打印请求规划与估价，不发请求、不扣费")

    e = sub.add_parser("estimate", allow_abbrev=False, help="下单前报价（不联网）")
    e.add_argument("--model", type=norm_model, default=DEFAULT_MODEL,
                   help="flash（默认）、5.0-flash、5.5 或对应的完整模型 ID")
    e.add_argument("--size", default=DEFAULT_SIZE)
    e.add_argument("--inputs", type=int, default=1, help="每张输出的参考图张数（默认 1）")
    e.add_argument("--images", type=int, default=1, help="每次请求的输出图张数（普通生图=1）")
    e.add_argument("--batches", type=int, default=1, help="批量：生成多少张（默认 1）")

    sub.add_parser("models", allow_abbrev=False, help="列出内置模型、价表与推荐规格")
    sub.add_parser("pending", allow_abbrev=False, help="列出结果或扣费待核实的提交，不联网")
    reconcile = sub.add_parser("reconcile", allow_abbrev=False, help="仅在逐项核对方舟账单后记录结果，不提交")
    reconcile.add_argument("--id", required=True)
    reconcile.add_argument("--outcome", required=True, choices=["not-billed", "billed"])
    reconcile.add_argument("--evidence", required=True, help="非敏感核对回执编号，仅留摘要")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        if args.cmd == "generate":
            result = cmd_generate(args)
        elif args.cmd == "estimate":
            result = cmd_estimate(args)
        elif args.cmd == "models":
            result = cmd_models(args)
        else:
            with open_ledger() as ledger:
                if args.cmd == "pending":
                    items = list(ledger.pending())
                    result = {"ok": True, "pending": len(items), "items": items, "requests": 0}
                else:
                    result = ledger.reconcile(args.id, args.outcome, args.evidence)
    except ArkError as exc:
        result = {"ok": False, "error": str(exc)}
    except (OSError, RuntimeError, ValueError, OverflowError, csv.Error, sqlite3.Error):
        result = {"ok": False, "error": "文件、计划或账本异常，请核对格式、路径、权限和 pending 状态。"}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok", True) else 2


if __name__ == "__main__":
    sys.exit(main())
