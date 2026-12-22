#!/usr/bin/env python3
"""电商美工 · 火山方舟 Seedream 生成式重绘 CLI（单图/批量/计划文件）。

用法（从技能目录运行）：
  python3 -B scripts/arkgen.py models
  python3 -B scripts/arkgen.py estimate --size 1600x1600 --batches 100
  python3 -B scripts/arkgen.py generate --input orig.jpg --out gen.png \\
      --subject "plaid wool scarf" --remove "paper tag; wooden floor" \\
      --keep "same plaid pattern, folds and colors" --fringe "fringe"
  python3 -B scripts/arkgen.py generate --plan plan.jsonl --out-dir gen/ \\
      --meta gen/meta.jsonl --skip-existing --max-cost-cny 200

量产（--plan JSONL/CSV）：
- 每行一张唯一图：input（必填）、prompt 或 subject、remove、keep、label、fringe、extra、
  out（可选）、model、size、background、skip。
- 与 --meta 联用：同输入+同提示词+同模型尺寸的成功记录会直接复用旧图，不重复扣费；
  已存在输出可用 --skip-existing 断点续跑；--max-cost-cny（默认 50 元，0=不限）在发请求前拦截超预算批次。

红线：
- 这是本技能唯一允许联网与计费的脚本；调用前先 estimate 并把“张数 × 单价 × 人民币”报给用户确认。
- API Key 只从环境变量 ARK_API_KEY 或本机凭据文件读取，不写入技能包、日志、交付目录，也绝不打印。
- watermark 恒为 false；不做本地抠图/matting；生成结果必须再走 finalize.py 对齐、纯白归一与 6–8x 验收。
- 计费按响应 data[].size 的实际像素档位（5.5：≤261 万 0.13 元、≤463 万 0.23 元、≤830 万 0.52 元），另加输入图 0.05 元/张。
"""

import argparse
import base64
import csv
import hashlib
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_MODEL = "doubao-seedream-5-5-261028"
ENDPOINT = "https://ark.cn-beijing.volces.com/api/v3/images/generations"
DEFAULT_SIZE = "1600x1600"
DEFAULT_CONCURRENCY = 4
DEFAULT_MAX_COST_CNY = 50.0
PREVIEW_ROWS = 5
MAX_ERROR_ROWS = 50
MAX_INPUT_ASPECT = 16.0

# 官方基础价（元，2026-12-22 核对；实际扣费以火山方舟账单为准）。
# output_tiers: [(像素上限, 元/张, 档位说明)]；上限 None 表示不分档按张计费。
MODELS = {
    "doubao-seedream-5-5-261028": {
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
        "notes": "最新模型：多轮精准编辑、原生透明底、图层拆分、富文本 OCR；单图编辑默认首选。",
    },
    "doubao-seedream-5-0-pro-260628": {
        "label": "Seedream 5.0 pro",
        "input_image_cny": 0.02,
        "first_input_free": True,
        "output_tiers": [
            (2610000, 0.30, "<=261万像素"),
            (4630000, 0.60, "261万-463万像素"),
        ],
        "max_ref_images": 10,
        "transparent": "图生 RGBA 仅支持单张透明参考图",
        "notes": "首张输入免费、第 2 张起 0.02；支持标准+极速提示词优化；单张成本高于 5.5。",
    },
    "doubao-seedream-5-0-flash-260915": {
        "label": "Seedream 5.0 flash",
        "input_image_cny": 0.0,
        "first_input_free": True,
        "output_tiers": [(None, 0.12, "按张（输入免费）")],
        "max_ref_images": 10,
        "transparent": "不支持图生 RGBA（见官方文档）",
        "notes": "量产最低价候选；实测流苏/纹理稳定性低于 5.5（0.12 vs 0.18 元/张差 6 分钱），仅在预算极度敏感的大批量作备选。",
    },
    "doubao-seedream-4-0-20260415": {
        "label": "Seedream 4.0",
        "input_image_cny": 0.0,
        "first_input_free": True,
        "output_tiers": [(None, 0.20, "按张")],
        "max_ref_images": 14,
        "transparent": "图生 RGBA 需输入带透明且仅 1 张参考图",
        "notes": "上一代老档；支持 sequential_image_generation（组图）与流式；本技能主流程不依赖组图。",
    },
}

EXT_MIME = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".webp": "image/webp", ".bmp": "image/bmp", ".tif": "image/tiff", ".tiff": "image/tiff",
}
MAX_INPUT_BYTES = 30 * 1024 * 1024


class ArkError(Exception):
    pass


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数无效。请看 --help。\n")


# ---------------------------------------------------------------- 凭据

def key_candidates():
    env_file = os.environ.get("ECOMMERCE_ARK_KEY_FILE")
    paths = []
    if env_file:
        paths.append(Path(env_file).expanduser())
    paths.extend([
        Path.home() / ".workbuddy" / "credentials" / "ark.json",
        Path.home() / ".config" / "ecommerce-artwork" / "ark.json",
    ])
    return paths


def _read_key_file(path):
    try:
        text = path.read_text("utf8").strip()
    except OSError:
        return None
    if not text:
        return None
    if text.startswith("{"):
        try:
            doc = json.loads(text)
        except ValueError:
            return None
        val = doc.get("api_key") or doc.get("ARK_API_KEY")
        return val.strip() if isinstance(val, str) and val.strip() else None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("ARK_API_KEY="):
            line = line.split("=", 1)[1].strip().strip("\"'")
        return line or None
    return None


def resolve_key():
    env = os.environ.get("ARK_API_KEY", "").strip()
    if env:
        return env, "env:ARK_API_KEY"
    for path in key_candidates():
        value = _read_key_file(path)
        if value:
            return value, "file:" + str(path)
    return None, None


# ---------------------------------------------------------------- 价表与估算

def norm_model(model_id):
    return (model_id or "").strip()


