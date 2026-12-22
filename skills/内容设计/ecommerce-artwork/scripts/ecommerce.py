#!/usr/bin/env python3
"""电商美工. Local zero-credit setup/self-check for the generation-first workflow.

This skill performs no local cutout/matting and never calls 佐糖 or any legacy
cutout API. Image changes go through generative re-editing — either the
Volcengine Ark Seedream API (scripts/arkgen.py) or a platform built-in image
edit tool — and then local 0-credit finalization (alignment, pure white
background, resize/export, metrics).
"""

import argparse
import json
import os
import sys
from pathlib import Path

SKILL_VERSION = "3.1.0"
SKILL_NAME = "ecommerce-artwork"

DEFAULT_ARK_MODEL = "doubao-seedream-5-5-261028"
ARK_ENDPOINT = "https://ark.cn-beijing.volces.com/api/v3/images/generations"
ARK_KEY_FILES = (
    "~/.workbuddy/credentials/ark.json",
    "~/.config/ecommerce-artwork/ark.json",
)

OPTIONAL_PACKAGES = (("PIL", "Pillow"), ("numpy", "NumPy"), ("scipy", "SciPy"))


def _ark_status():
    """Report whether an Ark key is configured without ever printing it."""
    if os.environ.get("ARK_API_KEY", "").strip():
        return {"configured": True, "key_source": "env:ARK_API_KEY", "hint": None}
    override = os.environ.get("ECOMMERCE_ARK_KEY_FILE", "").strip()
    candidates = [override] if override else []
    candidates.extend(ARK_KEY_FILES)
    for raw in candidates:
        path = Path(raw).expanduser()
        try:
            text = path.read_text("utf8").strip()
        except OSError:
            continue
        if text:
            return {"configured": True, "key_source": "file:" + str(path), "hint": None}
    return {
        "configured": False,
        "key_source": None,
        "hint": (
            "未配置火山方舟 API Key。设置环境变量 ARK_API_KEY，或把 {\"api_key\": \"...\"} "
            "写入 ~/.workbuddy/credentials/ark.json（chmod 600）；未配置时只能走平台内置图像编辑工具。"
        ),
    }


def dependencies():
    missing, packages = [], []
    for module, name in OPTIONAL_PACKAGES:
        try:
            __import__(module)
        except ImportError:
            missing.append(module)
            packages.append(name)
    install_command = "python3 -m pip install Pillow NumPy SciPy" if missing else None
    next_step = (
        "缺少本地收尾依赖：" + "、".join(packages) + "。经用户同意后运行 install_command 并复检。"
        if missing
        else "本地收尾依赖已就绪（对齐、纯白归一、缩放导出、验收指标均可 0 算粒运行）。"
    )
    return {
        "ready": not missing,
        "missing": missing,
        "missing_packages": packages,
        "install_command": install_command,
        "next": next_step,
    }


def setup():
    return {
        "skill": SKILL_NAME,
        "display_name": "电商美工",
        "skill_version": SKILL_VERSION,
        "python": sys.version.split()[0],
        "dependencies": dependencies(),
        "generation_mode": "seedream-ark-or-platform-image-edit",
        "ark_api": {
            "provider": "volcengine-ark",
            "endpoint": ARK_ENDPOINT,
            "default_model": DEFAULT_ARK_MODEL,
            "scripts": "scripts/arkgen.py",
            "default_size": "1600x1600",
            "default_unit_cny": 0.18,
            "default_unit_note": "Seedream 5.5 1600x1600 单图编辑（输入 0.05 + 输出 0.13，官方基础价）",
            "default_concurrency": 4,
            "default_max_cost_cny": 50.0,
            "batch_plan": "generate --plan plan.jsonl --out-dir gen/ --meta gen/meta.jsonl --skip-existing --max-cost-cny <已确认金额>",
            "billed": True,
            **_ark_status(),
        },
        "local_cutout": False,
        "zuotang_api": False,
        "external_api": "volcengine-ark (seedream, optional; requires user-supplied key)",
        "quote_required_before_charge": True,
        "images_sent": 0,
        "new_credits": "0",
        "network": False,
        "notice": (
            "所有品类统一走生成式重绘处理零文字/去挂牌/毛边灰影：首选火山方舟 Seedream 5.5 "
            "（scripts/arkgen.py，按张计费，需先报价确认），或平台内置图像编辑工具；再由本地 "
            "0 算粒步骤对齐、纯白归一、导出和验收；不做本地抠图、不用佐糖。"
        ),
    }


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数无效。请看 --help。\n")


def main():
    parser = SafeParser(description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("setup", allow_abbrev=False)
    sub.add_parser("version", allow_abbrev=False)
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if args.action == "version":
        result = {"skill": SKILL_NAME, "skill_version": SKILL_VERSION}
    else:
        result = setup()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("dependencies", {"ready": True})["ready"] else 1


if __name__ == "__main__":
    sys.exit(main())