def size_to_pixels(size):
    """把官方 size 写法折成约定像素数，用于下单前估算；None 表示无法解析。"""
    if not size:
        return 2048 * 2048  # 5.5 默认 2K
    s = str(size).strip().lower().replace("×", "x")
    presets = {"1k": 1024 * 1024, "1.5k": 1536 * 1536, "2k": 2048 * 2048}
    if s in presets:
        return presets[s]
    m = re.match(r"^(\d+)\s*[x*]\s*(\d+)$", s)
    if m:
        return int(m.group(1)) * int(m.group(2))
    return None


def tier_price(model_id, pixels):
    """返回 (元/张, 档位说明)；未知模型或无法解析返回 (None, None)。"""
    spec = MODELS.get(model_id)
    if not spec or not pixels:
        return None, None
    tiers = spec["output_tiers"]
    for limit, price, name in tiers:
        if limit is None or pixels <= limit:
            return price, name
    limit, price, name = tiers[-1]
    return price, name


def estimate_cost(model_id, n_inputs, n_outputs=1, size=None):
    spec = MODELS.get(model_id)
    pixels = size_to_pixels(size)
    if spec is None:
        return {
            "known_model": False,
            "model": model_id,
            "total_cny": None,
            "note": "模型不在内置价表内，无法估算；请查火山方舟官方价格后再报价。",
        }
    billed_inputs = max(0, n_inputs - 1) if spec["first_input_free"] else n_inputs
    inputs_cny = round(billed_inputs * spec["input_image_cny"], 4)
    unit, tier_name = tier_price(model_id, pixels)
    outputs_cny = None if unit is None else round(n_outputs * unit, 4)
    total = None if outputs_cny is None else round(inputs_cny + outputs_cny, 4)
    return {
        "known_model": True,
        "model": model_id,
        "label": spec["label"],
        "size": size,
        "output_pixels": pixels,
        "output_tier": tier_name,
        "output_unit_cny": unit,
        "input_images": n_inputs,
        "billed_input_images": billed_inputs,
        "inputs_cny": inputs_cny,
        "output_images": n_outputs,
        "outputs_cny": outputs_cny,
        "total_cny": total,
        "note": "按官方基础价（元）估算，不含账户折扣；实际按响应 data[].size 的像素档位结算，以账单为准。",
    }


# ---------------------------------------------------------------- 提示词模板

DEFAULT_REMOVE = "any other objects, props, tags, cards, strings, beads, hands or background items"
DEFAULT_KEEP = "same material, same pattern, same colours, same proportions"
DEFAULT_LABEL = (
    "All sewn labels / printed marks on the {subject} must be plain blank: completely empty "
    "fabric in the label's own colour with no letters, no numbers, no logo, no symbols and no "
    "printed text at all; do not draw any text anywhere in the image."
)
BG_LINE = "Background must be uniform pure white #FFFFFF, no shadow, no gray cast, no halo, no extra objects."


def _split_items(text):
    if not text:
        return []
    parts = re.split(r"[;；\n]", str(text))
    return [p.strip().rstrip(".") for p in parts if p.strip()]


def build_prompt(subject, remove=None, keep=None, label=None, fringe="fringe, edges", extra=None):
    """按 references/generation.md 的固定模板拼装英文提示词。

    label/fringe 传 "none" 可去掉对应句子；label 传其它自定义文本时原样插入。
    """
    subject = (subject or "").strip()
    if not subject:
        raise ArkError("需要 --subject（商品名，如 \"plaid wool scarf\"）或直接给 --prompt/--prompt-file。")
    remove_items = _split_items(remove)
    remove_text = "; ".join(remove_items) if remove_items else DEFAULT_REMOVE
    keep_text = (keep or "").strip() or DEFAULT_KEEP

    lines = [
        "Edit image 1 into a clean professional pure-white-background e-commerce product photo "
        f"showing ONLY the {subject}.",
        f"Remove completely: {remove_text}; everything that is not the {subject} itself.",
        f"The {subject} must remain exactly the same product: {keep_text}; do not move, rotate, "
        "zoom, crop, mirror or recompose it; keep identical framing.",
    ]
    if label is None or str(label).strip().lower() != "none":
        label_text = (label or "").strip()
        if not label_text or label_text.lower() == "auto":
            label_text = DEFAULT_LABEL.format(subject=subject)
        elif "{subject}" in label_text:
            label_text = label_text.replace("{subject}", subject)
        lines.append(label_text)
    if fringe is None or str(fringe).strip().lower() != "none":
        lines.append(
            f"Keep the silhouette, corners, edges and {str(fringe).strip()} complete and natural, "
            "with individual strands and soft tapered tips; do not shorten, cut, blunt, clump or fuse them."
        )
    lines.append(BG_LINE)
    if extra and str(extra).strip():
        lines.append(str(extra).strip())
    return "\n".join(lines)


def resolve_prompt(args):
    if args.prompt and args.prompt_file:
        raise ArkError("--prompt 与 --prompt-file 只能给一个。")
    if args.prompt_file:
        path = Path(args.prompt_file).expanduser()
        if not path.is_file():
            raise ArkError(f"找不到提示词文件：{path}")
        text = path.read_text("utf8").strip()
        if not text:
            raise ArkError("提示词文件为空。")
        return text, "file:" + str(path)
    if args.prompt:
        text = args.prompt.strip()
        if not text:
            raise ArkError("--prompt 为空。")
        return text, "inline"
    text = build_prompt(
        args.subject, remove=args.remove, keep=args.keep, label=args.label,
        fringe=args.fringe, extra=args.extra,
    )
    return text, "template"


# ---------------------------------------------------------------- 计划、校验与小工具

def _truthy(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on", "是", "跳过", "skip"}


def _sha1_text(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _file_md5(path):
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_bytes(dest, blob):
    """先写同目录临时文件再原子替换，避免中断后留下半截文件被当成已完成。"""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.part-{os.getpid()}-{time.time_ns()}")
    try:
        with open(tmp, "wb") as fh:
            fh.write(blob)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def image_kind(blob):
    if blob[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if blob[:3] == b"\xff\xd8\xff":
        return "jpeg"
    return None


def _jpeg_dimensions(blob):
    i, n = 2, len(blob)
    while i + 9 < n:
        if blob[i] != 0xFF:
            i += 1
            continue
        marker = blob[i + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if i + 4 > n:
            return None
        seglen = int.from_bytes(blob[i + 2:i + 4], "big")
        if seglen < 2:
            return None
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if i + 9 <= n:
                h = int.from_bytes(blob[i + 5:i + 7], "big")
                w = int.from_bytes(blob[i + 7:i + 9], "big")
                return (w, h)
            return None
        i += 2 + seglen
    return None


def image_dimensions(blob):
    info = _png_info(blob)
    if info and info.get("width") and info.get("height"):
        return info["width"], info["height"]
    if blob[:3] == b"\xff\xd8\xff":
        return _jpeg_dimensions(blob)
    return None


def load_plan_rows(path):
    """读取 --plan：JSONL / JSON 数组 / CSV（带表头，逗号分隔）。"""
    p = Path(path).expanduser()
    if not p.is_file():
        raise ArkError(f"找不到计划文件：{p}")
    text = p.read_text("utf-8-sig")
    if p.suffix.lower() == ".csv":
        rows = [dict(r) for r in csv.DictReader(io.StringIO(text))]
    else:
        stripped = text.strip()
        if not stripped:
            raise ArkError(f"计划文件为空：{p}")
        if stripped.startswith("["):
            try:
                rows = json.loads(stripped)
            except ValueError as exc:
                raise ArkError(f"计划文件 JSON 解析失败：{exc}")
        else:
            rows = []
            for no, line in enumerate(stripped.splitlines(), 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError as exc:
                    raise ArkError(f"计划第 {no} 行 JSON 解析失败：{exc}")
    if not isinstance(rows, list) or not rows:
        raise ArkError("计划文件没有有效行。")
    cleaned = []
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ArkError(f"计划第 {i} 行不是对象（每行需为一张图的参数）。")
        cleaned.append({str(k): ("" if v is None else v) for k, v in row.items()})
    return cleaned


def meta_index(meta_path):
    """从已有 meta jsonl 建“输入 MD5 + 提示词 + 模型/尺寸/背景 -> 旧输出”的复用索引。"""
    idx = {}
    p = Path(meta_path).expanduser()
    if not p.is_file():
        return idx
    try:
        lines = p.read_text("utf-8", errors="replace").splitlines()
    except OSError:
        return idx
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or not row.get("ok") or row.get("reused_from"):
            continue
        md5s = row.get("input_md5")
        sha = row.get("prompt_sha1")
        written = row.get("written") or []
        req = row.get("request") or {}
        if not md5s or not sha or not written:
            continue
        src = written[0].get("path") if isinstance(written[0], dict) else None
        if not src or not Path(src).is_file():
            continue
        key = (tuple(md5s), sha, row.get("model"), req.get("size"), req.get("background"))
        idx.setdefault(key, src)
    return idx


# ---------------------------------------------------------------- 响应与图片工具

def _png_info(blob):
    if len(blob) > 26 and blob[:8] == b"\x89PNG\r\n\x1a\n" and blob[12:16] == b"IHDR":
        w = int.from_bytes(blob[16:20], "big")
        h = int.from_bytes(blob[20:24], "big")
        mode = {0: "L", 2: "RGB", 3: "P", 4: "LA", 6: "RGBA"}.get(blob[25], "?")
        return {"width": w, "height": h, "mode": mode}
    return None


def _error_detail(raw):
    text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw or "")
    try:
        doc = json.loads(text)
    except ValueError:
        return text.strip()[:400] or "(无响应体)"
    err = doc.get("error") if isinstance(doc, dict) else None
    if isinstance(err, dict):
        code = err.get("code") or err.get("type") or ""
        msg = err.get("message") or str(err)
        return f"{code} {msg}".strip()[:400]
    return text.strip()[:400] or "(无响应体)"


def post_generate(payload, api_key, timeout, retries, endpoint=ENDPOINT):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": "Bearer " + api_key,
    }
    last = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(endpoint, data=body, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            doc = json.loads(raw.decode("utf-8"))
            if isinstance(doc, dict) and doc.get("error"):
                raise ArkError("接口返回错误：" + _error_detail(raw))
            return doc
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read()
            except Exception:
                raw = b""
            detail = _error_detail(raw)
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(2.0 * (attempt + 1))
                continue
            hint = ""
            if exc.code == 401:
                hint = "（API Key 无效、过期或未开通该模型：请检查 ARK_API_KEY 与方舟控制台开通状态）"
            elif exc.code == 429:
                hint = "（触发限流：默认 50 IPM，请降低 --concurrency 或稍后重试）"
            raise ArkError(f"HTTP {exc.code}: {detail}{hint}")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = exc
            if attempt < retries:
                time.sleep(2.0 * (attempt + 1))
                continue
            raise ArkError(f"网络错误：{exc}")
    raise ArkError(f"请求失败：{last}")


def fetch_image_bytes(item, timeout):
    if item.get("b64_json"):
        try:
            return base64.b64decode(item["b64_json"])
        except Exception as exc:
            raise ArkError(f"b64_json 解码失败：{exc}")
    url = item.get("url")
    if not url:
        raise ArkError("响应缺少 b64_json 与 url。")
    req = urllib.request.Request(url, headers={"User-Agent": "ecommerce-artwork/3.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ArkError(f"下载结果图失败（url 24 小时有效）：{exc}")


def flatten_on_white(blob, dest):
    """把带透明通道的结果图合成到 #FFFFFF 并写出 PNG；需要 Pillow。"""
    try:
        from PIL import Image
    except ImportError:
        raise ArkError("--flatten-white 需要 Pillow，请先在已装依赖的 Python 下运行。")
    img = Image.open(io.BytesIO(blob))
    if img.mode in ("RGBA", "LA") or "transparency" in img.info:
        rgba = img.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        comp = Image.alpha_composite(bg, rgba).convert("RGB")
    else:
        comp = img.convert("RGB")
    comp.save(dest, "PNG", optimize=True)


def _ext_for(output_format):
    return ".png" if output_format == "png" else ".jpg"


def _load_input(path):
    path = Path(path).expanduser()
    if not path.is_file():
        raise ArkError(f"找不到输入图：{path}")
    blob = path.read_bytes()
    if len(blob) > MAX_INPUT_BYTES:
        raise ArkError(f"输入图超过 30MB 上限：{path}（{len(blob) / 1048576:.1f}MB）")
    dims = image_dimensions(blob)
    if dims:
        w, h = dims
        if w <= 0 or h <= 0 or (w / h) > MAX_INPUT_ASPECT or (h / w) > MAX_INPUT_ASPECT:
            raise ArkError(f"输入图宽高比超过 1:16–16:1 上限，官方会拒收：{path}（{w}x{h}）")
    mime = EXT_MIME.get(path.suffix.lower(), "image/jpeg")
    uri = "data:" + mime + ";base64," + base64.b64encode(blob).decode("ascii")
    return uri, hashlib.md5(blob).hexdigest()


def _data_uri(path):
    return _load_input(path)[0]


# ---------------------------------------------------------------- 生成

def _check_outputs_free(paths, overwrite):
    taken = [p for p in paths if p.exists()]
    if taken and not overwrite:
        raise ArkError("输出文件已存在（加 --overwrite 才覆盖）：" + ", ".join(str(p) for p in taken[:3]))


def _run_request(prompt, inputs, target_paths, opts, api_key):
    """发出一次请求；校验响应图、原子落盘并返回记录 dict。"""
    started = time.time()
    images, input_md5s = [], []
    for p in inputs:
        uri, md5 = _load_input(p)
        images.append(uri)
        input_md5s.append(md5)
    payload = {
        "model": opts.model,
        "prompt": prompt,
        "size": opts.size,
        "response_format": opts.response_format,
        "output_format": opts.output_format,
        "background": opts.background,
        "stream": False,
        "watermark": False,
    }
    payload["image"] = images[0] if len(images) == 1 else images

    doc = post_generate(payload, api_key, opts.timeout, opts.retries)
    elapsed = round(time.time() - started, 2)

    items = doc.get("data") or []
    if not items:
        raise ArkError("响应 data 为空：" + json.dumps(doc, ensure_ascii=False)[:300])

    written = []
    for idx, item in enumerate(items):
        blob = fetch_image_bytes(item, opts.timeout)
        if image_kind(blob) is None:
            raise ArkError(f"响应内容不是有效的 PNG/JPEG（前 16 字节 {blob[:16]!r}），未写入文件。")
        if idx == 0:
            dest = target_paths[0]
        else:
            stem = target_paths[0].stem
            dest = target_paths[0].with_name(f"{stem}_{idx + 1}{target_paths[0].suffix}")
        _atomic_write_bytes(dest, blob)
        info = _png_info(blob)
        row = {
            "path": str(dest),
            "bytes": len(blob),
            "reported_size": item.get("size"),
            "format": item.get("output_format") or opts.output_format,
            "background": item.get("background") or opts.background,
        }
        if info:
            row.update(info)
        if opts.flatten_white:
            flat = dest.with_name(dest.stem + "_white.png")
            flatten_on_white(blob, str(flat))
            row["flattened_white"] = str(flat)
        written.append(row)

    # 按响应 data[].size 的实际像素计费档位
    actual_pixels = []
    for item in items:
        px = size_to_pixels(item.get("size"))
        if px:
            actual_pixels.append(px)
    if not actual_pixels:
        expected = size_to_pixels(opts.size)
        actual_pixels = [expected] * len(items) if expected else []
    billed = sum((tier_price(opts.model, px)[0] or 0.0) for px in actual_pixels) if actual_pixels else 0.0
    spec = MODELS.get(opts.model)
    if spec:
        billed_inputs = max(0, len(inputs) - 1) if spec["first_input_free"] else len(inputs)
        input_cost = round(billed_inputs * spec["input_image_cny"], 4)
        output_cost = round(billed, 4)
        cost = round(input_cost + output_cost, 4)
    else:
        input_cost = output_cost = cost = None

    usage = doc.get("usage") or {}
    record = {
        "ok": True,
        "model": opts.model,
        "inputs": [str(Path(p)) for p in inputs],
        "input_md5": input_md5s,
        "prompt_sha1": _sha1_text(prompt),
        "written": written,
        "usage": usage,
        "cost_estimate_cny": {
            "inputs_cny": input_cost, "outputs_cny": output_cost, "total_cny": cost,
            "note": "按官方基础价与响应 data[].size 像素档位估算，以火山方舟账单为准。",
        } if spec else None,
        "elapsed_s": elapsed,
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "prompt": prompt,
        "request": {
            "size": opts.size, "background": opts.background,
            "output_format": opts.output_format, "response_format": opts.response_format,
            "watermark": False, "endpoint": ENDPOINT,
        },
    }
    return record


def _build_plan_plans(args, plan_rows, plan_dir):
    """把 --plan 的每一行转成执行计划（在花任何钱之前完成校验）。"""
    plans = []
    seen = {}
    base_out_dir = Path(args.out_dir).expanduser() if args.out_dir else None
    ext = _ext_for(args.output_format)
    for no, row in enumerate(plan_rows, 1):
        if _truthy(row.get("skip")):
            plans.append({"row": no, "skip": "plan-skip", "inputs": [], "targets": [],
                          "prompt": "", "prompt_source": None, "opts": None})
            continue
        raw_in = row.get("input")
        raw_inputs = raw_in if isinstance(raw_in, list) else [raw_in]
        raw_inputs = [x for x in raw_inputs if str(x or "").strip()]
        if not raw_inputs:
            raise ArkError(f"计划第 {no} 行缺少 input。")
        inputs = []
        for raw in raw_inputs:
            p = Path(str(raw)).expanduser()
            if not p.is_absolute():
                p = plan_dir / p
            if not p.is_file():
                raise ArkError(f"计划第 {no} 行找不到输入图：{p}")
            inputs.append(p)

        prompt = str(row.get("prompt") or "").strip()
        if not prompt:
            pf = str(row.get("prompt_file") or "").strip()
            if pf:
                pp = Path(pf).expanduser()
                if not pp.is_absolute():
                    pp = plan_dir / pp
                if not pp.is_file():
                    raise ArkError(f"计划第 {no} 行找不到 prompt_file：{pp}")
                prompt = pp.read_text("utf-8").strip()
                if not prompt:
                    raise ArkError(f"计划第 {no} 行 prompt_file 为空：{pp}")
            else:
                subject = str(row.get("subject") or "").strip()
                if not subject:
                    raise ArkError(f"计划第 {no} 行缺少 subject 或 prompt。")
                fringe = row.get("fringe")
                fringe = "fringe, edges" if fringe in (None, "") else str(fringe)
                label = row.get("label")
                label = None if label in (None, "") else str(label)
                prompt = build_prompt(
                    subject,
                    remove=str(row.get("remove") or "").strip() or None,
                    keep=str(row.get("keep") or "").strip() or None,
                    label=label,
                    fringe=fringe,
                    extra=str(row.get("extra") or "").strip() or None,
                )

        model = norm_model(str(row.get("model") or "").strip() or args.model)
        size = str(row.get("size") or "").strip() or args.size
        if size_to_pixels(size) is None:
            raise ArkError(f"计划第 {no} 行无法解析 size：{size}")
        background = str(row.get("background") or "").strip() or args.background
        if background not in ("opaque", "transparent", "auto"):
            raise ArkError(f"计划第 {no} 行 background 只能是 opaque/transparent/auto：{background}")
        if background == "transparent" and args.output_format != "png":
            raise ArkError(f"计划第 {no} 行 background=transparent 时 output_format 必须为 png。")

        opts = argparse.Namespace(**vars(args))
        opts.model, opts.size, opts.background = model, size, background

        raw_out = str(row.get("out") or "").strip()
        if raw_out:
            dest = Path(raw_out).expanduser()
            if not dest.is_absolute():
                dest = plan_dir / dest
        elif base_out_dir:
            dest = base_out_dir / (inputs[0].stem + "_gen" + ext)
        else:
            raise ArkError(f"计划第 {no} 行没有 out，且命令行未给 --out-dir。")
        if dest.suffix.lower() not in (".png", ".jpg", ".jpeg"):
            dest = dest.with_name(dest.name + ext)
        if dest in seen:
            raise ArkError(f"计划第 {no} 行输出与第 {seen[dest]} 行重复：{dest}")
        seen[dest] = no
        plans.append({"row": no, "skip": None, "inputs": inputs, "targets": [dest],
                      "prompt": prompt, "prompt_source": "plan", "opts": opts})
    if not any(not p["skip"] for p in plans):
        raise ArkError("计划文件所有行都被 skip，没有可执行任务。")
    return plans


def _copy_reuse(src, targets, opts):
    """把 meta 中已生成的旧结果复制到新目标（0 费用、不联网）。"""
    src = Path(src)
    target = targets[0]
    blob = src.read_bytes()
    if src.resolve() != target.resolve():
        _atomic_write_bytes(target, blob)
    row = {"path": str(target), "reused": True, "from": str(src), "bytes": len(blob)}
    if opts.flatten_white:
        flat = target.with_name(target.stem + "_white.png")
        flatten_on_white(blob, str(flat))
        row["flattened_white"] = str(flat)
    return row


def _reuse_entry(plan, src, note):
    """生成一条“复用旧结果”的 meta 记录（不调用接口、费用 0）。"""
    o = plan["opts"]
    wrow = _copy_reuse(src, plan["targets"], o)
    return {
        "ok": True, "reused": True, "reuse_from": src, "row": plan["row"], "model": o.model,
        "inputs": [str(p) for p in plan["inputs"]],
        "input_md5": plan["input_md5"], "prompt_sha1": plan["prompt_sha1"],
        "written": [wrow],
        "cost_estimate_cny": {"inputs_cny": 0.0, "outputs_cny": 0.0, "total_cny": 0.0, "note": note},
        "elapsed_s": 0.0,
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "prompt": plan["prompt"],
        "request": {"size": o.size, "background": o.background,
                    "output_format": o.output_format, "response_format": o.response_format,
                    "watermark": False, "endpoint": ENDPOINT},
    }


def cmd_generate(args):
    # 参数级校验（不花钱）
    if args.skip_existing and args.overwrite:
        raise ArkError("--skip-existing 与 --overwrite 不能同时使用。")
    if not args.plan and not args.input:
        raise ArkError("必须给 --input <原图...> 或 --plan <计划文件>。")
    if args.plan and args.input:
        raise ArkError("--plan 与 --input 不能同时使用。")
    if args.plan and args.bundle:
        raise ArkError("--plan 不支持 --bundle；多参考图请把计划行的 input 写成数组。")
    if args.concurrency < 1 or args.concurrency > 50:
        raise ArkError("--concurrency 允许 1–50（默认 4，官方限流 50 IPM）。")
    if args.size and size_to_pixels(args.size) is None:
        raise ArkError(f"无法解析 --size：{args.size}（可用 1K / 1.5K / 2K / 1600x1600 这类 WxH）。")
    if args.background == "transparent" and args.output_format != "png":
        raise ArkError("background=transparent 时必须 output_format=png（否则官方直接报错）。")
    model_arg = norm_model(args.model)

    if args.plan:
        plan_path = Path(args.plan).expanduser()
        plans = _build_plan_plans(args, load_plan_rows(plan_path), plan_path.parent)
    else:
        prompt, prompt_source = resolve_prompt(args)
        ext = _ext_for(args.output_format)
        n_inputs = len(args.input)
        if not args.bundle and n_inputs > 1 and not args.out_dir:
            raise ArkError("多张 --input 批量生成时必须给 --out-dir。")
        if args.bundle:
            if n_inputs > 1 and not (args.out or args.out_dir):
                raise ArkError("--bundle 模式必须给 --out 或 --out-dir。")
            spec = MODELS.get(model_arg)
            if spec and n_inputs > spec["max_ref_images"]:
                raise ArkError(f"{spec['label']} 最多 {spec['max_ref_images']} 张参考图。")
        opts = argparse.Namespace(**vars(args))
        opts.model = model_arg
        raw_plans = []
        if args.bundle:
            first = Path(args.input[0]).expanduser()
            if args.out:
                dest = Path(args.out).expanduser()
            else:
                dest = Path(args.out_dir).expanduser() / (first.stem + "_gen" + ext)
            raw_plans.append({"inputs": [Path(p).expanduser() for p in args.input], "targets": [dest]})
        else:
            for raw in args.input:
                src = Path(raw).expanduser()
                if n_inputs == 1 and args.out:
                    dest = Path(args.out).expanduser()
                else:
                    dest = Path(args.out_dir).expanduser() / (src.stem + "_gen" + ext)
                if dest.suffix.lower() not in (".png", ".jpg", ".jpeg"):
                    dest = dest.with_name(dest.name + ext)
                raw_plans.append({"inputs": [src], "targets": [dest]})
        seen = set()
        plans = []
        for i, item in enumerate(raw_plans, 1):
            for src in item["inputs"]:
                if not src.is_file():
                    raise ArkError(f"找不到输入图：{src}")
            tgt = item["targets"][0]
            if tgt in seen:
                raise ArkError(f"输出路径重复：{tgt}（批量时不同输入不能映射到同一输出）")
            seen.add(tgt)
            plans.append({"row": i, "skip": None, "inputs": item["inputs"], "targets": item["targets"],
                          "prompt": prompt, "prompt_source": prompt_source, "opts": opts})

    # 已存在输出：--skip-existing 跳过（断点续跑），否则未给 --overwrite 一律拒绝
    skipped = []
    active = []
    for plan in plans:
        if plan.get("skip"):
            skipped.append({"row": plan["row"], "reason": "plan-skip", "inputs": [], "targets": []})
            continue
        taken = [t for t in plan["targets"] if t.exists()]
        if taken:
            if args.skip_existing:
                skipped.append({
                    "row": plan["row"], "reason": "exists",
                    "inputs": [str(p) for p in plan["inputs"]],
                    "targets": [str(t) for t in plan["targets"]],
                })
                continue
            if not args.overwrite:
                raise ArkError("输出文件已存在（加 --overwrite 才覆盖，或加 --skip-existing 跳过已完成的）："
                               + ", ".join(str(t) for t in taken[:3]))
        active.append(plan)

    # 复用：--meta 里已有“同输入 MD5 + 同提示词 + 同模型/尺寸/背景”的成功记录 → 直接复制旧图，0 费用
    # 同批内完全相同的（输入 MD5、提示词、模型/尺寸/背景）也只请求一次，其余等待复用首件结果
    meta_path = Path(args.meta).expanduser() if args.meta else None
    reuse_idx = meta_index(meta_path) if meta_path else {}
    md5_cache = {}
    to_request, reused, dup_plans, seen_keys = [], [], [], {}
    for plan in active:
        md5s = []
        for src in plan["inputs"]:
            k = str(src)
            if k not in md5_cache:
                md5_cache[k] = _file_md5(src)
            md5s.append(md5_cache[k])
        plan["input_md5"] = md5s
        plan["prompt_sha1"] = _sha1_text(plan["prompt"])
        o = plan["opts"]
        rkey = (tuple(md5s), plan["prompt_sha1"], o.model, o.size, o.background)
        if not args.allow_repeat and rkey in reuse_idx:
            plan["reuse_from"] = reuse_idx[rkey]
            reused.append(plan)
        elif not args.allow_repeat and rkey in seen_keys:
            plan["dup_of"] = seen_keys[rkey]
            dup_plans.append(plan)
        else:
            seen_keys[rkey] = plan
            to_request.append(plan)

    # 预算估算与硬上限（发任何请求之前）
    est_items = [estimate_cost(p["opts"].model, len(p["inputs"]), 1, p["opts"].size) for p in to_request]
    known_totals = [e["total_cny"] for e in est_items if e.get("total_cny") is not None]
    if not est_items:
        est_total = 0.0
    elif len(known_totals) == len(est_items):
        est_total = round(sum(known_totals), 4)
    else:
        est_total = None
    cap = float(args.max_cost_cny or 0.0)
    over_budget = bool(cap > 0 and est_total is not None and est_total > cap + 1e-9)
    budget_error = (
        f"预估费用 {est_total:.2f} 元超过上限 {cap:.2f} 元（待生成 {len(to_request)} 张，"
        f"跳过 {len(skipped)} 张，复用 {len(reused)} 张）。如用户已确认该预算，请显式传 "
        f"--max-cost-cny {est_total:.2f}（或 --max-cost-cny 0 关闭上限）。"
    ) if over_budget else None

    def preview(plan):
        return {
            "row": plan["row"],
            "inputs": [str(p) for p in plan["inputs"]],
            "targets": [str(t) for t in plan["targets"]],
            "model": plan["opts"].model, "size": plan["opts"].size,
            "prompt": plan["prompt"],
        }

    if args.dry_run:
        single = len(plans) == 1 and len(to_request) == 1
        doc = {
            "ok": True, "dry_run": True,
            "model": model_arg if not args.plan else "per-plan",
            "prompt_source": next((p.get("prompt_source") for p in plans if p.get("prompt_source")), None),
            "planned": len(plans), "to_generate": len(to_request),
            "skipped": len(skipped), "reused": len(reused) + len(dup_plans),
            "same_batch_duplicates": len(dup_plans),
            "estimate": est_items[0] if single else {
                "count": len(to_request), "total_cny": est_total,
                "note": "汇总估算；单张明细见 sample（--verbose 打印全部）。",
            },
            "max_cost_cny": cap if cap > 0 else None,
            "within_budget": None if est_total is None else (not over_budget),
            "sample": [preview(p) for p in to_request[:PREVIEW_ROWS]],
            "note": "未发送任何请求、未扣费。",
        }
        if over_budget:
            doc["budget_note"] = budget_error
        if single:
            doc["prompt"] = to_request[0]["prompt"]
        if args.verbose:
            doc["requests"] = [preview(p) for p in to_request]
            doc["skipped_list"] = skipped
            doc["reused_list"] = [{"inputs": [str(x) for x in p["inputs"]],
                                   "targets": [str(t) for t in p["targets"]],
                                   "from": p.get("reuse_from")} for p in reused]
        return doc

    if over_budget:
        raise ArkError(budget_error)

    api_key, key_source = None, None
    if to_request:
        api_key, key_source = resolve_key()
        if not api_key:
            raise ArkError(
                "未配置火山方舟 API Key。请设置环境变量 ARK_API_KEY，或把 "
                "{\"api_key\": \"...\"} 写入 ~/.workbuddy/credentials/ark.json（chmod 600）。"
            )

    started = time.time()

    # 复用旧结果（0 费用）
    reuse_records = []
    for plan in reused:
        try:
            rec = _reuse_entry(plan, plan["reuse_from"],
                               "复用 --meta 中同输入同提示词的既有结果，未调用接口。")
        except (OSError, ArkError) as exc:
            rec = {"ok": False, "row": plan["row"],
                   "inputs": [str(p) for p in plan["inputs"]],
                   "targets": [str(t) for t in plan["targets"]],
                   "error": f"复用旧结果失败：{exc}"}
        reuse_records.append(rec)

    def work(plan):
        try:
            rec = _run_request(plan["prompt"], plan["inputs"], plan["targets"], plan["opts"], api_key)
            rec["row"] = plan["row"]
            return rec
        except ArkError as exc:
            return {"ok": False, "row": plan["row"], "inputs": [str(p) for p in plan["inputs"]],
                    "targets": [str(t) for t in plan["targets"]], "error": str(exc)}

    if args.concurrency > 1 and len(to_request) > 1:
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            results = list(pool.map(work, to_request))
    else:
        results = [work(plan) for plan in to_request]
    elapsed = round(time.time() - started, 2)

    # 同批重复项：复用首次请求的结果（0 费用）；首件失败则本项一并记错
    ok_by_row = {r.get("row"): r for r in results if r.get("ok")}
    dup_records = []
    for plan in dup_plans:
        first = ok_by_row.get(plan["dup_of"]["row"])
        if not first:
            dup_records.append({
                "ok": False, "row": plan["row"],
                "inputs": [str(p) for p in plan["inputs"]],
                "targets": [str(t) for t in plan["targets"]],
                "error": f"与第 {plan['dup_of']['row']} 行输入和提示词完全相同，但该行生成失败，本项未生成。",
            })
            continue
        try:
            rec = _reuse_entry(
                plan, first["written"][0]["path"],
                f"同批第 {plan['dup_of']['row']} 行与本行输入 MD5、提示词、模型/尺寸完全相同，直接复用其结果（0 费用）。",
            )
        except (OSError, ArkError, IndexError, KeyError) as exc:
            rec = {"ok": False, "row": plan["row"],
                   "inputs": [str(p) for p in plan["inputs"]],
                   "targets": [str(t) for t in plan["targets"]],
                   "error": f"复用同批结果失败：{exc}"}
        dup_records.append(rec)

    ok_records = [r for r in results if r.get("ok")]
    errors = [r for r in results if not r.get("ok")]
    reused_all = reuse_records + dup_records
    reused_ok = [r for r in reused_all if r.get("ok")]
    errors_all = errors + [r for r in reused_all if not r.get("ok")]
    total_rows = [r for r in ok_records if r.get("cost_estimate_cny")]
    total_cost = (round(sum((r["cost_estimate_cny"]["total_cny"] or 0) for r in total_rows), 4)
                  if total_rows else (0.0 if not ok_records else None))

    detailed = args.verbose or len(plans) <= 3
    all_ok = ok_records + reused_ok
    summary = {
        "ok": not errors_all,
        "model": model_arg if not args.plan else "per-plan",
        "planned": len(plans),
        "requests": len(to_request),
        "succeeded": len(ok_records),
        "failed": len(errors_all),
        "reused": len(reused_ok),
        "skipped": len(skipped),
        "images_count": sum(len(r.get("written", [])) for r in all_ok),
        "cost_estimate_cny": total_cost,
        "pre_estimate_cny": est_total,
        "max_cost_cny": cap if cap > 0 else None,
        "elapsed_s": elapsed,
        "key_source": key_source,
        "prompt_source": next((p.get("prompt_source") for p in plans if p.get("prompt_source")), None),
        "errors": errors_all[:MAX_ERROR_ROWS],
        "errors_total": len(errors_all),
        "next": "生成结果必须再跑 scripts/finalize.py 做对齐/纯白归一/导出，并按 references/quality.md 做 6–8x 验收。",
    }
    if detailed:
        summary["images"] = [w for r in all_ok for w in r.get("written", [])]
        summary["usage"] = [r.get("usage") for r in ok_records]
        summary["records"] = all_ok
        summary["skipped_list"] = skipped
        summary["reused_list"] = reused_ok
    else:
        summary["skipped_sample"] = skipped[:PREVIEW_ROWS]
        summary["reused_sample"] = reused_ok[:PREVIEW_ROWS]
    summary = {k: v for k, v in summary.items() if v is not None or k in ("errors",)}

    if meta_path:
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        with open(meta_path, "a", encoding="utf-8") as fh:
            for rec in results + reused_all:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        summary["meta_written"] = str(meta_path)

    return summary


# ---------------------------------------------------------------- 其他子命令

def cmd_estimate(args):
    out = estimate_cost(norm_model(args.model), args.inputs, args.images, args.size)
    if out.get("known_model") and out.get("total_cny") is not None:
        out["per_batch"] = {"requests": args.batches,
                            "total_cny": round(out["total_cny"] * args.batches, 4)}
    out["quote_rule"] = "先报“需生成张数 × 单价 = 折合人民币”给用户确认，再批量执行；未确认前不调用 generate。"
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
        "default_max_cost_cny": DEFAULT_MAX_COST_CNY,
        "endpoint": ENDPOINT,
        "examples": {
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
    g.add_argument("--prompt", help="完整提示词（与 --prompt-file 二选一）")
    g.add_argument("--prompt-file", dest="prompt_file", help="提示词文件路径")
    g.add_argument("--subject", help="商品名（英文更稳，如 'plaid wool scarf'）；用内置模板时必填")
    g.add_argument("--remove", help="要移除的外物清单，用分号分隔（眼镜; 吊牌和绳子; 木地板）")
    g.add_argument("--keep", help="要锁定的商品特征（默认 same material, same pattern, same colours, same proportions）")
    g.add_argument("--label", help="标签句；默认自动生成“缝制标留白、整图零文字”；none 去掉该句")
    g.add_argument("--fringe", default="fringe, edges", help="边缘/流苏词（默认 'fringe, edges'）；none 去掉该句")
    g.add_argument("--extra", help="追加一句话")
    g.add_argument("--model", default=DEFAULT_MODEL, help=f"模型 ID（默认 {DEFAULT_MODEL}）")
    g.add_argument("--size", default=DEFAULT_SIZE, help=f"输出尺寸：1K/1.5K/2K 或 WxH（默认 {DEFAULT_SIZE}，2.56M 像素落 0.13 元档）")
    g.add_argument("--background", choices=["opaque", "transparent", "auto"], default="opaque")
    g.add_argument("--output-format", dest="output_format", choices=["png", "jpeg"], default="png")
    g.add_argument("--response-format", dest="response_format", choices=["b64_json", "url"], default="b64_json")
    g.add_argument("--bundle", action="store_true", help="把全部 --input 作为同一次请求的多张参考图（融合/多角度）")
    g.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY,
                   help=f"批量并发请求数（默认 {DEFAULT_CONCURRENCY}；官方限流 50 IPM）")
    g.add_argument("--timeout", type=float, default=300.0, help="单次请求超时秒数（默认 300）")
    g.add_argument("--retries", type=int, default=1, help="429/5xx/网络错误重试次数（默认 1）")
    g.add_argument("--flatten-white", dest="flatten_white", action="store_true",
                   help="透明底输出时另存 <stem>_white.png（合成纯白底，需要 Pillow）")
    g.add_argument("--skip-existing", dest="skip_existing", action="store_true",
                   help="输出已存在的条目跳过且不请求（批量断点续跑）；与 --overwrite 互斥")
    g.add_argument("--max-cost-cny", dest="max_cost_cny", type=float, default=DEFAULT_MAX_COST_CNY,
                   help=f"本次预估费用上限（默认 {DEFAULT_MAX_COST_CNY:g} 元；超限在发请求前报错，0=不限）")
    g.add_argument("--allow-repeat", dest="allow_repeat", action="store_true",
                   help="忽略 --meta 中同输入同提示词的既有结果，强制重新生成（默认会复用旧结果、0 费用）")
    g.add_argument("--meta", help="把每次请求记录（提示词/用量/估算费用/输入 MD5）追加写入该 jsonl，并用于结果复用")
    g.add_argument("--overwrite", action="store_true", help="允许覆盖已存在的输出文件")
    g.add_argument("--verbose", action="store_true", help="打印全部请求与完整 records（大batch 默认只给摘要与抽样）")
    g.add_argument("--dry-run", action="store_true", help="只校验参数并打印请求规划与估价，不发请求、不扣费")

    e = sub.add_parser("estimate", allow_abbrev=False, help="下单前报价（不联网）")
    e.add_argument("--model", default=DEFAULT_MODEL)
    e.add_argument("--size", default=DEFAULT_SIZE)
    e.add_argument("--inputs", type=int, default=1, help="每张输出的参考图张数（默认 1）")
    e.add_argument("--images", type=int, default=1, help="每次请求的输出图张数（普通生图=1）")
    e.add_argument("--batches", type=int, default=1, help="批量：生成多少张（默认 1）")

    sub.add_parser("models", allow_abbrev=False, help="列出内置模型、价表与推荐规格")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        if args.cmd == "generate":
            result = cmd_generate(args)
        elif args.cmd == "estimate":
            result = cmd_estimate(args)
        else:
            result = cmd_models(args)
    except ArkError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.cmd == "generate" and not result.get("ok"):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
